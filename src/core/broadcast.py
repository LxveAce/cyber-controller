"""Dispatch a broadcast verb to connected boards. Each protocol's BROADCAST_CAPABILITIES
maps verbs to pre-commands and a command. Report every skipped board. The protocol
parser and TargetIngestor handle replies through the shared TargetPool.

- Safety is per the project guardrails: every concrete command is classified via
  ``safety.classify``; the whole fan-out is gated ONCE via ``safety.worst_of`` + ``should_confirm``
  (label/warn, never block). ``STOP_ALL`` is always safe and never gated.

Keep dispatch independent of Qt. Load protocols lazily because they import
BroadcastVerb from this module.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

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


@dataclass(frozen=True)
class BroadcastAction:
    """A high-level verb shown as one button; firmware-agnostic."""
    verb: BroadcastVerb
    label: str
    icon: str
    category: ActionCategory
    produces: TargetType | None = None
    base_danger: str = ""  # baseline if a firmware doesn't annotate; real call still classifies
    description: str = ""


@dataclass(frozen=True)
class ConcreteCommand:
    """One firmware's native realization of a BroadcastAction on one device."""
    port: str
    firmware: str
    pre_commands: tuple[str, ...]
    command: str
    danger: str


@dataclass
class BroadcastPlan:
    """The full per-device plan for one broadcast, BEFORE anything is sent."""
    action: BroadcastAction
    concrete: list[ConcreteCommand] = field(default_factory=list)
    skipped: list[tuple[str, str, str]] = field(default_factory=list)  # (port, firmware, reason)

    @property
    def worst_danger(self) -> str:
        from src.core import safety
        return safety.worst_of(*(c.danger for c in self.concrete))


@dataclass
class BroadcastResult:
    """Outcome of dispatching one device's concrete command."""
    port: str
    firmware: str
    command: str
    status: str  # "sent" | "failed" | "skipped"
    detail: str = ""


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


