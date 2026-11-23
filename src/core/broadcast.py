"""Unified Action Broadcast — one intent, every connected radio, each in its own native command.

This is the "conductor" layer above the per-device protocol parsers. The user picks one verb
("Find APs", "Deauth All", "BLE Scan", ...) and the engine translates it into each connected
firmware's *native* command and fires them all at once. Results converge for FREE: each device's
serial replies are parsed by its own ``BaseProtocol.parse_line()`` and pushed into the shared
``TargetPool`` by the already-wired ``TargetIngestor`` — so this engine only handles DISPATCH.

Design notes:
- A :class:`BroadcastVerb` is firmware-agnostic. The translation lives in a per-protocol module
  dict ``BROADCAST_CAPABILITIES`` (``verb -> (pre_commands, command)``), resolved by name via the
  existing ``get_protocol_module()`` — the same idiom ``ActionResolver`` uses for ``TARGET_ACTIONS``.
  A firmware that omits a verb is SKIPPED + reported (never a silent drop).
- Safety is per the project guardrails: every line a board would be sent, pre-commands
  included, is judged by its firmware with ``safety.command_danger``, as every send of the web
  is; the whole fan-out is gated ONCE via ``safety.worst_of`` + ``should_confirm``
  (label/warn, never block). ``STOP_ALL`` is always safe and never gated.
- No Qt here — pure logic + thin serial egress, unit-testable like ``safety``/``cross_comm``.
- Import hygiene: this module imports only ``src.models.*`` at top; protocol modules import
  ``BroadcastVerb`` from here; the engine imports ``src.protocols`` LAZILY inside its methods
  (exactly how ``action_resolver`` avoids a cycle).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from src.core.device_manager import Origin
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
    CUSTOM = "custom"  # a raw per-firmware command (§OP); not in BROADCAST_ACTIONS -> no verb btn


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

    @property
    def lines(self) -> tuple[str, ...]:
        """What the board is sent, in order: the pre-commands, then the command."""
        return (*self.pre_commands, self.command)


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


# --- The frozen registry: the single source for the UI button row ---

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
    # (MESH_RELAY intentionally NOT registered: Meshtastic is a stream/protobuf firmware with no text
    # command channel, so no protocol can implement it — it was a permanently-disabled phantom button.)
    BroadcastVerb.STOP_ALL: BroadcastAction(
        BroadcastVerb.STOP_ALL, "STOP ALL", _I_STOP, ActionCategory.UTILITY,
        description="Stop the current operation on every device. Always safe."),
}


class BroadcastEngine:
    """Resolves a verb to per-device native commands and fans them out simultaneously."""

    def __init__(self, device_manager: Any, event_bus: Any,
                 action_registry: dict[BroadcastVerb, BroadcastAction] | None = None, *,
                 busy: Callable[[str], bool] | None = None) -> None:
        self._dm = device_manager
        self._bus = event_bus
        self._actions = action_registry or BROADCAST_ACTIONS
        #: Whether a flash holds a port.
        self._busy = busy

    # ── plan (no side effects) ───────────────────────────────────────
    def plan(self, verb: BroadcastVerb, ports: Collection[str] | None = None) -> BroadcastPlan:
        """Fan-out plan: the native realization of *verb* on each board on *ports*, or on every
        connected board when *ports* is ``None`` (or why a board is skipped). A port named that
        is not connected is skipped, "not connected"."""
        plan = BroadcastPlan(action=self._actions[verb])
        connected = self._dm.list_connected()
        for device in connected:
            if ports is None or device.port in ports:
                self._plan_device(device, verb, plan)
        here = {device.port for device in connected}
        for port in () if ports is None else ports:
            if port not in here:
                dev = self._dm.get_device(port)
                fw = (getattr(dev, "firmware", "") or "").strip() or "(unknown)"
                plan.skipped.append((port, fw, "not connected"))
        return plan

    def plan_for_port(self, port: str, verb: BroadcastVerb) -> BroadcastPlan:
        """Plan *verb* for a SINGLE device (the per-device Broadcast sections): :meth:`plan` for
        that one port."""
        return self.plan(verb, ports=[port])

    def plan_raw(
        self, port: str, command: str, *, pre_commands: tuple[str, ...] = (),
        label: str = "", category: ActionCategory = ActionCategory.UTILITY,
    ) -> BroadcastPlan:
        """Plan a single RAW command on ONE device — the per-firmware Operate buttons (§OP). Goes
        through the SAME path as a verb (each line judged as :meth:`_plan_device` judges it -> the
        confirm gate in ``_launch``; then activity log / per-firmware line-ending / threaded
        egress in :meth:`dispatch`), with a synthetic CUSTOM action instead of a registry verb.
        Skips (not silently) when the port has no device/firmware. Adds NO capability — the
        command is one the firmware already exposes (the caller sources them from
        ``grouped_quick_commands``)."""
        action = BroadcastAction(
            verb=BroadcastVerb.CUSTOM, label=(label or command), icon="",
            category=category, description=f"Custom command: {command}")
        plan = BroadcastPlan(action=action)
        dev = self._dm.get_device(port)
        fw = ((getattr(dev, "firmware", "") or "").strip()) if dev is not None else ""
        if not fw:
            plan.skipped.append((port, "(unknown)", "firmware unknown"))
            return plan
        plan.concrete.append(_concrete(action, port, fw, tuple(pre_commands), command))
        return plan

    def _plan_device(self, device: Any, verb: BroadcastVerb, plan: BroadcastPlan) -> None:
        """Append *device*'s concrete command for *verb* to *plan* (or record why it's skipped).
        A board that must not be written to now is skipped before its firmware is looked at."""
        from src.protocols import get_protocol_module
        fw = (getattr(device, "firmware", "") or "").strip()
        port = getattr(device, "port", "?")
        why = self._untouchable(port)
        if why:
            plan.skipped.append((port, fw or "(unknown)", why))
            return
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
        plan.concrete.append(_concrete(plan.action, port, fw, tuple(pre), cmd))

    def _untouchable(self, port: str) -> str:
        """Why the board on *port* must not be written to now, or ``""``."""
        if self._busy is not None and self._busy(port):
            return "busy with a flash"
        if self._dm.gate(port) is not None:
            return "waiting at its Dead Man's Switch prompt"
        if self._dm.port_state(port) is None:
            return "no live connection"
        return ""

    def available_verbs(self) -> dict[BroadcastVerb, int]:
        """verb -> count of connected devices that support it (for live button enable)."""
        return {v: len(self.plan(v).concrete) for v in self._actions}

    def supported_verbs(self, firmware: str) -> list[BroadcastVerb]:
        """The verbs a given *firmware* supports (its ``BROADCAST_CAPABILITIES`` keys), in registry order
        — for lighting a per-device section's buttons. Empty for unknown / no-capability firmware."""
        from src.protocols import get_protocol_module
        mod = get_protocol_module((firmware or "").strip()) if firmware else None
        caps = getattr(mod, "BROADCAST_CAPABILITIES", {}) if mod else {}
        return [v for v in self._actions if v in caps]

    def available_verbs_for(self, port: str) -> dict[BroadcastVerb, int]:
        """``{verb: 1|0}`` for ONE device — which verbs its firmware can do (per-device button enable)."""
        dev = self._dm.get_device(port)
        supported = set(self.supported_verbs(getattr(dev, "firmware", "") if dev else ""))
        return {v: (1 if v in supported else 0) for v in self._actions}

    # ── dispatch (true simultaneous fan-out) ─────────────────────────
    def dispatch(self, plan: BroadcastPlan, confirmed: bool = False, *,
                 origin: Origin) -> list[BroadcastResult]:
        """Send a pre-approved plan. If the plan is dangerous and not confirmed, sends nothing
        and returns a single needs-confirmation sentinel (the UI owns the dialog).

        *origin* says who decided to broadcast. Each line goes through
        :meth:`DeviceManager.send_text`, so a board at its Dead Man's Switch prompt, or one the
        app would write to on its own before identifying it, fails on its own and is reported."""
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
            if self._dm.get_connection(cc.port) is None:
                res = BroadcastResult(cc.port, cc.firmware, cc.command, "failed", "no active connection")
            else:
                try:
                    # send_text stamps the firmware's terminator: a CR-only firmware (Flipper)
                    # ignores an LF-terminated command, so results would never converge.
                    for pre in cc.pre_commands:
                        self._dm.send_text(cc.port, pre, origin=origin)
                    self._dm.send_text(cc.port, cc.command, origin=origin)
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

    # ── helpers ──────────────────────────────────────────────────────
    def _publish(self, topic: str, payload: dict) -> None:
        pub = getattr(self._bus, "publish", None)
        if callable(pub):
            try:
                pub(topic, payload)
            except Exception:
                log.debug("broadcast bus publish failed", exc_info=True)


