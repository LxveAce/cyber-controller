"""BlueJammer-V2 controller with a primary UART transport and optional web UI.

The exact UART frames and HTTP endpoints are **closed-source** and must be **captured + validated on real
hardware** before use. Until a validated :class:`ControlMap` is supplied, the controller **refuses to send**
(``ControlUnavailable``) rather than guess — a STOP that silently does nothing is the precise safety failure
we must avoid.

Safety model:
* ``stop()`` (set **Idle**) is the primary, **ungated** action.
* ``set_mode()`` to any *jamming* mode requires an explicit ``confirm_unsafe=True`` token; the GUI gates that
  behind an "authorized RF-shielded enclosure" attestation. Operating a jammer is illegal outside such an
  enclosure (47 U.S.C. §333 + worldwide equivalents).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional, Protocol, Tuple

from src.config.settings import load_settings, patch_settings

log = logging.getLogger(__name__)


class ControlUnavailable(RuntimeError):
    """Raised when no hardware-validated control map exists for the requested action (fail-safe)."""


class Mode(str, Enum):
    """The device's documented modes (from the web UI). IDLE == STOP (no emission)."""
    IDLE = "Idle"
    BLUETOOTH = "Bluetooth"
    BLE = "BLE"
    WIFI = "WiFi"
    RC_DRONE = "RC/Drone"

    @property
    def is_stop(self) -> bool:
        return self is Mode.IDLE

    @property
    def is_jamming(self) -> bool:
        return self is not Mode.IDLE


#: What a person attests before any arm control is offered.
ATTESTATION = "I confirm an authorized, RF-shielded enclosure on hardware I own (enables arming)"
ARM_TITLE = "Confirm arm — illegal outside an authorized RF-shielded lab"


def arm_question(mode: Mode) -> str:
    """What a person is asked on every press, before ``set_mode(..., confirm_unsafe=True)``."""
    return (f"Arm BlueJammer in {mode.value} mode?\n\nOperating an RF jammer is illegal outside an "
            "authorized, RF-shielded enclosure (47 U.S.C. §333), on hardware you own. "
            "STOP is always available.")


class Transport(Protocol):
    """A way to deliver a control payload to the device."""

    name: str

    def send(self, payload: object) -> None: ...


@dataclass
class ControlMap:
    """The per-mode control payloads. **Empty + unvalidated by default** — populate ONLY from a real
    hardware capture (UART sniff or live HTTP capture), then set ``validated=True``.

    * ``uart_frames``: Mode -> exact bytes to write on the inter-board UART.
    * ``http_calls``:  Mode -> (method, path, body) for the web UI.
    """

    uart_frames: "dict[Mode, bytes]" = field(default_factory=dict)
    http_calls: "dict[Mode, Tuple[str, str, Optional[str]]]" = field(default_factory=dict)
    validated: bool = False

    def has_uart(self, mode: Mode) -> bool:
        return self.validated and mode in self.uart_frames

    def has_http(self, mode: Mode) -> bool:
        return self.validated and mode in self.http_calls


class UartTransport:
    """Drives the inter-board UART (the BW16->ESP32 wire) — no AP/IP needed.

    ``write_fn`` writes raw bytes to that serial line (e.g. a pyserial port on a USB-TTL adapter wired to the
    ESP32's command UART). ``ack_fn`` (optional) blocks until the device acks, returning True/False — the
    link is documented as handshake/ack, so a real deployment should confirm the frame landed.
    """

    def __init__(self, write_fn: Callable[[bytes], None], *,
                 ack_fn: "Optional[Callable[[], bool]]" = None, name: str = "uart") -> None:
        self._write = write_fn
        self._ack = ack_fn
        self.name = name

    def send(self, payload: object) -> None:
        if not isinstance(payload, (bytes, bytearray)):
            raise TypeError("UartTransport payload must be bytes")
        self._write(bytes(payload))
        if self._ack is not None and not self._ack():
            raise ControlUnavailable("UART command was not acknowledged by the device")


class HttpTransport:
    """Optional: drives the device's web UI at http://192.168.1.1 (requires joining its AP).

    ``request_fn(method, url, body)`` performs the HTTP call (kept injectable so the core has no hard
    dependency on a specific HTTP client and stays unit-testable).
    """

    def __init__(self, request_fn: "Callable[[str, str, Optional[str]], int]", *,
                 base_url: str = "http://192.168.1.1", name: str = "web-ui (AP)") -> None:
        self._request = request_fn
        self._base = base_url.rstrip("/")
        self.name = name

    def send(self, payload: object) -> None:
        if not (isinstance(payload, tuple) and len(payload) == 3):
            raise TypeError("HttpTransport payload must be (method, path, body)")
        method, path, body = payload
        status = self._request(method, self._base + path, body)
        if not (200 <= int(status) < 300):
            raise ControlUnavailable(f"web UI returned HTTP {status}")


