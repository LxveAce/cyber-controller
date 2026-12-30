"""Dispatch a broadcast verb to connected boards. Each protocol's BROADCAST_CAPABILITIES
maps verbs to pre-commands and a command. Report every skipped board. The protocol
parser and TargetIngestor handle replies through the shared TargetPool.

- Safety is per the project guardrails: every line a board would be sent, pre-commands
  included, is judged by its firmware with ``safety.command_danger``, as every send of the web
  is; the whole fan-out is gated ONCE via ``safety.worst_of`` + ``should_confirm``
  (label/warn, never block). ``STOP_ALL`` is always safe and never gated.

Keep dispatch independent of Qt. Load protocols lazily because they import
BroadcastVerb from this module.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from enum import Enum, StrEnum
from threading import Event, Lock
from typing import Any

from src.core.device_manager import (
    BeforeWrite,
    ConnectionBinding,
    Origin,
    PortState,
    Stop,
    as_shown,
    stop_held,
)
from src.core.stop_order import STOP_ALL, Admission
from src.models.action import ActionCategory
from src.models.target import TargetType

log = logging.getLogger(__name__)


class BroadcastVerb(Enum):
    """Stable identity for each high-level broadcast action."""
    FIND_APS = "find_aps"
    SCAN_STATIONS = "scan_stations"
    BLE_SCAN = "ble_scan"
    SUBGHZ_SCAN = "subghz_scan"
    CAPTURE_HANDSHAKES = "capture_handshakes"
    DEAUTH_ALL = "deauth_all"
    BEACON_SPAM = "beacon_spam"
    BLE_SPAM = "ble_spam"
    MESH_RELAY = "mesh_relay"
    STOP_ALL = "stop_all"  # universal kill-switch, always safe, never gated
    CUSTOM = "custom"  # raw firmware commands have no broadcast button


def broadcast_capability(firmware: str, verb: BroadcastVerb):
    """The registered firmware's row for one verb, with its module for unknown-name reporting."""
    from src.protocols import get_protocol_module

    module = get_protocol_module(firmware)
    return module, getattr(module, "BROADCAST_CAPABILITIES", {}).get(verb) if module else None


def stop_lines(firmware: str) -> frozenset[str]:
    """The lines STOP ALL sends a board running *firmware*, which is what the app takes for a
    stop on that board. Empty for a firmware it does not know."""
    _, row = broadcast_capability(firmware, BroadcastVerb.STOP_ALL) if firmware else (None, None)
    if row is None:
        return frozenset()
    pre, command = row
    return frozenset((*pre, command))


@dataclass(frozen=True)
class BroadcastAction:
    """A high-level verb shown as one button; firmware-agnostic."""
    verb: BroadcastVerb
    label: str
    icon: str
    category: ActionCategory
    produces: TargetType | None = None
    base_danger: str = ""  # the least danger each board's plan has, whatever its lines read
    description: str = ""


@dataclass(frozen=True)
class ConcreteCommand:
    """One firmware's native realization of a BroadcastAction on one device."""
    port: str
    firmware: str
    pre_commands: tuple[str, ...]
    command: str
    #: The worst that the firmware's reading gives any one line, and at least the action's
    #: ``base_danger``.
    danger: str
    #: The connection the board was planned on, ``None`` when it had none. Its lines are
    #: written on that connection and no other.
    binding: ConnectionBinding | None
    #: The number of that connection: a port's next connection gets another.
    connection: int
    #: What the board's Dead Man's Switch gate was in doubt for when its STOP ALL was planned,
    #: else empty. Its lines are held back there.
    doubt: tuple[str, ...] = ()

    @property
    def lines(self) -> tuple[str, ...]:
        """What the board is sent, in order: the pre-commands, then the command."""
        return (*self.pre_commands, self.command)


#: Marauder's ``select -a all`` turns the mark of every network it listed over, and its attack
#: goes to the networks marked (CommandLine.cpp, v1.20.0: ``select``, ``attack -t deauth``).
_MARAUDER_SELECT_ALL = (
    "Marauder's select -a all switches the mark of every network. Networks marked before are "
    "unmarked, and the attack goes to the others.")


@dataclass
class BroadcastPlan:
    """The full per-device plan for one broadcast, BEFORE anything is sent."""
    action: BroadcastAction
    concrete: list[ConcreteCommand] = field(default_factory=list)
    skipped: list[tuple[str, str, str]] = field(default_factory=list)  # (port, firmware, reason)
    #: The kind of each board's reason in ``skipped``, by its port (a ``KIND_`` name).
    kinds: dict[str, str] = field(default_factory=dict)
    audit: dict[str, str] = field(default_factory=dict)
    # Keep the original identity evidence even if a board disconnects before dispatch.
    confidence: dict[str, dict[str, bool]] = field(default_factory=dict)
    pending: dict[str, int] = field(default_factory=dict)
    before_write: BeforeWrite | None = field(default=None, repr=False, compare=False)
    #: When the action was asked for. A board stopped since gets no line of it. A STOP ALL that
    #: holds one has taken its place among the stops already.
    admission: Admission | None = field(default=None, repr=False, compare=False)
    would: dict[str, str] = field(default_factory=dict)

    @property
    def worst_danger(self) -> str:
        from src.core import safety
        return safety.worst_of(*(c.danger for c in self.concrete))

    @property
    def signature(self) -> str:
        """The SHA-256 of the verb and of each board's port, firmware, lines and connection
        number, in the order of the ports: the same boards and lines on the same connections
        give the same signature, and a board swapped or relinked since gives another."""
        boards = sorted((c.port, c.firmware, c.lines, c.connection) for c in self.concrete)
        return hashlib.sha256(
            json.dumps([self.action.verb.value, boards]).encode("utf-8")).hexdigest()

    @property
    def to_send(self) -> str:
        """The intent's label and each board's lines, as a person is asked about them, with
        what the lines do that they do not say. A line of presses is shown as the key."""
        from src.core.action_resolver import as_one
        from src.protocols import resolve_protocol_name
        to_send = "\n".join([self.action.label, *(
            f"{c.port} ({c.firmware}): {as_one(c.lines)}" for c in self.concrete)])
        if any(resolve_protocol_name(c.firmware) == "marauder" and "select -a all" in c.pre_commands
               for c in self.concrete):
            to_send += "\n\n" + _MARAUDER_SELECT_ALL
        return to_send

    def to_dict(self) -> dict[str, Any]:
        """The plan as a page shows it before anything is sent. *words* are what a person is
        asked with, naming every board's lines, and are empty when the plan is safe. A line of
        presses is shown as the key."""
        from src.core import safety
        danger = self.worst_danger
        return {
            "verb": self.action.verb.value,
            "label": self.action.label,
            "category": self.action.category.value,
            "danger": danger,
            "words": safety.lab_only_warning_text(self.to_send, danger) if danger else "",
            "boards": [{"port": c.port, "firmware": c.firmware,
                        "lines": list(map(as_shown, c.lines)), "danger": c.danger}
                       for c in self.concrete],
            "skipped": [{"port": port, "firmware": firmware, "reason": reason}
                        for port, firmware, reason in self.skipped],
        }