def _concrete(action: BroadcastAction, port: str, firmware: str, pre: tuple[str, ...],
              command: str) -> ConcreteCommand:
    """*action* on the board on *port*, as *pre* then *command*, with one danger for all of its
    lines: the worst that *firmware*'s reading gives any one of them, and at least the
    action's ``base_danger``. STOP ALL has none, whatever its lines read: a stop is never put
    behind a question."""
    from src.core import safety
    if action.verb is BroadcastVerb.STOP_ALL:
        return ConcreteCommand(port, firmware, pre, command, safety.SAFE)
    lines = (*pre, command)
    danger = safety.worst_of(action.base_danger,
                             *(safety.command_danger(line, firmware) for line in lines))
    return ConcreteCommand(port, firmware, pre, command, danger)


def command_info_for(firmware: str, cmd: str):
    """Resolve the authoritative ``CommandInfo`` for *cmd* under *firmware*'s protocol, or ``None``.

    Module-level so the web consent gates (broadcast / rules / macros) can classify a command with the
    SAME ``CommandInfo.danger`` metadata the fan-out uses — closing the gap where a string-only
    ``safety.classify(cmd)`` missed verbs whose danger lives only in metadata (e.g. bluestress ``START``,
    ghost_esp ``dhcpstarve start``). ``get_protocol`` falls back to Generic (empty commands → ``None``)
    for an unknown/blank firmware, so the caller's firmware-agnostic floor still applies."""
    from src.protocols import get_protocol
    return get_protocol(firmware).command_info(cmd)