class BlueJammerController:
    """Mode controller. STOP-first; arming gated; refuses to send without a validated control map."""

    def __init__(self, transport: Transport, control_map: ControlMap, *,
                 on_event: "Optional[Callable[[str, Mode, str], None]]" = None) -> None:
        self._t = transport
        self._map = control_map
        self._on = on_event or (lambda *_: None)

    @property
    def available(self) -> bool:
        """True if STOP (Idle) can actually be sent over the current transport (validated frame exists)."""
        return self._payload_for(Mode.IDLE) is not None

    def stop(self) -> None:
        """Set **Idle** — the always-available STOP. Raises ``ControlUnavailable`` if no validated Idle frame."""
        self._dispatch(Mode.IDLE, confirm_unsafe=True)  # STOP is never gated

    def set_mode(self, mode: Mode, *, confirm_unsafe: bool = False) -> None:
        """Set a mode. Any jamming mode requires ``confirm_unsafe=True`` (GUI: RF-shielded attestation)."""
        if mode.is_jamming and not confirm_unsafe:
            raise PermissionError(
                "arming a jamming mode requires confirm_unsafe=True "
                "(authorized, RF-shielded, lawful use only)"
            )
        self._dispatch(mode, confirm_unsafe=confirm_unsafe)

    def _payload_for(self, mode: Mode) -> object:
        if isinstance(self._t, UartTransport) and self._map.has_uart(mode):
            return self._map.uart_frames[mode]
        if isinstance(self._t, HttpTransport) and self._map.has_http(mode):
            return self._map.http_calls[mode]
        return None

    def _dispatch(self, mode: Mode, *, confirm_unsafe: bool) -> None:
        if not self._map.validated:
            raise ControlUnavailable(
                "BlueJammer control map is not captured/validated on hardware yet — "
                "use the device web UI / physical button / power. (See the reverse-engineering plan.)"
            )
        payload = self._payload_for(mode)
        if payload is None:
            raise ControlUnavailable(f"no validated control payload for {mode.value} over {self._t.name}")
        self._t.send(payload)
        log.info("BlueJammer %s via %s", mode.value, self._t.name)
        self._on("sent", mode, self._t.name)


class SavedMapState(str, Enum):
    """What :func:`load_saved_control_map` found."""
    NONE = "none"
    UNREADABLE = "unreadable"
    VALIDATED = "validated"
    NOT_VALIDATED = "not validated"


@dataclass(frozen=True)
class SavedControlMap:
    """The saved map at start. ``control_map`` is the empty, unvalidated map unless one loaded."""

    state: SavedMapState
    control_map: ControlMap = field(default_factory=ControlMap)
    path: Optional[str] = None

    @property
    def loaded(self) -> bool:
        return self.state in (SavedMapState.VALIDATED, SavedMapState.NOT_VALIDATED)


def _mode_named(key: str) -> Mode:
    try:
        return Mode(key)
    except ValueError:
        return Mode[key]


def _parse_control_map(path: str) -> ControlMap:
    """Parse a USER-SUPPLIED control map JSON (frames/endpoints captured from their own device;
    none are shipped). Schema::

        {"validated": true,
         "uart_frames": {"Idle": "<hex>", "WiFi": "<hex>"},
         "http_calls":  {"Idle": ["POST", "/mode", "idle"]}}
    """
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    uart = {
        _mode_named(k): (bytes.fromhex(v) if isinstance(v, str) else bytes(v))
        for k, v in (data.get("uart_frames") or {}).items()
    }
    http = {
        _mode_named(k): (v[0], v[1], v[2] if len(v) > 2 else None)
        for k, v in (data.get("http_calls") or {}).items()
    }
    # Fail-safe default: an unmarked map is NOT trusted. ControlMap defaults validated=False (a
    # user map may hold GUESSED frames) and the controller refuses to send it. Defaulting True
    # re-opened that hole. The author must assert it, and only the JSON value true does:
    # the text "false" and the number 1 are both truthy.
    return ControlMap(
        uart_frames=uart, http_calls=http, validated=data.get("validated") is True)


def choose_control_map(path: str) -> ControlMap:
    """Parse the map a person picked and remember its path for the next start.

    Whatever reading or parsing raises is passed on, and then nothing is remembered.
    """
    control_map = _parse_control_map(path)
    try:
        patch_settings({"bluejammer": {"control_map_path": path}})
    except Exception as exc:  # noqa: BLE001
        # The map is in use now either way; only the next start would miss it.
        log.warning("BlueJammer control map path not saved: %s", exc)
    return control_map


def load_saved_control_map() -> SavedControlMap:
    """Load the map remembered by :func:`choose_control_map`, never raising."""
    try:
        path = (load_settings().get("bluejammer") or {}).get("control_map_path")
    except Exception:  # noqa: BLE001
        path = None
    if not path:
        return SavedControlMap(SavedMapState.NONE)
    # open() takes an int as a file descriptor, so only a string is a path here.
    if not isinstance(path, str):
        return SavedControlMap(SavedMapState.UNREADABLE)
    try:
        control_map = _parse_control_map(path)
    except Exception:  # noqa: BLE001
        return SavedControlMap(SavedMapState.UNREADABLE, path=path)
    state = SavedMapState.VALIDATED if control_map.validated else SavedMapState.NOT_VALIDATED
    return SavedControlMap(state, control_map, path)


def describe_control_map(control_map: ControlMap) -> str:
    """The sentence a person reads after a map loads: what it holds and whether it will send."""
    kinds = []
    if control_map.uart_frames:
        kinds.append(f"{len(control_map.uart_frames)} UART")
    if control_map.http_calls:
        kinds.append(f"{len(control_map.http_calls)} web-UI")
    if not control_map.validated:
        return "Control map loaded but not marked validated — it will not send."
    return "Control map loaded (" + (", ".join(kinds) or "empty") + ") — full control active."