class BroadcastStatus(StrEnum):
    """What became of one board's lines in a broadcast."""
    #: Every line was written.
    SENT = "sent"
    #: A line was refused or not written, or STOP ALL found the port held to the end of its wait.
    FAILED = "failed"
    #: STOP ALL held back at a gate in doubt; nothing was written.
    HELD = "held"
    #: A write that may have reached the board.
    UNKNOWN = "unknown"
    #: Another run holds the port, or the board has nothing to send for this verb.
    SKIPPED = "skipped"
    #: The broadcast waits for a person to confirm it; nothing was sent.
    NEEDS_CONFIRM = "needs-confirm"
    #: When the port is free, the app checks whether it can send the owed STOP ALL.
    OWED = "owed"
    #: Another STOP ALL was written after this one was pressed; nothing was written again.
    ALREADY_STOPPING = "already_stopping"


@dataclass
class BroadcastResult:
    """Outcome of dispatching one device's concrete command. *written* counts the lines the app
    saw written, of the *of* that board was to be sent."""
    port: str
    firmware: str
    command: str
    status: BroadcastStatus
    detail: str = ""
    written: int = 0
    of: int = 0
    said: str | None = None
    lines: tuple[str, ...] | None = None
    #: A STOP ALL whose every line went, the lines of a firmware that no person chose and that
    #: the board's connection did not prove.
    unproven: bool = False
    #: The kind of reason no line went (a ``KIND_`` name), where a page keeps it apart: a board
    #: that was skipped, or one whose port stayed held for all of STOP ALL's wait. Else empty.
    kind: str = ""
    #: Whether a person chose the firmware whose STOP ALL lines were picked for the board.
    chosen: bool = False
    #: Whether the board's connection had not proved that firmware when the lines were picked,
    #: whoever named it and whatever became of the lines. ``unproven`` is the narrower case.
    unidentified: bool = False
    owed_id: int | None = None
    picked: bool = False


#: Why a board waiting at its Dead Man's Switch prompt is left out of a plan.
AT_GATE = "waiting at its Dead Man's Switch prompt"
#: Why a firmware with no line for an intent is left out of its plan.
UNSUPPORTED = "unsupported by this firmware"
#: The kinds of reason a board gets no line of an intent, for a page that keeps them apart: its
#: firmware has no line for the intent; it is an LxveNode, and the board behind it is not sent
#: through it; it waits at its Dead Man's Switch prompt; the app has no firmware name for it; a
#: flash holds its port; it has no live connection; another action held its port.
KIND_UNSUPPORTED = "unsupported"
KIND_BEHIND_NODE = "behind_node"
KIND_AT_GATE = "at_gate"
KIND_FIRMWARE_UNKNOWN = "firmware_unknown"
KIND_FLASHING = "flashing"
KIND_NOT_CONNECTED = "not_connected"
KIND_BUSY = "busy"
KIND_OWED = "owed"
OWED_STOP = ("STOP ALL has not gone to {port}: another action holds it. The board may still be "
             "transmitting. When the port is free, the app checks whether it can send the stop.")
ALREADY_OWED = "STOP ALL is already owed for {port}. Nothing was sent for this press."
ALREADY_STOPPING = ("Another STOP ALL was written to {port} after this one was pressed. "
                    "Nothing was written again for this press.")
CHOSEN_STOP = ("The firmware was chosen by you and is unverified. The app cannot tell whether "
               "the board stopped transmitting.")
CHOSEN_STOP_IDENTIFIED = ("The firmware was chosen by you. The app cannot tell whether the "
                          "board stopped transmitting.")
UNPROVEN_STOP = ("STOP ALL sent {port} the stop line of {firmware}, the firmware the app "
                 "remembered for it. The app has no proof that the board runs {firmware} now, "
                 "so the board may not have taken that line and may still be transmitting.")
STOP_ALL_NOT_SENT = ("STOP ALL sent this board nothing. The board may still be transmitting.")
# A separate link can get its own stop over the same wire.
NODE_NOT_STOPPED = ("{port} is an LxveNode, which has nothing of its own to stop. STOP ALL typed "
                    "nothing into {port} for a board behind it.")
TYPE_THE_STOP = (" To stop that board, type {lines} in {port}'s terminal. The app does not take "
                 "its word that it stopped, so what the app shows of it stays: check the board "
                 "itself.")

#: How long a broadcast waits for every board's lines before it gives its account, in all.
#: STOP ALL first waits as long again for a port that another action holds.
WAIT_SECONDS = 10.0
ANSWER_SECONDS = 2.0

STOP_PLAN_KINDS = ("try", "held", KIND_OWED, "changed", KIND_UNSUPPORTED, KIND_BEHIND_NODE,
                   KIND_AT_GATE, KIND_FIRMWARE_UNKNOWN, KIND_FLASHING, KIND_NOT_CONNECTED)
STOP_PLAN_NOTE = (
    "What the app would try if STOP ALL were pressed now, read at one moment. If another "
    f"action holds a port at the press, STOP ALL waits up to {WAIT_SECONDS:g} seconds for it; "
    "after that the stop is left owed for the port, or the result says it did not go or may "
    "still go. The app sends lines and cannot tell whether a board stops. This lists boards "
    "only: STOP ALL for every board also asks this app's own work to stop.")


@dataclass(frozen=True)
class StopPlanRow:
    port: str
    firmware: str
    kind: str
    earlier: str
    firmware_chosen: bool
    firmware_unproven: bool
    words: str


