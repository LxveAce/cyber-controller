"""BlueStress protocol — gated serial CLI for LxveLabs' in-house RF-disruption firmware.

BlueStress (LxveLabs) is an ESP32-WROOM-32 driving 1-2 nRF24L01+PA/LNA radios as a 2.4 GHz /
BLE constant-carrier & sweep RF-disruption device. It is built by SUBTRACTING the on-boot
transmit from two source-available upstream nRF24 primitives (wirebits/nrfBlueNullifier,
GPL-3.0; smoochiee's "Noisy-boy" as a behaviour/pin reference only) and ADDING a boot-idle
control envelope. Operating it on the air is **illegal** (FCC 47 U.S.C. 333); it is integrated
here ONLY for authorized, RF-shielded lab study on hardware you own.

Unlike the fire-on-boot upstream jammers CC treats as no-ops (``nrf_bluenullifier2`` /
``bluejammer``: ``driver_type="controlmap"``, empty ``get_commands``), BlueStress **boots IDLE
and exposes a real line-based serial CLI**, so this is a genuine ``text-cli`` protocol with a
*gated* operate surface. The wire verbs are the UPPERCASE tokens the firmware's dispatcher
matches (``src/control/protocol.h`` kCmd* / ``serial_cmd.cpp``): ``SET-ENGINE``, ``SET-BAND``,
``SET-POWER``, ``SET-SWEEP``, ``ATTEST``, ``ARM``, ``CONFIRM``, ``START``, ``CHAR``, ``STOP``,
``TLM``, ``LOG``, ``STATUS``, ``CAL-SET``, ``CAL-COMMIT``, ``CAL-CLEAR`` (16 verbs). There is NO
``BANDS``/``FLOOD``/``OFF`` command — the earlier catalog sent those lowercase tokens and the
firmware answered them ``unknown-cmd`` (dead buttons), so they stay out. (``STATUS`` is a real
``kCmdStatus`` verb — grounded @ LxveAce/BlueStress e96a08a; a prior comment wrongly dropped it.)

* ``driver_type = "text-cli"`` reflects the firmware's serial command interface.
* :meth:`get_commands` exposes the real dispatcher verbs. The config/safety/status/calibration
  verbs key no carrier (``danger=""``). The two emit verbs — ``START`` (keys the carrier) and
  ``CHAR`` (transmits a scripted stimulus) — carry ``danger="illegal-tx"`` so
  :func:`src.core.safety.classify` gates them behind the illegal-tx consent dialog. ``STOP`` is
  the SAFE always-accepted cease action, always reachable ungated.
* The offensive chain is the firmware's own two-factor arm: ``ATTEST`` -> ``ARM`` -> ``CONFIRM``
  -> ``START`` (``START`` is refused ``not-armed`` otherwise). CC surfaces each verb as its own
  button rather than a fictional single command, so an operator walks the real sequence; the
  arm state machine lives in the firmware, not here (``supports_arm`` stays False so the emit
  buttons are confirm-gated at send, never dead-ended waiting on an arm event CC can't observe).
* :meth:`parse_line` mirrors ``bluejammer`` — bracketed tags become structured events (``[TX]``
  -> a live-carrier warning, ``[IDLE]``/``[OFF]`` -> stopped, ``[ERR]``/``[FAIL]`` -> failed
  status; else read-only info).
* :meth:`identify` claims the firmware on its boot banner / idle state line.

Defence-in-depth: CC's consent gate is only the SOFTWARE gate. The firmware itself boots idle
and keys the carrier ONLY after the two-factor arm completes — the HARDWARE gate — and ``STOP``
always drops TX and returns to idle. ``SET-POWER`` is ceiling-clamped by the firmware's
calibrated caps; it can never widen power beyond the built-in limit. CC authors no transmit
payload and adds no RF power. The flash profile lives in
``src/config/profiles/bluestress.json``.
"""

from __future__ import annotations

import re
from typing import Annotated

from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import _LINE, Event, Length, LineKind, TextLine, record

# Bracketed status tags BlueStress emits, e.g. "[SYS] idle", "[BAND] ble-adv 37/38/39",
# "[TX] carrier live", "[OFF] disarmed", "[ERR] not armed". Tolerant like bluejammer's parser.
_RE_TAG = re.compile(r"^\[(?P<tag>[A-Za-z0-9_]+)\]\s*(?P<msg>.*)$")

_Text = Annotated[str, Length(0, _LINE)]


@record
class CarrierLive(Event):
    """The board says its carrier is on the air."""

    OLD = "warning"
    OLD_KEYS = {"tag": "tag", "message": "message", "live": "live"}
    tag: _Text
    message: _Text | None
    live: bool


@record
class CarrierStopped(Event):
    """The board says its carrier is off."""

    OLD = "stopped"
    OLD_KEYS = {"tag": "tag", "message": "message", "live": "live"}
    tag: _Text
    message: _Text | None
    live: bool


@record
class BlueStressFault(Event):
    """The board says something failed or was refused."""

    OLD = "status"
    OLD_KEYS = {"tag": "tag", "message": "message", "ok": "ok"}
    tag: _Text
    message: _Text | None
    ok: bool


@record
class BlueStressSaid(Event):
    """A line with any other tag."""

    OLD = "info"
    OLD_KEYS = {"tag": "tag", "message": "message"}
    tag: _Text
    message: _Text | None


