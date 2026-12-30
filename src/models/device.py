"""Connected hardware and its reported state."""

from __future__ import annotations

import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from src.core.hearing import Standing, standing_of

if TYPE_CHECKING:
    from src.core.observe.feed import Heard
    from src.protocols.events import BoardSaid


class BoardType(Enum):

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

    MARAUDER = "marauder"
    GHOST_ESP = "ghost-esp"
    BRUCE = "bruce"
    HALEHOUND = "halehound"
    MESHTASTIC = "meshtastic"
    FLIPPER = "flipper"
    GENERIC = "generic"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AppWork:
    first_sent_at: float
    last_sent_at: float
    first_sent_time: float
    last_sent_time: float
    last_command: str
    stop_sent_time: float | None = None


@dataclass
class Device:
    """A device on a serial port. firmware holds the detected identifier and name is for
    display. USB vid and pid are hex strings. The serial number is optional.
    """

    port: str
    name: str = ""
    firmware: str = ""
    #: A manual firmware choice must survive automatic detection after a probe.
    firmware_forced: bool = False
    #: For an LxveNode, the registered name of the firmware a person said the board it relays
    #: runs, or "" when none was chosen. Never taken from the node's own lines.
    relayed_firmware: str = ""
    protocol: Protocol = Protocol.UNKNOWN
    connected: bool = False
    serial_number: str = ""
    board_type: BoardType = BoardType.UNKNOWN
    #: The read-only chip_id probe takes precedence over board_type. USB identifiers often
    #: identify only the CP210x or CH340 bridge. Empty until probed.
    detected_chip: str = ""
    baud_rate: int = 115200
    vid: str = ""
    pid: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    # An open serial link does not mean the firmware answered. The probe distinguishes silence
    # (no-reply) from an untested link (unknown) and a driver without a text CLI (no-cli).
    health: str = "unknown"
    fw_banner: str = ""  # an identifying line captured from the probe reply (best-effort)
    # A headless build can report radios at runtime even when its static capability list is
    # empty. Keep the decoded device_info flags here.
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
    app_work: AppWork | None = None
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
    #: The device tab shows the latest airspace counts. Each snapshot replaces the last one, so
    #: there is no event counter.
    last_snapshot: dict = field(default_factory=dict)
    #: latest LxveNode ``link_state`` (tier / rssi / snr / latency_ms / dr / mode / role / peer / ...),
    #: merged latest-wins so a `stats`- or `tier`-only line updates its fields without clearing the rest.
    #: Feeds the Operate/Devices Link strip; empty until a relay node reports a link.
    link: dict = field(default_factory=dict)
    #: Monotonic time the last link_state frame was absorbed (0.0 = never). Lets the Link strip show a
    #: relay that has gone silent (no explicit DOWN frame) as stale instead of indefinitely live.
    link_ts: float = 0.0

    #: Keep capability flags in runtime_capabilities. The reported relay target in target_said is
    #: for display only and cannot bind a firmware.
    _TELEMETRY_KEYS = ("fw", "board", "chip", "ui", "panel", "ops", "ops_attach", "heap",
                       "proto_version", "tx", "target_said")

    def __post_init__(self) -> None:
        if not self.name:
            self.name = f"Device@{self.port}"

    def take(self, event: BoardSaid, heard: Heard) -> None:
        """Take what the board said, as a record, heard when *heard* says.

        Raises:
            TypeError: No rule here takes a record of its class, so whoever registered this
                for it is at fault.
        """
        # Lazy: src.protocols loads the device manager, which imports this module.
        from src.protocols.events import ArmSaid, AttackStarted, AttackStopped, InfoSaid
        match event:
            case ArmSaid():
                self._take_gate(event.said, event.window_s, event.standing, heard.at)
            case AttackStarted():
                self._take_attacks(event.name, (), Standing.UNASKED)
            case AttackStopped():
                self._take_attacks(None, event.names, event.standing)
            case InfoSaid():
                self._take_info(event.capabilities, event.data, event.arm or "", event.standing,
                                heard.at)
            case _:
                raise TypeError(f"Device.take has no rule for {type(event).__name__}")

    def apply_device_info(self, data: dict) -> bool:
        """Update runtime_capabilities from decoded caps_tokens and refresh telemetry.
        Return True on change. Skip absent fields so a shorter info reply can follow a
        full status report without clearing capabilities.
        """
        if not isinstance(data, dict):
            return False
        tokens = data.get("caps_tokens")
        if not isinstance(tokens, (list, tuple, set, frozenset)):
            tokens = None
        arm = data.get("arm")
        return self._take_info(tokens, data, arm if isinstance(arm, str) else "",
                               standing_of(data), time.monotonic())

    def _take_info(self, capabilities: Collection[object] | None, telemetry: Mapping[str, object],
                   arm: str, standing: Standing, at: float) -> bool:
        """What the board says it is. *standing* is that of *arm*, its word on its gate, "" when
        it said none. Whether anything changed."""
        changed = False
        if capabilities is not None:
            new_caps = frozenset(str(token) for token in capabilities)
            if new_caps != self.runtime_capabilities:
                self.runtime_capabilities = new_caps
                changed = True
        for key in self._TELEMETRY_KEYS:
            if key in telemetry and self.telemetry.get(key) != telemetry[key]:
                self.telemetry[key] = telemetry[key]
                changed = True
        # A reboot or timeout can disarm the board without an event. Apply status replies
        # through the same rule so a missing arm value leaves the current state intact.
        if arm:
            changed = self._take_gate(arm, None, standing, at) or changed
        return changed

    #: Keep unknown states for display without assigning a color.
    _ARM_STATES = ("safe", "pending", "armed", "tx_disabled")

    def apply_arm_state(self, data: dict) -> bool:
        """Absorb a parsed ``arm_state`` event (LxveOS ``arm``/``disarm``): store the offensive-TX arm
        state string so the device tab can show a prominent ARM/SAFE lamp, and when it was said.
        Returns True if it changed.
        A missing/blank ``state`` is ignored (leaves the prior state intact), so a malformed line can
        never silently clear a live "armed" indicator. A word that would make the app less careful
        is taken only as the board's answer to the app, as the record of its connection said
        in the event (``src.core.hearing.standing_of``). An answer that is not taken is counted,
        and why is kept."""
        if not isinstance(data, dict):
            return False
        state = data.get("state")
        if not isinstance(state, str) or not state:
            return False
        window = data.get("window")
        return self._take_gate(state, window if isinstance(window, int) and window > 0 else None,
                               standing_of(data), time.monotonic())

    def _take_gate(self, state: str, window_s: int | None, standing: Standing, at: float) -> bool:
        """The board's word *state* on its gate, said at *at*. Whether the state changed."""
        # A name another device chose can carry a whole line of the board's. Such a line costs
        # only care when it makes the app more careful, so only that kind is taken unasked.
        if self._lowers(state):
            if standing is Standing.UNASKED:
                return False
            if standing.doubted:
                self.not_taken = standing.value
                self.arm_said += 1
                return False
        self.not_taken = ""
        self.arm_state_at = at
        self.arm_said += 1
        self.arm_window_s = window_s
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
        self.app_work = None
        self._forget_gate()

    def given_back(self, gone: Device, same: bool) -> None:
        """Take, as the new record of a port, what the app saw *gone*, the record of the board on
        it before (its port went away, or this record is put over it), run when its connection
        ended, and whether it said armed then. *same* is whether this is known to be that board."""
        self.running_when_ended = gone.running_when_ended
        self.armed_when_ended = gone.armed_when_ended
        self.may_be_another = gone.may_be_another or not same

    def _forget_gate(self) -> None:
        self.arm_state = self.not_taken = ""
        self.arm_state_at = self.arm_state_since = self.attack_sent_at = None
        self.arm_window_s = None

    def apply_attack_seen(self, data: dict) -> None:
        """Absorb a parsed ``attack_seen`` event: an attack the board started, taken from
        anywhere, or those it ended, in this connection or before it. What ended is taken only
        as the board's answer to the app's own stop, as a word that would make the app less
        careful is (:meth:`apply_arm_state`)."""
        self._take_attacks(data.get("started"), data.get("stopped", ()), standing_of(data))

    def _take_attacks(self, started: str | None, stopped: Collection[str],
                      standing: Standing) -> None:
        """The attack the board *started*, if any, and those it *stopped*, whose standing this
        is."""
        if stopped:
            if standing is Standing.UNASKED:
                return
            if standing.doubted:
                self.not_taken = standing.value
                return
            self.not_taken = ""
        self.running_when_ended = tuple(n for n in self.running_when_ended if n not in stopped)
        self.may_be_another = self.may_be_another and bool(self.running_when_ended)
        running = tuple(name for name in self.seen_running if name not in stopped)
        if started and started not in running:
            running += (started,)
        self.seen_running = running

    def apply_alert(self, data: dict) -> bool:
        """Keep the latest LxveOS detector alert and increment the session count for the
        device tab. Every alert is a distinct detection and returns True. Ignore
        non-dicts.
        """
        if not isinstance(data, dict):
            return False
        self.last_alert = dict(data)
        self.alert_count += 1
        return True

    def apply_snapshot(self, data: dict) -> bool:
        """Copy the latest LxveOS airspace summary. It counts APs (open and WPS
        included), BLE devices and known trackers, clients and alerts. Return True only
        for changes. Repeated snapshots describe current state and don't count as
        detections. Ignore non-dicts.
        """
        if not isinstance(data, dict):
            return False
        new = dict(data)
        if new == self.last_snapshot:
            return False
        self.last_snapshot = new
        return True

    def apply_link_state(self, data: dict) -> bool:
        """Merge LxveNode link, tier, stats and tele fields for the Link strip. Partial
        updates preserve other readings. Ignore non-dicts so they cannot clear a live
        indicator. Return True on change.
        """
        if not isinstance(data, dict):
            return False
        # Identical frames still show the relay is alive. Refresh the timestamp so only a silent
        # relay appears stale.
        self.link_ts = time.monotonic()
        merged = dict(self.link)
        merged.update(data)
        if merged == self.link:
            return False
        self.link = merged
        return True

    @property
    def display_name(self) -> str:
        status = "connected" if self.connected else "disconnected"
        fw = f" [{self.firmware}]" if self.firmware else ""
        return f"{self.name} ({self.port}){fw} — {status}"

    @property
    def capabilities(self) -> "frozenset[str]":
        """Read-only capability tokens for the network view, Broadcast and AutoRouter.
        Prefer runtime_capabilities from device_info because a board may report radios
        missing from the static map. Otherwise look up the firmware ID, falling back to
        the protocol enum. Unknown firmware or no declared capabilities gives an empty
        set.
        """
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
        from src.protocols import resolve_protocol_name
        return self.relayed_firmware if resolve_protocol_name(self.firmware) == "lxvenode" else ""

    @property
    def driver_type(self) -> str:
        """Read-only driver type by firmware ID, falling back to the protocol enum. The
        default text-cli accepts line commands. A stream such as Meshtastic uses binary
        frames without a text channel. A controlmap such as BlueJammer's web UI has no
        serial command channel.
        """
        from src.protocols import (
            driver_type_for,  # lazy: keep models independent of the protocols package
        )
        return driver_type_for(self.firmware or self.protocol.value)

    def to_dict(self) -> dict:
        return {
            "port": self.port,
            "name": self.name,
            "firmware": self.firmware,
            # Without this flag, the next probe could override a manual choice.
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
            # Copy the live link state so callers cannot change it through the serialized data.
            "link": dict(self.link),
            # A reader can have a different monotonic clock origin. Send Unix seconds.
            "link_ts": time.time() - (time.monotonic() - self.link_ts) if self.link_ts else 0.0,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Device:
        data = dict(data)
        if stamp := data.get("link_ts"):
            data["link_ts"] = time.monotonic() - (time.time() - stamp)
        for fresh in ("arm_state_at", "arm_state_since", "attack_sent_at"):
            data.pop(fresh, None)
        data["protocol"] = Protocol(data.get("protocol", "unknown"))
        data["board_type"] = BoardType(data.get("board_type", "unknown"))
        if "runtime_capabilities" in data:
            data["runtime_capabilities"] = frozenset(data["runtime_capabilities"])
        return cls(**data)