#: A board's status in a broadcast, by what became of its lines (``action_resolver.send_held``).
_STATUS = {"sent": BroadcastStatus.SENT, "refused": BroadcastStatus.FAILED,
           "partly": BroadcastStatus.FAILED, "unknown": BroadcastStatus.UNKNOWN,
           "busy": BroadcastStatus.SKIPPED}


_I_SCAN, _I_STA, _I_BLE, _I_SUB = "\U0001F4E1", "\U0001F465", "\U0001F537", "\U0001F4FB"
_I_CAP, _I_DEAUTH, _I_BEACON, _I_SPAM, _I_MESH, _I_STOP = (
    "\U0001F4BE", "⚡", "\U0001F4E2", "\U0001F4F6", "\U0001F578", "\U0001F6D1")

BROADCAST_ACTIONS: dict[BroadcastVerb, BroadcastAction] = {
    BroadcastVerb.FIND_APS: BroadcastAction(
        BroadcastVerb.FIND_APS, "Find APs", _I_SCAN, ActionCategory.SCAN, TargetType.AP,
        description="Scan for WiFi access points on every capable radio at once."),
    BroadcastVerb.SCAN_STATIONS: BroadcastAction(
        BroadcastVerb.SCAN_STATIONS, "Scan Stations", _I_STA, ActionCategory.SCAN, TargetType.CLIENT,
        description="Scan for WiFi client stations."),
    BroadcastVerb.BLE_SCAN: BroadcastAction(
        BroadcastVerb.BLE_SCAN, "BLE Scan", _I_BLE, ActionCategory.SCAN, TargetType.BLE,
        description="Scan for Bluetooth Low Energy devices."),
    BroadcastVerb.SUBGHZ_SCAN: BroadcastAction(
        BroadcastVerb.SUBGHZ_SCAN, "SubGHz Scan", _I_SUB, ActionCategory.SCAN, TargetType.SUBGHZ,
        description="Scan the Sub-GHz spectrum (CC1101-equipped radios)."),
    BroadcastVerb.CAPTURE_HANDSHAKES: BroadcastAction(
        BroadcastVerb.CAPTURE_HANDSHAKES, "Capture Handshakes", _I_CAP, ActionCategory.CAPTURE,
        description="Start WPA handshake / PMKID capture."),
    BroadcastVerb.DEAUTH_ALL: BroadcastAction(
        BroadcastVerb.DEAUTH_ALL, "Deauth All", _I_DEAUTH, ActionCategory.ATTACK,
        base_danger="lab-only", description="Deauth every scanned AP (controlled-lab only)."),
    BroadcastVerb.BEACON_SPAM: BroadcastAction(
        BroadcastVerb.BEACON_SPAM, "Beacon Spam", _I_BEACON, ActionCategory.ATTACK,
        base_danger="lab-only", description="Flood fake beacon frames (controlled-lab only)."),
    BroadcastVerb.BLE_SPAM: BroadcastAction(
        BroadcastVerb.BLE_SPAM, "BLE Spam", _I_SPAM, ActionCategory.ATTACK,
        base_danger="lab-only", description="BLE advertisement spam (controlled-lab only)."),
    # Meshtastic uses a protobuf stream and has no text command for MESH_RELAY.
    BroadcastVerb.STOP_ALL: BroadcastAction(
        BroadcastVerb.STOP_ALL, "STOP ALL", _I_STOP, ActionCategory.UTILITY,
        description="Stop the current operation on every device. Always safe."),
}


class _StopAnswer:
    """The first line a board printed, once the last line of a stop began to go to it, that its
    firmware reads as an answer to a stop. The listener is on before the write so that no line
    after it is missed; a line heard before the write answers something earlier, so it is
    dropped."""

    def __init__(self) -> None:
        self.module: Any = None
        #: The board's line as a person reads it, and what its firmware means by it.
        self.answer: list[tuple[str, str]] = []
        self.heard = Event()
        self._lock = Lock()
        self._written = False
        self._open = True

    def on_line(self, line: str) -> None:
        module = self.module
        meaning = None if module is None else module.stop_answer(line)
        if meaning is None:
            return
        with self._lock:
            if self._open and self._written and not self.answer:
                self.answer.append((module.without_colour(line), meaning))
                self.heard.set()

    def before_write(self) -> Callable[[], None]:
        """Called as each line of the stop is about to be written: only a line heard after the
        last one began to go can answer the stop."""
        with self._lock:
            self._written = True
            self.answer.clear()
            self.heard.clear()
        return lambda: None

    def close(self) -> None:
        with self._lock:
            self._open = False


def stop_of(name: str, lines: Collection[str]) -> str:
    """The stop *lines* of the firmware a person knows as *name*, counted."""
    counted = "stop line" if len(lines) == 1 else f"{len(lines)} stop lines"
    return f"the {counted} of {name}"


def only_stop_of(name: str, lines: Collection[str]) -> str:
    """What a STOP ALL that waits sends once its pick is known. It says "only", since the stop
    can still be withdrawn, refused or cut off: no other line is sent, and perhaps none is."""
    return f"only {stop_of(name, lines)}" if lines else "nothing"


def _waiting_pick(pressed: str, lines: tuple[str, ...],
                  firmware: str) -> tuple[str, tuple[str, ...]]:
    """Whose stop, and which lines, a STOP ALL that waited sends a board named *firmware*.

    As on a press that waits, it is the stop of the name the board has at the send: a line of the
    older name may do nothing on it. For a name without a stop of its own it is the *lines* it was
    *pressed* with. A node's port and a board that takes no text command have none."""
    from src.protocols import driver_type_for, resolve_protocol_name
    if resolve_protocol_name(firmware) == "lxvenode" or driver_type_for(firmware) != "text-cli":
        return pressed, ()
    _, row = broadcast_capability(firmware, BroadcastVerb.STOP_ALL)
    return (pressed, lines) if row is None else (firmware, (*row[0], row[1]))


def waiting_stop_sends(dm: Any, port: str,
                       firmware: str | None = None) -> tuple[str, tuple[str, ...]] | None:
    """Whose stop, and which lines, the STOP ALL that waits for the live connection on *port*
    would send if the board were named *firmware* when the port is free: by default the name it
    has now, and with ``""`` no name. ``None`` when none waits."""
    waits = dm.waiting_stop(port)
    if waits is None:
        return None
    if firmware is None:
        device = dm.get_device(port)
        firmware = device.firmware if device is not None else ""
    return _waiting_pick(*waits, firmware)


