"""Device model — represents a connected hardware device."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum

from src.core.hearing import doubt_of


class BoardType(Enum):
    """Known board types."""

    ESP32 = "esp32"
    ESP32_S2 = "esp32-s2"
    ESP32_S3 = "esp32-s3"
    ESP32_C3 = "esp32-c3"
    ESP8266 = "esp8266"
    FLIPPER_ZERO = "flipper-zero"
    RASPBERRY_PI = "raspberry-pi"
    ANDROID_ADB = "android-adb"
    UNKNOWN = "unknown"


class Protocol(Enum):
    """Supported firmware protocols."""

    MARAUDER = "marauder"
    GHOST_ESP = "ghost-esp"
    BRUCE = "bruce"
    HALEHOUND = "halehound"
    MESHTASTIC = "meshtastic"
    FLIPPER = "flipper"
    GENERIC = "generic"
    UNKNOWN = "unknown"


@dataclass
class Device:
    """A connected hardware device.

    Attributes:
        port: Serial port path (e.g. COM3, /dev/ttyUSB0).
        name: Human-readable device name.
        firmware: Detected firmware identifier string.
        protocol: Communication protocol enum.
        connected: Whether the device is currently connected.
        serial_number: USB serial number if available.
        board_type: Hardware board type enum.
        baud_rate: Serial baud rate for this device.
        vid: USB vendor ID (hex string).
        pid: USB product ID (hex string).
        description: USB device description string.
    """

    port: str
    name: str = ""
    firmware: str = ""
    #: True when the operator manually FORCED this firmware (Broadcast force-firmware / Devices combo).
    #: A forced choice must survive the post-probe re-autodetect (which otherwise overwrites it).
    firmware_forced: bool = False
    #: For an LxveNode, the registered name of the firmware a person said the board it relays
    #: runs, or "" when none was chosen. Never taken from the node's own lines.
    relayed_firmware: str = ""
    protocol: Protocol = Protocol.UNKNOWN
    connected: bool = False
    serial_number: str = ""
    board_type: BoardType = BoardType.UNKNOWN
    #: The real esptool chip id ('esp32', 'esp32s3', 'esp32c3', ...) read via a NON-destructive chip_id
    #: probe (``flash_core.detect_chip`` / a "Detect chip" click). Empty until probed. Preferred over the
    #: USB-VID ``board_type`` guess, which collapses every classic ESP32 over a CP210x/CH340 bridge to an
    #: "unknown chip" — the root cause of clunky/unreliable auto-detect.
    detected_chip: str = ""
    baud_rate: int = 115200
    vid: str = ""
    pid: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    # Handshake/liveness state, set by the connect-time probe (src/core/handshake.py). Distinct from
    # ``connected`` (is the serial link open) — this is "did the firmware actually answer over that link":
    #   "unknown"  -- not probed yet (the default)
    #   "alive"    -- the firmware replied to a probe command
    #   "no-reply" -- probed over an open text-CLI link but got silence (dead / wrong baud / not really a CLI)
    #   "no-cli"   -- driver_type is stream/controlmap, so there is no text CLI to probe (honest, not a failure)
    health: str = "unknown"
    fw_banner: str = ""  # an identifying line captured from the probe reply (best-effort)
    # Capabilities the firmware reports about ITSELF at runtime over serial (a `device_info` event —
    # e.g. LxveOS's `status` line `caps=` bitmask, decoded to tokens), as opposed to the static
    # per-firmware map below. LxveOS reports its real radios at runtime, so a headless build that
    # statically declares nothing still surfaces wifi/ble once spoken. Empty until one lands.
    runtime_capabilities: "frozenset[str]" = frozenset()
    #: Live device telemetry from the same device_info (fw version, board, chip, ui, panel, the
    #: ready/planned/attachable+unavailable ops tally + ops_attach, heap, and LxveOS's tx: whether
    #: the build can transmit attacks at all). Refreshed per poll.
    telemetry: dict = field(default_factory=dict)
    #: Offensive-TX arm state a firmware reports over serial (an ``arm_state`` event from LxveOS
    #: ``arm``/``disarm``): "" (not said in this connection), "safe", "pending", "armed", or
    #: "tx_disabled" (offensive TX compiled out). Drives the device tab's ARM/SAFE lamp. Display-only.
    arm_state: str = ""
    #: Monotonic time the board last said its arm state, a change or the same word again. None
    #: until it says it in this connection. Never written out, so a state read before a restart
    #: cannot pass for fresh: the board drops PENDING and ARMED on its own without a word.
    arm_state_at: float | None = None
    #: How many times the board said its arm state in this run of the app. Two words said within
    #: one tick of the clock have the same arm_state_at. Not written out.
    arm_said: int = 0
    #: Monotonic time the present arm state began, as far as the app saw: the board said another
    #: state than before, or asked for a new code. The same word said again does not move it,
    #: since the board says pending and armed again until a command finds them over. None until
    #: a change is seen in this connection. Not written out.
    arm_state_since: float | None = None
    #: Monotonic time the app last sent the board an attack that found it armed within its 2
    #: minutes, which start again with it. Not written out.
    attack_sent_at: float | None = None
    #: Seconds the board gave for typing its code, with the arm line that said the state (None when
    #: that line gave none). Not written out, as arm_state_at.
    arm_window_s: int | None = None
    #: Attacks the board was seen to start in this connection and not seen to stop (an
    #: ``attack_seen`` event of LxveOS: its evil portal, karma access point, BLE keyboard), in the
    #: order seen. A disarm does not end them. Not written out.
    seen_running: tuple[str, ...] = ()
    #: Whether the board's last word on its gate was armed when a connection to it ended. A
    #: connection in which it said nothing leaves it as it was. Not written out.
    armed_when_ended: bool = False
    #: Attacks seen running when a connection ended, which the board has not said stopped since
    #: in answer to the app's own stop: the app sees no stop while it is not connected, and a
    #: board that started again says nothing of what it ran. Not written out.
    running_when_ended: tuple[str, ...] = ()
    #: Whether what running_when_ended or armed_when_ended holds was kept while the board's port
    #: was gone, and the board on the port now may be another one: the app could not tell it by
    #: its USB identity. Not written out.
    may_be_another: bool = False
    #: Why the board's last answer in this connection was not taken: "" (it was, or none came),
    #: "printing" (the board printed within the quiet time before it was asked) or "air" (it
    #: runs something that prints what other devices send, and the app sent it no stop). Not
    #: written out.
    not_taken: str = ""
    #: The most recent detector/watchlist alert this device reported (a parsed ``alert`` event's data:
    #: kind + its fields) and a session counter. A LxveOS detector firing (deauth attack, evil twin,
    #: tracker, watchlist hit, ...) would otherwise scroll past in the terminal; these let the device tab
    #: surface "a detector fired". Display-only; refreshed on each alert.
    last_alert: dict = field(default_factory=dict)
    alert_count: int = 0
    #: The most recent airspace-occupancy snapshot the device reported (a parsed ``snapshot`` event's
    #: data: aps / open / wps / bles / trackers / stas / alerts counts). Unlike an alert, this is a
    #: latest-wins situational summary (the LxveOS ``airspace`` command), NOT a counted stream — there is
    #: no counter. Display-only; the device tab surfaces it as an at-a-glance tile below the alert line.
    last_snapshot: dict = field(default_factory=dict)
    #: latest LxveNode ``link_state`` (tier / rssi / snr / latency_ms / dr / mode / role / peer / ...),
    #: merged latest-wins so a `stats`- or `tier`-only line updates its fields without clearing the rest.
    #: Feeds the Operate/Devices Link strip; empty until a relay node reports a link.
    link: dict = field(default_factory=dict)
    #: Monotonic time the last link_state frame was absorbed (0.0 = never). Lets the Link strip show a
    #: relay that has gone silent (no explicit DOWN frame) as stale instead of indefinitely live.
    link_ts: float = 0.0

    #: device_info keys kept as telemetry — identifying status-line fields EXCEPT the
    #: raw caps bitmask + its decoded tokens (those drive runtime_capabilities instead).
    #: target_said is the firmware an LxveNode line said the node relays, shown and never bound.
    _TELEMETRY_KEYS = ("fw", "board", "chip", "ui", "panel", "ops", "ops_attach", "heap",
                       "proto_version", "tx", "target_said")

    def __post_init__(self) -> None:
        if not self.name:
            self.name = f"Device@{self.port}"

    def apply_device_info(self, data: dict) -> bool:
        """Absorb a parsed ``device_info`` event's data — from a firmware reporting its identity
        over serial (e.g. LxveOS ``status``/``info``). Sets :attr:`runtime_capabilities` from the
        decoded ``caps_tokens`` and refreshes :attr:`telemetry` (fw/board/chip/ui/panel/ops/heap).
        Returns True if anything changed. Tolerant: absent keys are skipped, so both the rich
        ``status`` line and the smaller ``info`` block are accepted, and a firmware that reports no
        capabilities leaves ``runtime_capabilities`` untouched rather than clearing it."""
        if not isinstance(data, dict):
            return False
        changed = False
        tokens = data.get("caps_tokens")
        if isinstance(tokens, (list, tuple, set, frozenset)):
            new_caps = frozenset(str(t) for t in tokens)
            if new_caps != self.runtime_capabilities:
                self.runtime_capabilities = new_caps
                changed = True
        for key in self._TELEMETRY_KEYS:
            if key in data and self.telemetry.get(key) != data[key]:
                self.telemetry[key] = data[key]
                changed = True
        # Route the status line's arm= through apply_arm_state, so a firmware that disarms
        # WITHOUT a disarm event (watchdog reboot, brown-out, auto-timeout) is read SAFE once
        # it says so in answer to the app. apply_arm_state validates and is forward-compat, and
        # ignores a blank value, so an `info` block with no arm= never clears a live armed state.
        if data.get("arm"):
            changed = self.apply_arm_state(
                {"state": data["arm"], "answer": data.get("answer"), "air": data.get("air")}
            ) or changed
        return changed

    #: Arm-state tokens a firmware may report (LxveOS EVENT-PROTOCOL `arm` event `state=`). Any other
    #: string is still stored (forward-compat) — the UI just renders it verbatim rather than color-coding.
    _ARM_STATES = ("safe", "pending", "armed", "tx_disabled")

    def apply_arm_state(self, data: dict) -> bool:
        """Absorb a parsed ``arm_state`` event (LxveOS ``arm``/``disarm``): store the offensive-TX arm
        state string so the device tab can show a prominent ARM/SAFE lamp, and when it was said.
        Returns True if it changed.
        A missing/blank ``state`` is ignored (leaves the prior state intact), so a malformed line can
        never silently clear a live "armed" indicator. A word that would make the app less careful
        is taken only as the board's answer to the app, as the record of its connection said
        in the event (``src.core.hearing.doubt_of``). An answer that is not taken is counted,
        and why is kept."""
        if not isinstance(data, dict):
            return False
        state = data.get("state")
        if not isinstance(state, str) or not state:
            return False
        # A name another device chose can carry a whole line of the board's. Such a line costs
        # only care when it makes the app more careful, so only that kind is taken unasked.
        if self._lowers(state):
            doubt = doubt_of(data)
            if doubt is None:
                return False
            if doubt:
                self.not_taken = doubt
                self.arm_said += 1
                return False
        self.not_taken = ""
        self.arm_state_at = time.monotonic()
        self.arm_said += 1
        window = data.get("window")
        self.arm_window_s = window if isinstance(window, int) and window > 0 else None
        # A request gives a new code and a new window, whatever the state was before.
        if state != self.arm_state or self.arm_window_s is not None:
            self.arm_state_since = self.arm_state_at
        if state == self.arm_state:
            return False
        self.arm_state = state
        return True

    def _lowers(self, state: str) -> bool:
        """Whether the word *state* would make the app less careful than the board's last word:
        any word but armed, and waiting for a code but after not armed or cannot transmit. Each
        of those leads the app to say the board refuses an attack, or cannot make one."""
        return not (state == "armed"
                    or (state == "pending" and self.arm_state in ("safe", "tx_disabled")))

    def connection_ended(self) -> None:
        """A connection to the board ended, closed or lost. What the board said of its gate
        held for that connection, so it goes with its times. Whether its last word was armed,
        and what it was seen to start, are kept: the app sees no change while it is away."""
        if self.arm_state:
            self.armed_when_ended = self.arm_state == "armed"
            # That is this board's own word now. Only a run kept from before may be another's.
            self.may_be_another = self.may_be_another and bool(self.running_when_ended)
        self.running_when_ended += tuple(
            name for name in self.seen_running if name not in self.running_when_ended)
        self.seen_running = ()
        self._forget_gate()

    def given_back(self, gone: Device, same: bool) -> None:
        """Take, as the new record of a port, what the app saw *gone*, the record of the board on
        it before (its port went away, or this record is put over it), run when its connection
        ended, and whether it said armed then. *same* is whether this is known to be that board:
        then it also takes what a person said runs behind it, unless this record says its own."""
        self.running_when_ended = gone.running_when_ended
        self.armed_when_ended = gone.armed_when_ended
        self.may_be_another = gone.may_be_another or not same
        if same:
            self.relayed_firmware = self.relayed_firmware or gone.relayed_firmware

    def _forget_gate(self) -> None:
        self.arm_state = self.not_taken = ""
        self.arm_state_at = self.arm_state_since = self.attack_sent_at = None
        self.arm_window_s = None

    def apply_attack_seen(self, data: dict) -> None:
        """Absorb a parsed ``attack_seen`` event: an attack the board started, taken from
        anywhere, or those it ended, in this connection or before it. What ended is taken only
        as the board's answer to the app's own stop, as a word that would make the app less
        careful is (:meth:`apply_arm_state`)."""
        stopped = data.get("stopped", ())
        if stopped:
            doubt = doubt_of(data)
            if doubt is None:
                return
            self.not_taken = doubt
            if doubt:
                return
        self.running_when_ended = tuple(n for n in self.running_when_ended if n not in stopped)
        self.may_be_another = self.may_be_another and bool(self.running_when_ended)
        running = tuple(name for name in self.seen_running if name not in stopped)
        started = data.get("started")
        if started and started not in running:
            running += (started,)
        self.seen_running = running

    def apply_alert(self, data: dict) -> bool:
        """Absorb a parsed ``alert`` event (a LxveOS detector firing: deauth / evil-twin / weak-AP /
        BLE tracker / rogue-HID / watchlist hit / ...). Stores it as the most-recent alert and bumps the
        session counter so the device tab can surface it rather than leaving it buried in the terminal
        scroll. Returns True (every alert is a distinct detection = news); a non-dict is ignored."""
        if not isinstance(data, dict):
            return False
        self.last_alert = dict(data)
        self.alert_count += 1
        return True

    def apply_snapshot(self, data: dict) -> bool:
        """Absorb a parsed ``snapshot`` event — the LxveOS ``airspace`` occupancy summary (AP + open/WPS
        splits, BLE + known-tracker counts, client + alert tallies). Latest-wins with change-detect: store
        a copy and return True only when it differs from the last snapshot, so a repeated identical
        periodic summary is a no-op. Unlike :meth:`apply_alert` there is NO counter — a snapshot is
        current state, not a distinct detection. A non-dict is ignored."""
        if not isinstance(data, dict):
            return False
        new = dict(data)
        if new == self.last_snapshot:
            return False
        self.last_snapshot = new
        return True

    def apply_link_state(self, data: dict) -> bool:
        """Absorb a parsed ``link_state`` event (LxveNode ``link``/``tier``/``stats``/``tele``): merge the
        current link tier + quality so the Link strip can render "how is my link right now". Merge (not
        replace) so a `stats`-only or `tier`-only line updates its fields without clearing the rest. Returns
        True if anything changed. A non-dict is ignored (never clears a live link indicator)."""
        if not isinstance(data, dict):
            return False
        # Stamp last-heard on every valid frame (even an identical one — the relay is still alive) so
        # the Link strip can render a relay that has gone silent as stale instead of forever-live.
        self.link_ts = time.monotonic()
        merged = dict(self.link)
        merged.update(data)
        if merged == self.link:
            return False
        self.link = merged
        return True

    @property
    def display_name(self) -> str:
        """Formatted display string."""
        status = "connected" if self.connected else "disconnected"
        fw = f" [{self.firmware}]" if self.firmware else ""
        return f"{self.name} ({self.port}){fw} — {status}"

    @property
    def capabilities(self) -> "frozenset[str]":
        """Capability tokens this node's firmware supports (wifi / ble / subghz / nfc / ir / gps / lora / …).
        A read-only view over the protocol capability map, so a connected device can be treated as a node with
        known abilities (network view + Broadcast/AutoRouter applicability). Empty for an unknown firmware or
        one that declares none. The firmware identifier is the lookup key; the protocol enum is the fallback.

        Prefers the firmware's RUNTIME-reported capabilities when a device_info has landed
        (:attr:`runtime_capabilities`) — a board reporting its radios over serial (LxveOS) is
        described by what it actually said, not by a static map that may declare nothing for it."""
        if self.runtime_capabilities:
            return self.runtime_capabilities
        from src.protocols import (
            capabilities_for,  # lazy: keep models independent of the protocols package
        )
        return capabilities_for(self.firmware or self.protocol.value)

    @property
    def relays(self) -> str:
        """The firmware a person said runs on the board this LxveNode relays, or "" when none was
        chosen or this board is no LxveNode."""
        from src.protocols import resolve_protocol_name  # lazy, as above
        return self.relayed_firmware if resolve_protocol_name(self.firmware) == "lxvenode" else ""

    @property
    def driver_type(self) -> str:
        """How CC talks to this node: "text-cli" (a line-based command shell — the default), "stream" (a
        binary/framed link with no text command channel, e.g. Meshtastic protobuf), or "controlmap" (no serial
        command channel at all, e.g. BlueJammer's web UI). Read-only view over the protocol map — lets a node
        say honestly whether it even has a sendable command channel. The firmware identifier is the lookup key;
        the protocol enum is the fallback."""
        from src.protocols import (
            driver_type_for,  # lazy: keep models independent of the protocols package
        )
        return driver_type_for(self.firmware or self.protocol.value)

    def to_dict(self) -> dict:
        """Serialize to a plain dict."""
        return {
            "port": self.port,
            "name": self.name,
            "firmware": self.firmware,
            # Round-trip the forced-firmware flag too, else from_dict resets it to False and a later
            # post-probe re-autodetect could silently overwrite a manual firmware choice.
            "firmware_forced": self.firmware_forced,
            "relayed_firmware": self.relayed_firmware,
            "protocol": self.protocol.value,
            "connected": self.connected,
            "serial_number": self.serial_number,
            "board_type": self.board_type.value,
            # Keep the non-destructive esptool result distinct from the USB-derived
            # board_type guess. Consumers use this to reject incompatible artifacts.
            "detected_chip": self.detected_chip,
            "baud_rate": self.baud_rate,
            "vid": self.vid,
            "pid": self.pid,
            "description": self.description,
            "tags": self.tags,
            "health": self.health,
            "fw_banner": self.fw_banner,
            # frozenset isn't JSON-serializable; persist as a sorted list, restored in from_dict.
            "runtime_capabilities": sorted(self.runtime_capabilities),
            "telemetry": dict(self.telemetry),
            "arm_state": self.arm_state,
            "last_alert": dict(self.last_alert),
            "alert_count": self.alert_count,
            "last_snapshot": dict(self.last_snapshot),
            # Link state is live device truth consumed by every UI surface. Return a
            # copy so callers cannot mutate the model through the serialized payload.
            "link": dict(self.link),
            "link_ts": self.link_ts,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Device:
        """Deserialize from a plain dict."""
        data = dict(data)
        for fresh in ("arm_state_at", "arm_state_since", "attack_sent_at"):
            data.pop(fresh, None)
        data["protocol"] = Protocol(data.get("protocol", "unknown"))
        data["board_type"] = BoardType(data.get("board_type", "unknown"))
        # runtime_capabilities round-trips through a list (see to_dict) -> back to a frozenset.
        if "runtime_capabilities" in data:
            data["runtime_capabilities"] = frozenset(data["runtime_capabilities"])
        return cls(**data)
