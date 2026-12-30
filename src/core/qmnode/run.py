"""Plan and run scanner nodes through their acknowledged links."""

from __future__ import annotations

import re
import threading
import time

from src.core import safety, stop_gate
from src.core.device_manager import Origin, SendRefused
from src.core.field.node import NodePlan
from src.core.qmnode import planner, wire

STOPPED_STARTING = "Stopped while the boards were being started."
OWNED_ELSEWHERE = "A Drive recording or an Evidence survey runs these boards. Stop it there."


def _scans(plan):
    return bool(plan.channels or plan.ble)


class ScannerRun:
    def __init__(self, links, registry, ctx):
        self._links = links
        self._registry = registry
        self._ctx = ctx
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._halt = threading.Event()
        self._worker = None
        self._unsubscribe = None
        self._session_id = None
        self._request = {}
        self._plans = {}
        # The registry keeps the version a board accepted in an earlier run. A new run that used
        # it again would take that board for planned, and send it nothing.
        self._spent = 0
        self._states = {}
        self._unstarted = set()
        # Boards that may be scanning on a plan of this object. Only a board's own answer to STOP
        # takes it out, so the next stop reaches one that stayed silent, in a later run too. Each
        # keeps the STOPs it has yet to answer since its last start: a link gives an answer to the
        # oldest command waiting for one.
        self._unstopped = {}
        self._running = False
        self._stopped = None

    def start(self, session_id: str | None, request: dict, *, stopped=None) -> dict:
        if not isinstance(request, dict):
            return {"ok": False, "reason": "Invalid scanner request"}
        with self._lock:
            if self._running:
                return {"ok": self._session_id == session_id,
                        "reason": "Already running" if self._session_id != session_id else "",
                        **self.status()}
            chosen = request.get("nodes")
            if chosen is not None and (not isinstance(chosen, list) or
                                       any(not isinstance(key, str) for key in chosen)):
                return {"ok": False, "reason": "Invalid node selection"}
            bands = request.get("bands")
            if bands is not None and (not isinstance(bands, (list, tuple)) or
                                      any(band not in ("2.4", "5") for band in bands)):
                return {"ok": False, "reason": "Invalid bands"}
            if not isinstance(request.get("country", "US"), str) or type(request.get("ble", False)) is not bool:
                return {"ok": False, "reason": "Invalid scanner options"}
            with stop_gate.beginning(stopped) as late:
                if late:
                    return {"ok": False, "reason": safety.STOPPED_FIRST.format("scanner run")}
                self._stopped = stopped
                mine = self._request = dict(request)
                self._session_id = session_id
                self._plans = {}
                self._states = {}
                self._unstarted = set()
                self._halt.clear()
                self._wake.clear()
                self._running = True
            self._unsubscribe = self._links.on_record(self._on_record)
        self._reconcile()
        with self._lock:
            # A stop can come before there is a worker for it to end.
            if not (self._running and self._request is mine) or self._halt.is_set():
                return {"ok": False, "reason": STOPPED_STARTING, **self.status()}
            self._worker = threading.Thread(target=self._watch, daemon=True)
            self._worker.start()
        return {"ok": True, **self.status()}

    def _on_record(self, port, source, record, received_at):
        if isinstance(record, (wire.Hello, wire.Ack, wire.Status, wire.Member, wire.Relayed)):
            self._wake.set()

    def _watch(self):
        while not self._halt.is_set():
            self._wake.wait(1.0)
            self._wake.clear()
            if not self._halt.is_set():
                self._reconcile()

    def _send(self, node_id, command, *args):
        """Check for STOP ALL once the port is free. The port lock orders the write and STOP."""
        if self._stopped is None:
            return self._links.send(node_id, command, *args, origin=Origin.STEP)

        def ask():
            if self._stopped():
                raise SendRefused(safety.STOPPED_FIRST.format("scanner run"))

        return self._links.send(node_id, command, *args, origin=Origin.STEP, before_write=ask)

    def _ready(self, request):
        nodes = [node.to_json() for node in self._registry.snapshot()]
        chosen = request.get("nodes")
        if chosen is not None:
            nodes = [node for node in nodes if node["id"] in chosen]
        return [node for node in nodes if node["link_state"] == "ready"
                and self._links.reach(node["id"])]

    def preview(self, request: dict) -> dict[str, NodePlan]:
        """The plans a start with *request* would send now. Takes no lock: a round holds it
        while a board is silent."""
        plans = planner.plan(self._ready(request), request.get("country", "US"),
                             request.get("bands"), request.get("ble", False), {},
                             after=self._spent)
        return {key: plan for key, plan in plans.items() if _scans(plan)}

    def _reconcile(self):
        with self._lock:
            if not self._running or self._halt.is_set():
                return
            ready = self._ready(self._request)
            try:
                plans = planner.plan(ready, self._request.get("country", "US"),
                                     self._request.get("bands"),
                                     self._request.get("ble", False), self._plans,
                                     after=self._spent)
                # A board already in this run is still told that nothing is left for it to scan.
                plans = {key: plan for key, plan in plans.items()
                         if _scans(plan) or key in self._plans}
            except (TypeError, ValueError):
                return
            for node_id, plan in plans.items():
                # A stop waits for the lock of this round, and the next port may be a busy one.
                if self._halt.is_set() or self._stopped is not None and self._stopped():
                    return
                health = next(node["health"] for node in ready if node["id"] == node_id)
                if health["plan_version"] == plan.version and health["plan_state"] == "accepted":
                    if node_id in self._unstarted:
                        self._start_node(node_id)
                    continue
                if health["plan_version"] == plan.version and (
                        health["plan_state"] == "sent" or
                        health["plan_state"].startswith("rejected:")):
                    continue
                self._plans[node_id] = plan
                self._spent = max(self._spent, plan.version)
                args = (plan.version, plan.country, f"{plan.mask24:04X}",
                        f"{plan.mask5:X}", plan.active_min_ms, plan.active_max_ms,
                        plan.passive_ms, int(plan.ble))
                ticket = self._send(node_id, "PLAN", *args)
                if ticket.state == "unsent":
                    continue
                self._registry.set_plan_state(node_id, plan.version, "sent")
                self._unstarted.add(node_id)
                # A board goes on with what it did before until this plan is started.
                self._states.setdefault(node_id, {
                    "run_state": "unanswered" if node_id in self._unstopped else "idle"})
                if ticket.wait(3.0) != "ok" and ticket.state == "err":
                    field = ticket.detail if re.fullmatch(r"[a-zA-Z0-9_]{1,55}", ticket.detail) else "unknown"
                    self._registry.set_plan_state(node_id, plan.version, f"rejected:{field}")
                    continue
                if (self._links.reach(node_id) or {}).get("via"):
                    # No hub passes START on, and whether such a board scans on its plan alone is
                    # not known.
                    self._unstopped[node_id] = []
                if ticket.state != "ok":
                    continue
                self._registry.set_plan_state(node_id, plan.version, "accepted")
                self._start_node(node_id)

    def _start_node(self, node_id):
        self._unstarted.discard(node_id)
        started = self._send(node_id, "START")
        outcome = started.wait(3.0)
        if outcome != "unsent":
            self._unstopped[node_id] = []
        self._states.setdefault(node_id, {})["run_state"] = (
            "run" if outcome == "ok" else
            "starting" if outcome in ("waiting", "unanswered") else outcome)

    def stop(self) -> dict:
        # A round holds the lock while its boards are silent. It ends at the next board.
        self._halt.set()
        self._wake.set()
        with self._lock:
            if not self._running and not self._unstopped:
                return {"ok": True, "confirmed": [], **self.status()}
            self._halt.set()
            self._wake.set()
            worker = self._worker
        if worker and worker is not threading.current_thread():
            worker.join(timeout=3.0)
        with self._lock:
            tickets = {key: self._links.send(key, "STOP", origin=Origin.STEP)
                       for key in sorted(self._unstopped)}
            deadline = time.monotonic() + 3.0
            confirmed = []
            for key, ticket in tickets.items():
                asked = [*self._unstopped.pop(key), ticket]
                if any(each.wait(max(0.0, deadline - time.monotonic())) == "ok" for each in asked):
                    confirmed.append(key)
                else:
                    self._unstopped[key] = [each for each in asked if each.state == "waiting"]
                self._states.setdefault(key, {})["run_state"] = ticket.state
            for key in self._states.keys() - self._unstopped.keys():
                self._states[key]["run_state"] = "idle"
            if self._unsubscribe:
                self._unsubscribe()
                self._unsubscribe = None
            self._running = False
            self._worker = None
            self._session_id = None
            return {"ok": True, "confirmed": confirmed, **self.status()}

    def status(self) -> dict:
        """`unstopped` names every board that may be scanning, since an earlier run too, and
        whether or not it is still on the list of boards."""
        with self._lock:
            health = {node.id: node.health for node in self._registry.snapshot()}
            return {"running": self._running, "session_id": self._session_id,
                    "unstopped": sorted(self._unstopped),
                    "nodes": {key: {"version": health[key].plan_version,
                                    "plan_state": health[key].plan_state, **value}
                              for key, value in self._states.items() if key in health}}

    def channels(self, node_id: str) -> tuple[int, ...] | None:
        # Reconciliation holds the lock while it waits for a board to answer.
        plan = self._plans.get(node_id) if self.running() else None
        return tuple(plan.channels) if plan else None

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._running

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()


def build(ctx):
    links = ctx.service("qm_links")
    registry = ctx.service("node_registry")
    if links is None or registry is None:
        return None
    return ScannerRun(links, registry, ctx)