class BroadcastEngine:
    """Resolves a verb to per-device native commands and fans them out simultaneously."""

    def __init__(self, device_manager: Any, event_bus: Any,
                 action_registry: dict[BroadcastVerb, BroadcastAction] | None = None, *,
                 busy: Callable[[str], bool] | None = None,
                 prints_from_air: Callable[[str], tuple[str, ...] | None] | None = None,
                 answer_seconds: float = ANSWER_SECONDS) -> None:
        self._dm = device_manager
        self._bus = event_bus
        self._actions = action_registry or BROADCAST_ACTIONS
        #: Whether a flash holds a port.
        self._busy = busy
        self._prints_from_air = prints_from_air
        self._answer_seconds = answer_seconds
        self._lock = threading.Lock()
        #: The last connection each port was planned on, and its number (see :meth:`_bound`).
        self._numbered: dict[str, tuple[ConnectionBinding, int]] = {}
        self._numbers = itertools.count(1)
        self._dm.set_owed_stop_sender(self._send_owed_stop)

    def _send_owed_stop(self, owed: dict) -> dict:
        from src.core.action_resolver import send_chosen_stop
        from src.protocols import get_protocol_module, resolve_protocol_name
        port, binding = owed["port"], owed["binding"]
        if self._dm.bind(port) != binding:
            return {"state": "not_sent", "detail": "The connection changed. Nothing was sent."}
        whose, lines = owed["firmware"], owed["lines"]
        module = None
        listen = False
        listener = _StopAnswer()
        on_line = listener.on_line
        conn = binding.conn

        def lines_for(firmware: str) -> tuple[tuple[str, ...], str]:
            nonlocal whose, lines, module, listen
            picked, its_lines = _waiting_pick(whose, lines, firmware)
            if not its_lines:
                why = ("The port belongs to a node now."
                       if resolve_protocol_name(firmware) == "lxvenode" else
                       f"The device on {port} has no text command channel.")
                return (), f"{why} Nothing was sent."
            whose, lines = picked, its_lines
            module = listener.module = get_protocol_module(whose)
            listen = (callable(getattr(module, "stop_answer", None))
                      and binding.wire is not None and binding.wire.conn is conn
                      and callable(getattr(conn, "on_line", None))
                      and callable(getattr(conn, "remove_line_callback", None)))
            if listen:
                conn.on_line(on_line)
            return lines, ""

        try:
            sent = send_chosen_stop(self._dm, port, binding, lines_for, Origin.BROADCAST,
                                    wait=0.0, stopping=Stop(STOP_ALL),
                                    before_write=listener.before_write)
            if listen and sent.outcome == "sent" and not sent.detail:
                listener.heard.wait(self._answer_seconds)
        finally:
            if listen:
                listener.close()
                conn.remove_line_callback(on_line)
        state = {"sent": "sent", "refused": "not_sent", "partly": "not_sent",
                 "unknown": "unknown", "busy": "not_sent"}[sent.outcome]
        detail = sent.detail
        if state == "sent":
            detail = self._stop_sent_words(module, port, binding, detail, listen,
                                           listener.answer)
        if sent.outcome == "refused" and not detail:
            detail = "STOP ALL was refused. Nothing was sent."
        result = {"state": state, "detail": detail, "written": sent.written,
                  "firmware": whose, "lines": lines, "of": len(lines)}
        if sent.selection is not None and sent.lines and sent.selection.firmware == whose:
            result.update(firmware_chosen=sent.selection.forced,
                          firmware_unproven=not sent.selection.identified)
        if listener.answer:
            result["said"] = listener.answer[0][0]
        self._publish("action.executed", {"port": port, "firmware": whose,
                                        "command": as_shown(lines[-1]),
                                        "status": state, "detail": detail, "source": "broadcast"})
        return result

    def _stop_sent_words(self, module: Any, port: str, binding: ConnectionBinding, detail: str,
                         listened: bool, answer: list[tuple[str, str]]) -> str:
        """What a STOP ALL whose every line went says of *port*, whether it went at once or was
        owed until the port was let go. *detail* is what the send said of the line, *answer*
        the first line the board printed that its firmware reads as an answer to a stop.

        The answer ends the app's record of what it started on *port* only when the port's record
        knows that nothing printing what other devices send runs there: otherwise a device
        nearby can write the same line, and the record stays until the person puts it aside."""
        if listened and not detail:
            if not answer:
                return module.STOP_ALL_PRINTED_NOTHING.format(port=port, n=self._answer_seconds)
            nothing_from_air = (self._prints_from_air is not None
                                and self._prints_from_air(port) == ())
            if nothing_from_air and self._dm.bind(port) == binding:
                from src.core import arm_gate
                device = self._dm.get_device(port)
                if device is not None:
                    arm_gate.note_stop_answered(device)
            air = (module.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR if nothing_from_air
                   else module.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR)
            return module.STOP_ALL_PRINTED.format(port=port, meaning=answer[0][1], air=air)
        return getattr(module, "STOP_ALL_LINE_LOW" if detail else "STOP_ALL_SENT",
                       "").format(port=port)

    def plan(self, verb: BroadcastVerb, ports: Collection[str] | None = None) -> BroadcastPlan:
        """Plan *verb* once per port, or for every connected board if *ports* is None.
        Report skipped boards, including named ports that are not connected. A single
        name instead of a collection raises TypeError.
        """
        if isinstance(ports, str):
            raise TypeError("ports is a collection of port names, not one name")
        named = None if ports is None else list(dict.fromkeys(ports))
        plan = BroadcastPlan(action=self._actions[verb])
        connected = self._dm.list_connected()
        for device in connected:
            if named is None or device.port in named:
                self._plan_device(device, verb, plan)
        here = {device.port for device in connected}
        for port in () if named is None else named:
            if port not in here:
                dev = self._dm.get_device(port)
                fw = (getattr(dev, "firmware", "") or "").strip() or "(unknown)"
                plan.skipped.append((port, fw, "not connected"))
                plan.kinds[port] = KIND_NOT_CONNECTED
                if verb is BroadcastVerb.STOP_ALL:
                    plan.would[port] = (f"{port} has no live connection. "
                                        "STOP ALL would send it nothing.")
                    plan.confidence[port] = {
                        "firmware_chosen": bool(getattr(dev, "firmware_forced", False)),
                        "firmware_unproven": True}
        return plan

    def stop_rows(self, plan: BroadcastPlan) -> tuple[StopPlanRow, ...]:
        """Describe a new press separately from any earlier stop for the same connection."""
        from src.protocols import PROTOCOL_DISPLAY_NAMES

        if plan.action.verb is not BroadcastVerb.STOP_ALL:
            raise ValueError("A stop plan requires STOP ALL")
        active = {(stop["port"], stop["owed_id"]): stop["state"]
                  for stop in self._dm.owed_stops() if stop["state"] in ("owed", "sending")}
        rows: dict[str, StopPlanRow] = {}

        def add(port: str, firmware: str, kind: str, earlier: str) -> None:
            words = plan.would[port]
            confidence = plan.confidence[port]
            if kind == "changed":
                words = (f"{port}: an earlier STOP ALL for it ended while the plan was read. "
                         "Read the plan again.")
            elif kind in ("try", KIND_OWED):
                if earlier == "sending":
                    words = (f"{port}: an earlier STOP ALL is going out to this board now. "
                             "A new press would send it nothing more.")
                name = PROTOCOL_DISPLAY_NAMES.get(firmware, firmware)
                if confidence["firmware_chosen"]:
                    words += f" You chose {name}"
                    if confidence["firmware_unproven"]:
                        words += "; the board has not proved it"
                    words += "."
                elif confidence["firmware_unproven"]:
                    words += f" The app remembered {name}; the board has not proved it."
            elif earlier == "owed":
                words += " An earlier STOP ALL still waits for this port."
            elif earlier == "sending":
                words += " An earlier STOP ALL is going out to it now."
            rows[port] = StopPlanRow(port, firmware, kind, earlier, **confidence, words=words)

        for board in plan.concrete:
            port = board.port
            earlier = active.get((port, plan.pending.get(port)), "none")
            if port in plan.pending:
                kind = KIND_OWED if earlier != "none" else "changed"
            else:
                kind = "held" if board.doubt else "try"
            add(port, board.firmware, kind, earlier)
        for port, firmware, _ in plan.skipped:
            if port in rows:
                continue
            bound = self._dm.bind(port)
            pending = self._dm.pending_stop_id(port, bound) if bound is not None else None
            add(port, "" if firmware == "(unknown)" else firmware, plan.kinds[port],
                active.get((port, pending), "none"))
        return tuple(rows.values())

    def plan_for_port(self, port: str, verb: BroadcastVerb) -> BroadcastPlan:
        return self.plan(verb, ports=[port])

    def plan_raw(
        self, port: str, command: str, *, pre_commands: tuple[str, ...] = (),
        label: str = "", category: ActionCategory = ActionCategory.UTILITY,
    ) -> BroadcastPlan:
        """Plan a firmware command from ``grouped_quick_commands`` as a CUSTOM action on
        one port. Report a missing device or firmware. Apply the usual per-line checks
        and confirmation before :meth:`dispatch` logs the activity and writes on a
        worker thread with the firmware's line ending.
        """
        action = BroadcastAction(
            verb=BroadcastVerb.CUSTOM, label=(label or command), icon="",
            category=category, description=f"Custom command: {command}")
        plan = BroadcastPlan(action=action)
        dev = self._dm.get_device(port)
        fw = ((getattr(dev, "firmware", "") or "").strip()) if dev is not None else ""
        if not fw:
            plan.skipped.append((port, "(unknown)", "firmware unknown"))
            plan.kinds[port] = KIND_FIRMWARE_UNKNOWN
            return plan
        plan.concrete.append(_concrete(action, port, fw, tuple(pre_commands), command,
                                       *self._bound(port)))
        return plan

    def _plan_device(self, device: Any, verb: BroadcastVerb, plan: BroadcastPlan) -> None:
        """Append *device*'s concrete command for *verb* to *plan* (or record why it's skipped).
        A board that must not be written to now is skipped before its firmware is looked at. A
        board whose gate is in doubt is skipped as one at its gate is, but for STOP ALL: that
        is planned and held back at the send, so that its account says why that board got
        nothing."""
        fw = (getattr(device, "firmware", "") or "").strip()
        port = getattr(device, "port", "?")

        def skipped(reason: str, kind: str, would: str) -> None:
            if verb is BroadcastVerb.STOP_ALL:
                plan.would[port] = would
                if getattr(device, "firmware_forced", False):
                    note = (CHOSEN_STOP_IDENTIFIED
                            if self._dm.port_state(port) is PortState.IDENTIFIED else CHOSEN_STOP)
                    reason += f" {note}"
                reason = reason.rstrip(".") + ". " + STOP_ALL_NOT_SENT
            plan.skipped.append((port, fw or "(unknown)", reason))
            plan.kinds[port] = kind

        binding, number = self._bound(port)
        if verb is BroadcastVerb.STOP_ALL:
            plan.confidence[port] = {
                "firmware_chosen": bool(getattr(device, "firmware_forced", False)),
                "firmware_unproven": not fw or binding is None
                or self._dm.port_state(port) is not PortState.IDENTIFIED}
        gate = self._dm.gate(port)
        if gate is not None and gate.relay and verb is BroadcastVerb.STOP_ALL:
            from src.core.device_manager import RELAY_STOP_HELD
            plan.skipped.append((port, fw or "(unknown)", RELAY_STOP_HELD.format(port=port)))
            plan.kinds[port] = KIND_BEHIND_NODE
            plan.would[port] = (f"{port}: STOP ALL would not be sent to the board behind it. "
                                "Use the board itself to stop it.")
            return
        doubt = () if gate is None else gate.doubt
        why, kind = self._untouchable(port, binding, gate is not None and not (
            verb is BroadcastVerb.STOP_ALL and doubt))
        if why:
            reason = {
                KIND_FLASHING: f"{port}: a flash holds this port.",
                KIND_AT_GATE: f"{port} waits at its Dead Man's Switch prompt.",
                KIND_NOT_CONNECTED: f"{port} has no live connection.",
            }[kind]
            skipped(why, kind, reason + " STOP ALL would send it nothing.")
            return
        if not fw:
            skipped("firmware unknown", KIND_FIRMWARE_UNKNOWN,
                    f"{port}: the app has no firmware name for this board. "
                    "STOP ALL would send it nothing.")
            return
        mod, row = broadcast_capability(fw, verb)
        if not mod:
            skipped("firmware unknown", KIND_FIRMWARE_UNKNOWN,
                    f"{port}: the app does not know the firmware name {fw}. "
                    "STOP ALL would send it nothing.")
            return
        if row is None:
            skipped(*_unsupported(device, verb))
            return
        pre, cmd = row
        board = _concrete(plan.action, port, fw, tuple(pre), cmd, binding, number, doubt)
        plan.concrete.append(board)
        if verb is BroadcastVerb.STOP_ALL and binding is not None:
            from src.protocols import PROTOCOL_DISPLAY_NAMES

            pending = self._dm.pending_stop_id(port, binding)
            if pending is not None:
                plan.pending[port] = pending
                words = (f"{port}: an earlier STOP ALL still waits for this port. "
                         "A new press would send it nothing more.")
                pick = waiting_stop_sends(self._dm, port, fw)
                if pick is not None:
                    whose, lines = pick
                    name = PROTOCOL_DISPLAY_NAMES.get(whose, whose)
                    words += (" By the name the board has now, the earlier one would send "
                              f"{only_stop_of(name, lines)} when the port is free.")
            elif doubt:
                words = (f"{port}: the app cannot tell whether this board waits at its Dead Man's "
                         "Switch prompt. STOP ALL would send it nothing.")
            else:
                name = PROTOCOL_DISPLAY_NAMES.get(fw, fw)
                words = f"{port}: STOP ALL would try {stop_of(name, board.lines)}."
            plan.would[port] = words

    def _untouchable(self, port: str, binding: ConnectionBinding | None,
                     at_gate: bool) -> tuple[str, str]:
        """Why the board on *port*, whose live connection is *binding*, must not be written to
        now, *at_gate* when it is left out at its Dead Man's Switch prompt, and the kind of that
        reason, or ``("", "")``."""
        if self._busy is not None and self._busy(port):
            return "busy with a flash", KIND_FLASHING
        if at_gate:
            return AT_GATE, KIND_AT_GATE
        if binding is None:
            return "no live connection", KIND_NOT_CONNECTED
        return "", ""

    def _bound(self, port: str) -> tuple[ConnectionBinding | None, int]:
        """The live connection on *port* and its number, or ``(None, 0)`` when there is none.
        A connection keeps its number, and the port's next one gets the next, so the number
        says that a board was swapped or its link came back, and nothing else."""
        binding = self._dm.bind(port)
        if binding is None:
            return None, 0
        with self._lock:
            seen = self._numbered.get(port)
            if seen is None or seen[0] != binding:
                seen = self._numbered[port] = (binding, next(self._numbers))
        return seen

    def connection(self, port: str) -> int:
        """The number of the live connection on *port*, 0 when it has none."""
        return self._bound(port)[1]

    def binding(self, port: str, connection: int) -> ConnectionBinding | None:
        """The live connection on *port* while it is still the one numbered *connection*, else
        ``None``. A send given it as ``bound`` is refused once the port has another."""
        binding, number = self._bound(port)
        return binding if connection and number == connection else None

    def available_verbs(self) -> dict[BroadcastVerb, int]:
        """verb -> count of connected devices that support it (for live button enable)."""
        return {v: len(self.plan(v).concrete) for v in self._actions}

    def supported_verbs(self, firmware: str) -> list[BroadcastVerb]:
        """Return ``BROADCAST_CAPABILITIES`` keys in registry order for the device
        buttons. Unknown firmware or no capabilities gives an empty result.
        """
        from src.protocols import get_protocol_module
        mod = get_protocol_module((firmware or "").strip()) if firmware else None
        caps = getattr(mod, "BROADCAST_CAPABILITIES", {}) if mod else {}
        return [v for v in self._actions if v in caps]

    def available_verbs_for(self, port: str) -> dict[BroadcastVerb, int]:
        """Map verbs to 1 or 0 for this device's buttons."""
        dev = self._dm.get_device(port)
        supported = set(self.supported_verbs(getattr(dev, "firmware", "") if dev else ""))
        return {v: (1 if v in supported else 0) for v in self._actions}

    def dispatch(self, plan: BroadcastPlan, confirmed: bool = False, *,
                 origin: Origin) -> list[BroadcastResult]:
        """Send a pre-approved plan. If the plan is dangerous and not *confirmed* by a literal
        ``True``, sends nothing and returns a single needs-confirmation sentinel (the UI owns the
        dialog).

        STOP ALL to a board whose Dead Man's Switch gate is in doubt is held back there, and
        that board is "held", with :func:`device_manager.stop_held`'s words.

        *origin* says who decided to broadcast. Each board's lines go on a thread of their own,
        on the connection the board was planned on, holding its port, and paced on a board the
        app has not identified (:func:`action_resolver.send_held`). A board unplugged, swapped
        or relinked since the plan was made gets nothing. A board that was replaced, gated or
        refused part way stops there and says how many lines went. A write that may have
        reached the board is "unknown", never "failed". A port that another run holds is
        skipped, but STOP ALL waits up to :data:`WAIT_SECONDS` for it, so that it stops what
        that run started and no line of the run comes after it, and says that it did not go if
        the port stays held. A board sent its STOP ALL carries its firmware's own words of what
        that does (``STOP_ALL_SENT`` of its protocol module), if it has any. When no person chose
        the firmware whose stop went, and the board's connection is not identified, its account
        then says that the app has no proof the board runs it (:data:`UNPROVEN_STOP`), and the
        result is marked ``unproven``. For a page, a result also names the kind of reason no
        line went, and says of the firmware whose stop was picked whether a person chose it and
        whether the connection had proved it (``kind``, ``chosen``, ``unidentified``). The
        results are in the order of the plan."""
        from src.core.action_resolver import send_held
        from src.core.command_secrets import lines_without_secrets
        from src.protocols import get_protocol_module
        if plan.worst_danger and confirmed is not True:
            return [BroadcastResult("", "", plan.action.label, BroadcastStatus.NEEDS_CONFIRM,
                                    plan.worst_danger)]
        stop = plan.action.verb is BroadcastVerb.STOP_ALL
        wait = WAIT_SECONDS if stop else 0.0
        if stop and plan.admission is None:
            self._dm.stop_order.ask([*(cc.port for cc in plan.concrete),
                                     *(port for port, _, _ in plan.skipped)])
        pressed = self._dm.stop_order.admit().place if stop else None

        self._publish("broadcast.started", {
            "verb": plan.action.verb.value, "label": plan.action.label,
            "count": len(plan.concrete),
            "skipped": [{"port": p, "firmware": f, "reason": r} for p, f, r in plan.skipped],
        })

        results: list[BroadcastResult | None] = [None] * len(plan.concrete)
        lock = threading.Lock()
        finalized = False  # set once we summarize; a slow worker must not append/publish after that

        def _send(at: int, cc: ConcreteCommand) -> None:
            nonlocal finalized
            sending = False
            said = None
            actual = cc
            selected_lines = cc.lines
            forced = False
            identified = False
            unproven = False
            picked = False
            kind = ""
            owed_id = plan.pending.get(cc.port)
            try:
                if owed_id is not None:
                    kind = KIND_OWED
                    status, written, detail = (BroadcastStatus.OWED, 0,
                                               ALREADY_OWED.format(port=cc.port))
                elif cc.binding is None:
                    if stop:
                        kind = KIND_NOT_CONNECTED
                    status, written, detail = BroadcastStatus.FAILED, 0, "no live connection"
                elif self._dm.bind(cc.port) != cc.binding:
                    if stop:
                        kind = KIND_NOT_CONNECTED
                    status, written, detail = BroadcastStatus.FAILED, 0, (
                        f"{cc.port} is not the connection this was planned on. Nothing was sent.")
                else:
                    sending = True
                    stopping = Stop(STOP_ALL, since=pressed)
                    module = None
                    conn = cc.binding.conn
                    listen = False
                    listener = _StopAnswer()
                    on_line = listener.on_line

                    try:
                        if stop:
                            from src.core.action_resolver import send_chosen_stop

                            def lines_for(fw: str) -> tuple[tuple[str, ...], str]:
                                nonlocal module, listen, kind
                                if not fw:
                                    kind = KIND_FIRMWARE_UNKNOWN
                                    return (), (f"STOP ALL was skipped for {cc.port}: "
                                                "its firmware is unknown.")
                                module = listener.module = get_protocol_module(fw)
                                _, row = broadcast_capability(fw, BroadcastVerb.STOP_ALL)
                                if row is None:
                                    kind = KIND_UNSUPPORTED
                                    return (), (f"STOP ALL was skipped for {cc.port}: {fw} has no "
                                                "STOP ALL line.")
                                pre, command = row
                                listen = (callable(getattr(module, "stop_answer", None))
                                          and cc.binding.wire is not None
                                          and cc.binding.wire.conn is conn
                                          and callable(getattr(conn, "on_line", None))
                                          and callable(getattr(conn, "remove_line_callback", None)))
                                if listen:
                                    conn.on_line(on_line)
                                return (*pre, command), ""

                            with self._dm.preparing_owed_stop(
                                    cc.port, cc.binding, cc.firmware, cc.lines,
                                    plan.audit):
                                stop_run = send_chosen_stop(
                                    self._dm, cc.port, cc.binding, lines_for,
                                    origin, wait=wait, stopping=stopping,
                                    before_write=listener.before_write)
                                owed_id, owed_created = self._dm.owed_stop_request()
                            outcome, written, detail = (stop_run.outcome, stop_run.written,
                                                        stop_run.detail)
                            if outcome != "busy":
                                selected_lines = stop_run.lines
                            if stop_run.selection is not None:
                                fw = stop_run.selection.firmware
                                forced = stop_run.selection.forced
                                identified = stop_run.selection.identified
                                picked = bool(stop_run.lines)
                                actual = replace(cc, firmware=fw,
                                                 pre_commands=selected_lines[:-1],
                                                 command=(selected_lines[-1]
                                                          if selected_lines else ""))
                        else:
                            outcome, written, detail = send_held(
                                self._dm, cc.port, cc.binding, cc.lines, origin, wait=wait,
                                before_write=plan.before_write if plan.admission is None
                                else plan.admission.before_write(cc.port, plan.before_write))
                        if listen and outcome == "sent" and not detail:
                            listener.heard.wait(self._answer_seconds)
                    finally:
                        if listen:
                            listener.close()
                            conn.remove_line_callback(on_line)
                    status = _STATUS[outcome]
                    if stop and not selected_lines:
                        status = BroadcastStatus.SKIPPED
                        kind = kind or KIND_NOT_CONNECTED
                    if stopping.covered:
                        status, detail = (BroadcastStatus.ALREADY_STOPPING,
                                          ALREADY_STOPPING.format(port=cc.port))
                        forced = picked = False
                    elif stopping.held and not written:
                        status, detail = BroadcastStatus.HELD, stop_held(cc.port, stopping.held)
                    elif outcome == "sent" and stop:
                        if listen and not detail and listener.answer:
                            said = listener.answer[0][0]
                        detail = self._stop_sent_words(module, cc.port, cc.binding, detail,
                                                       listen, listener.answer)
                    elif outcome == "busy" and stop:
                        if owed_id is not None:
                            kind = KIND_OWED
                            status = BroadcastStatus.OWED
                            detail = (OWED_STOP if owed_created else ALREADY_OWED).format(
                                port=cc.port)
                        elif self._dm.bind(cc.port) != cc.binding:
                            kind = KIND_NOT_CONNECTED
                            status, detail = (BroadcastStatus.FAILED,
                                              "The connection changed. Nothing was sent.")
                        elif (gate := self._dm.gate(cc.port)) is not None:
                            kind = KIND_AT_GATE
                            status, detail = BroadcastStatus.HELD, stop_held(cc.port, gate.doubt)
                        else:
                            kind = KIND_BUSY
                            status, detail = BroadcastStatus.FAILED, (
                                f"STOP ALL did not go to {cc.port}: another action held it for the "
                                f"whole {wait:g} seconds. Send it again.")
                    elif outcome == "busy":
                        kind = KIND_BUSY
                        detail = "running another action"
                    if stop and forced:
                        detail += " " + (CHOSEN_STOP_IDENTIFIED if identified else CHOSEN_STOP)
                    unproven = (stop and status is BroadcastStatus.SENT and not forced
                                and not identified)
                    if unproven:
                        from src.protocols import PROTOCOL_DISPLAY_NAMES
                        shown = PROTOCOL_DISPLAY_NAMES.get(actual.firmware, actual.firmware)
                        detail = (detail + " " if detail else "") + UNPROVEN_STOP.format(
                            port=cc.port, firmware=shown)
                    if stop and status is BroadcastStatus.SKIPPED:
                        detail = (detail.rstrip() + " " if detail else "") + STOP_ALL_NOT_SENT
            except Exception as failure:  # noqa: BLE001 - every board gives its own account
                reason = str(failure).rstrip(".")
                kind = ""
                if sending:
                    status, written, detail = BroadcastStatus.UNKNOWN, 0, (
                        f"The app failed while sending to {cc.port}: {reason}. It cannot tell "
                        "which commands reached the board.")
                else:
                    status, written, detail = BroadcastStatus.FAILED, 0, (
                        f"The app failed before sending to {cc.port}: {reason}. Nothing was sent.")
            res = BroadcastResult(cc.port, actual.firmware, actual.command, status, detail,
                                  written, len(selected_lines), said, selected_lines, unproven,
                                  kind, forced and picked, picked and not identified,
                                  owed_id=owed_id, picked=picked)
            # Use the summary lock so no event arrives after the summary that counts it.
            with lock:
                if finalized:
                    return  # broadcast already summarized (slow write) -> drop the late result + event
                results[at] = res
                if status is BroadcastStatus.ALREADY_STOPPING:
                    return  # nothing was executed for this press
                event = {
                    "port": cc.port, "firmware": actual.firmware,
                    "command": as_shown(lines_without_secrets(selected_lines or cc.lines)[0][-1]),
                    "status": res.status, "detail": res.detail, "source": "broadcast",
                }
                if res.said is not None:
                    event["said"] = res.said
                self._publish("action.executed", event)

        threads = [threading.Thread(target=_send, args=(at, cc), daemon=True)
                   for at, cc in enumerate(plan.concrete)]
        for t in threads:
            t.start()
        # All threads share one deadline after the port wait. A late write can still reach its
        # board, so its outcome remains unknown.
        limit = wait + WAIT_SECONDS
        deadline = time.monotonic() + limit
        for t in threads:
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        with lock:
            finalized = True
            done = [res or BroadcastResult(
                        cc.port, cc.firmware, cc.command, BroadcastStatus.UNKNOWN,
                        f"the write had not finished after {limit:g} s and may still "
                        "reach the board", 0, len(cc.lines))
                    for res, cc in zip(results, plan.concrete)]
        counts = Counter(r.status for r in done)
        self._publish("broadcast.completed", {
            "verb": plan.action.verb.value, "label": plan.action.label,
            "sent": counts["sent"], "held": counts["held"], "failed": counts["failed"],
            **({"owed": counts["owed"]} if counts["owed"] else {}),
            **({"already_stopping": counts["already_stopping"]}
               if counts["already_stopping"] else {}),
            "unknown": counts["unknown"],
            "skipped": len(plan.skipped) + counts["skipped"],
        })
        return done

    def _publish(self, topic: str, payload: dict) -> None:
        pub = getattr(self._bus, "publish", None)
        if callable(pub):
            try:
                pub(topic, payload)
            except Exception:
                log.debug("broadcast bus publish failed", exc_info=True)