class BroadcastEngine:
    """Resolves a verb to per-device native commands and fans them out simultaneously."""

    def __init__(self, device_manager: Any, event_bus: Any,
                 action_registry: dict[BroadcastVerb, BroadcastAction] | None = None) -> None:
        self._dm = device_manager
        self._bus = event_bus
        self._actions = action_registry or BROADCAST_ACTIONS

    def plan(self, verb: BroadcastVerb) -> BroadcastPlan:
        """Fan-out plan: every connected device's native realization of *verb* (or skipped)."""
        action = self._actions[verb]
        plan = BroadcastPlan(action=action)
        for device in self._dm.list_connected():
            self._plan_device(device, verb, plan)
        return plan

    def plan_for_port(self, port: str, verb: BroadcastVerb) -> BroadcastPlan:
        """Plan *verb* for a SINGLE device (the per-device Broadcast sections) — same rules as
        :meth:`plan`. A firmware that lacks the verb is reported in ``plan.skipped``, never silently."""
        plan = BroadcastPlan(action=self._actions[verb])
        dev = self._dm.get_device(port)
        if dev is not None:
            self._plan_device(dev, verb, plan)
        return plan

    def plan_raw(
        self, port: str, command: str, *, pre_commands: tuple[str, ...] = (),
        label: str = "", category: ActionCategory = ActionCategory.UTILITY,
    ) -> BroadcastPlan:
        """Plan a single RAW command on ONE device — the per-firmware Operate buttons (§OP). Goes
        through the SAME path as a verb (danger classified via ``safety.classify`` -> the confirm
        gate in ``_launch``; then activity log / per-firmware line-ending / threaded egress in
        :meth:`dispatch`), with a synthetic CUSTOM action instead of a registry verb. Skips (not
        silently) when the port has no device/firmware. Adds NO capability — the command is one
        the firmware already exposes (the caller sources them from ``grouped_quick_commands``)."""
        from src.core import safety
        from src.protocols import get_protocol
        action = BroadcastAction(
            verb=BroadcastVerb.CUSTOM, label=(label or command), icon="",
            category=category, description=f"Custom command: {command}")
        plan = BroadcastPlan(action=action)
        dev = self._dm.get_device(port)
        fw = ((getattr(dev, "firmware", "") or "").strip()) if dev is not None else ""
        if not fw:
            plan.skipped.append((port, "(unknown)", "firmware unknown"))
            return plan
        try:
            info = self._command_info_for(get_protocol(fw), command)
        except Exception:  # noqa: BLE001 — unknown firmware/registry: classify the bare string
            info = None
        danger = safety.classify(command, info)
        plan.concrete.append(ConcreteCommand(port, fw, tuple(pre_commands), command, danger))
        return plan

    def _plan_device(self, device: Any, verb: BroadcastVerb, plan: BroadcastPlan) -> None:
        """Append *device*'s concrete command for *verb* to *plan* (or record why it's skipped)."""
        from src.core import safety
        from src.protocols import get_protocol, get_protocol_module
        fw = (getattr(device, "firmware", "") or "").strip()
        port = getattr(device, "port", "?")
        if not fw:
            plan.skipped.append((port, "(unknown)", "firmware unknown"))
            return
        mod = get_protocol_module(fw)
        caps = getattr(mod, "BROADCAST_CAPABILITIES", {}) if mod else {}
        if not mod:
            plan.skipped.append((port, fw, "firmware unknown"))
            return
        if verb not in caps:
            plan.skipped.append((port, fw, "unsupported by this firmware"))
            return
        pre, cmd = caps[verb]
        info = self._command_info_for(get_protocol(fw), cmd)
        danger = safety.classify(cmd, info)
        plan.concrete.append(ConcreteCommand(port, fw, tuple(pre), cmd, danger))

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

    def dispatch(self, plan: BroadcastPlan, confirmed: bool = False) -> list[BroadcastResult]:
        """Send a pre-approved plan. If the plan is dangerous and not confirmed, sends nothing
        and returns a single needs-confirmation sentinel (the UI owns the dialog)."""
        if plan.worst_danger and not confirmed:
            return [BroadcastResult("", "", plan.action.label, "needs-confirm", plan.worst_danger)]

        self._publish("broadcast.started", {
            "verb": plan.action.verb.value, "label": plan.action.label,
            "count": len(plan.concrete),
            "skipped": [{"port": p, "firmware": f, "reason": r} for p, f, r in plan.skipped],
        })

        results: list[BroadcastResult] = []
        lock = threading.Lock()
        finalized = False  # set once we summarize; a slow worker must not append/publish after that

        def _send(cc: ConcreteCommand) -> None:
            nonlocal finalized
            conn = self._dm.get_connection(cc.port)
            if conn is None:
                res = BroadcastResult(cc.port, cc.firmware, cc.command, "failed", "no active connection")
            else:
                try:
                    # Stamp the firmware's terminator before writing: a CR-only firmware (Flipper) would
                    # otherwise get an LF-terminated command its shell ignores, so results never converge.
                    try:
                        from src.protocols import line_ending_for
                        conn.line_ending = line_ending_for(cc.firmware)
                    except Exception:
                        pass
                    for pre in cc.pre_commands:
                        conn.write(pre)
                    conn.write(cc.command)
                    res = BroadcastResult(cc.port, cc.firmware, cc.command, "sent")
                except Exception as exc:  # isolate one device's failure from the rest
                    res = BroadcastResult(cc.port, cc.firmware, cc.command, "failed", str(exc))
            with lock:
                if finalized:
                    return  # broadcast already summarized (slow write) -> drop the late result + event
                results.append(res)
                payload = {
                    "port": cc.port, "firmware": cc.firmware, "command": cc.command,
                    "status": res.status, "detail": res.detail, "source": "broadcast",
                }
            self._publish("action.executed", payload)

        threads = [threading.Thread(target=_send, args=(cc,), daemon=True) for cc in plan.concrete]
        for t in threads:
            t.start()
        # ONE total deadline (not 10s per thread); whatever hasn't finished by then counts as a timeout
        # rather than vanishing from the summary.
        deadline = time.monotonic() + 10.0
        for t in threads:
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        with lock:
            finalized = True
            done = list(results)  # snapshot — the caller's len() can't be mutated by a late worker
        sent = sum(1 for r in done if r.status == "sent")
        timed_out = len(plan.concrete) - len(done)
        self._publish("broadcast.completed", {
            "verb": plan.action.verb.value, "label": plan.action.label,
            "sent": sent, "failed": (len(done) - sent) + timed_out, "skipped": len(plan.skipped),
        })
        return done

    @staticmethod
    def _command_info_for(proto: Any, cmd: str):
        """Match *cmd* to one of the protocol's CommandInfo entries (exact, then prefix) so the
        authoritative ``CommandInfo.danger`` is used. Mirrors device_tab._command_info."""
        try:
            cmds = proto.get_commands()
        except Exception:
            return None
        for ci in cmds:
            if ci.name == cmd:
                return ci
        for ci in cmds:
            if cmd.startswith(ci.name):
                return ci
        return None

    def _publish(self, topic: str, payload: dict) -> None:
        pub = getattr(self._bus, "publish", None)
        if callable(pub):
            try:
                pub(topic, payload)
            except Exception:
                log.debug("broadcast bus publish failed", exc_info=True)


def command_info_for(firmware: str, cmd: str):
    """Return the firmware's ``CommandInfo`` or None. Broadcast, rule and macro consent
    checks need the same danger metadata because text classification alone can miss it.
    Unknown or blank firmware falls back to Generic with no commands, so the caller's
    minimum danger still applies.
    """
    from src.protocols import get_protocol
    try:
        proto = get_protocol(firmware or "")
    except Exception:  # noqa: BLE001 — resolution is best-effort; the string floor still gates
        return None
    return BroadcastEngine._command_info_for(proto, cmd)