class BlueStressProtocol(BaseProtocol):
    """Gated text-CLI parser for BlueStress (boots idle; Flood=illegal-tx, Off=safe stop)."""

    driver_type = "text-cli"
    capabilities = frozenset({"ble", "nrf24", "jammer"})
    # \n-terminated CLI (Serial.begin(115200), newline-submitted commands).
    line_ending = "\n"

    @property
    def protocol_name(self) -> str:
        return "bluestress"

    def parse_line(self, line: str) -> Event | None:
        text = line.strip()
        if not text:
            return None
        m = _RE_TAG.match(text)
        if not m:
            # The reader may have cut a line past the bound, so the record is given all of it and
            # refuses it.
            return TextLine.of("bluestress", text=text if len(line) <= _LINE else str(line),
                               kind=LineKind.INFO)
        tag = m.group("tag").upper()
        message = m.group("msg").strip() or None
        if tag == "TX":
            return CarrierLive.of("bluestress", tag=tag, message=message, live=True)
        if tag in ("IDLE", "OFF"):
            return CarrierStopped.of("bluestress", tag=tag, message=message, live=False)
        if tag in ("ERR", "FAIL", "FAULT"):
            return BlueStressFault.of("bluestress", tag=tag, message=message, ok=False)
        # [SYS], [BAND], and any other bracketed tag are read-only info telemetry.
        return BlueStressSaid.of("bluestress", tag=tag, message=message)

    def get_commands(self) -> list[CommandInfo]:
        # Names match the firmware dispatcher in src/control/protocol.h. Status is read-only.
        return [
            # Configuration leaves the carrier off.
            CommandInfo(
                name="SET-ENGINE",
                category="Config",
                description=(
                    "Select the active RF engine (e.g. base_nrf24 2.4 GHz vs coproc_proxy incl. "
                    "5 GHz via co-processor/SDR). Precondition for the whole config surface."
                ),
                args="<engine-id, e.g. base_nrf24 | coproc_proxy>",
            ),
            CommandInfo(
                name="SET-BAND",
                category="Config",
                description="Set the operating band, single or dual (the real setter).",
                args="<2g4|5g|2g4+5g|both>",
            ),
            CommandInfo(
                name="SET-POWER",
                category="Config",
                description="Set calibrated, ceiling-clamped output power by index or in dBm.",
                args="<index | <n>dbm>",
            ),
            CommandInfo(
                name="SET-SWEEP",
                category="Config",
                description="Configure swept span/step/dwell for a band-occupancy survey.",
                args="<span_khz> <step_khz> <dwell_ms>",
            ),

            # Attestation leaves the carrier off.
            CommandInfo(
                name="ATTEST",
                category="Safety",
                description=(
                    "Present the lab-license attestation token (first precondition of the "
                    "two-factor arm). ARM is refused 'not-attested' until this passes."
                ),
                args="<lab-license token>",
            ),

            # Arming and confirmation leave the carrier off. Operations that emit RF require the
            # transmission warning.
            CommandInfo(
                name="ARM",
                category="Operate",
                description="Open the arm window (factor 1 of the two-factor arm). No carrier is keyed.",
            ),
            CommandInfo(
                name="CONFIRM",
                category="Operate",
                description="Factor 2 of the two-factor arm; transitions to ARMED. No carrier is keyed.",
            ),
            CommandInfo(
                name="START",
                category="Offensive",
                description=(
                    "Key the carrier / begin emitting (ARMED-ONLY; refused 'not-armed' otherwise). "
                    "Illegal to operate on air (FCC 47 U.S.C. 333); authorized RF-shielded lab only."
                ),
                danger="illegal-tx",
            ),
            CommandInfo(
                name="CHAR",
                category="Offensive",
                description=(
                    "Characterize mode: run a scripted sweep that TRANSMITS a known stimulus to "
                    "characterize RX/detector resilience (ARMED-ONLY). Emits RF; authorized "
                    "RF-shielded lab only."
                ),
                args="<script>",
                danger="illegal-tx",
            ),

            # The stop command must always be accepted.
            CommandInfo(
                name="STOP",
                category="Control",
                description=(
                    "Always-accepted cease: drop TX on the host and every co-proc/SDR chain, "
                    "return to idle (always reachable)."
                ),
            ),

            # Telemetry is read-only.
            CommandInfo(
                name="TLM",
                category="Status",
                description=(
                    "Live telemetry sample: state, band, center_khz, fwd/refl dBm, temperature, "
                    "cal status (measured/estimated)."
                ),
            ),
            CommandInfo(
                name="LOG",
                category="Status",
                description=(
                    "Query the append-only audit ring (records/dropped/newest); 'LOG PRIOR' "
                    "returns the persisted prior-session forensic snapshot that survives reboot."
                ),
                args="[PRIOR]",
            ),
            CommandInfo(
                name="STATUS",
                category="Status",
                description=(
                    "One-line state summary: state, active engine (or '-'), attested flag, fault, "
                    "and lab posture. Works with no engine bound (unlike TLM, which needs one)."
                ),
            ),

            # Calibration requires idle hardware and leaves the carrier off.
            CommandInfo(
                name="CAL-SET",
                category="Calibration",
                description="Stage one measured power-calibration point in RAM (idle-only).",
                args="<index> <dbm>",
            ),
            CommandInfo(
                name="CAL-COMMIT",
                category="Calibration",
                description="Persist the staged calibration set to NVS, keyed by engine id (idle-only).",
            ),
            CommandInfo(
                name="CAL-CLEAR",
                category="Calibration",
                description="Wipe calibration (RAM + NVS) back to honest 'estimated' (idle-only).",
            ),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        # Macro and broadcast callers supply arguments separately. The console sends the full
        # text.
        name = (cmd or "").strip()
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{name} {arg_str}".rstrip()
        return name

    def identify(self, line: str) -> bool:
        """Recognise BlueStress on its boot banner / idle state line."""
        markers = ("BlueStress", "BLUESTRESS", "[SYS] idle")
        return any(m in line for m in markers)