def _unsupported(device: Any, verb: BroadcastVerb) -> tuple[str, str, str]:
    """The receipt, kind and preview for a board with no line for this intent."""
    from src.protocols import PROTOCOL_DISPLAY_NAMES, get_protocol_module, resolve_protocol_name
    if verb is not BroadcastVerb.STOP_ALL:
        return UNSUPPORTED, KIND_UNSUPPORTED, ""
    fw = device.firmware.strip()
    if resolve_protocol_name(fw) != "lxvenode" or device.firmware_forced:
        name = PROTOCOL_DISPLAY_NAMES.get(fw, fw)
        return (UNSUPPORTED, KIND_UNSUPPORTED, f"{device.port}: the app has no STOP ALL line "
                f"for {name}. STOP ALL would send it nothing.")
    words = NODE_NOT_STOPPED.format(port=device.port)
    would = (f"{device.port} is an LxveNode, which has nothing of its own to stop. "
             "STOP ALL would type nothing into it for a board behind it.")
    row = getattr(get_protocol_module(device.relays), "BROADCAST_CAPABILITIES", {}).get(verb)
    if row is not None:
        pre, command = row
        lines = ", then ".join(map(as_shown, (*pre, command)))
        words += TYPE_THE_STOP.format(lines=lines, port=device.port)
        would += f" To stop that board, type {lines} in {device.port}'s terminal."
    return words, KIND_BEHIND_NODE, would


def _concrete(action: BroadcastAction, port: str, firmware: str, pre: tuple[str, ...],
              command: str, binding: ConnectionBinding | None,
              connection: int, doubt: tuple[str, ...] = ()) -> ConcreteCommand:
    """*action* on the board on *port*, as *pre* then *command* on the connection *binding*
    numbered *connection*, with one danger for all of its lines: the worst that *firmware*'s
    reading gives any one of them, and at least the action's ``base_danger``. STOP ALL has
    none, whatever its lines read: a stop is never put behind a question. It keeps *doubt*, the
    doubt of the board's gate."""
    from src.core import safety
    if action.verb is BroadcastVerb.STOP_ALL:
        return ConcreteCommand(port, firmware, pre, command, safety.SAFE, binding, connection,
                               doubt)
    lines = (*pre, command)
    danger = safety.worst_of(action.base_danger,
                             *(safety.command_danger(line, firmware) for line in lines))
    return ConcreteCommand(port, firmware, pre, command, danger, binding, connection)


def command_info_for(firmware: str, cmd: str):
    """Return the firmware's ``CommandInfo`` or None. Broadcast, rule and macro consent
    checks need the same danger metadata because text classification alone can miss it.
    Unknown or blank firmware falls back to Generic with no commands, so the caller's
    minimum danger still applies.
    """
    from src.protocols import get_protocol
    return get_protocol(firmware).command_info(cmd)
