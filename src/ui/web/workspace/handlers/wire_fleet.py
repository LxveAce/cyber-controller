"""Registered inputs only. A passive observer shares the web connection."""

from flask import abort

from src.core import safety
from src.core.device_manager import PortState
from src.core.port_arbitration import canonical_port

from ..kit.providers import _digest
from .wire_reports import _report


def _connection_reason(field, port):
    manager = field.device_manager
    if manager.port_arbiter.is_reserved(port):
        return "Port reserved by another operation."
    bound = manager.bind(port)
    if bound is None:
        return "Connect this device first."
    if manager.port_state(port) is not PortState.IDENTIFIED:
        return "No identified connection."
    # A parser can outlive the connection that registered it on this port.
    ingestor = field.ingestor
    attachment = ingestor._ble_sessions.get(port)
    current = ingestor._current_checks.get(port)
    if not attachment or attachment[2] is not bound.conn or (current and not current()):
        return "No current parser for this connection."
    with manager._lock:
        if (manager._connections.get(port) is not bound.conn or port in manager._held
                or manager._conn_owners.get(port) != {"web"}):
            return "Port busy. Refresh port owners."
    return None


def _reason(field, row, owners, status, inputs):
    if owners is None:
        return "Port owner unknown."
    if owners and owners != ["Web"]:
        return "Port busy."
    if not row["connected"]:
        return "Connect this device first."
    if not owners:
        return "Port owner unknown."
    if not status or not status["ok"] or row["port"] not in inputs:
        return "No registered passive input."
    if status["running"]:
        return "The board input is already in use."
    return _connection_reason(field, row["port"])


def _start(field, source, port, stopped):
    # BoardSource.start returns the existing run when another caller wins.
    # Keep its observer lock through admission and the final owner check.
    with source._lock:
        if source.status()["running"] or _connection_reason(field, port):
            abort(409)
        if stopped():
            abort(409, description=safety.STOPPED_FIRST.format("board feed"))
        result = source.start(None, {"ports": [port]})
        if result.get("running"):
            if result["session_id"] is not None or tuple(result["ports"] or ()) != (port,):
                abort(409)
            # A start can take longer than STOP ALL waits, so it is not made under the gate, and
            # asks again once it can be found: a press since then ends it. A survey asks for the
            # gate before this lock, so asking for the gate here could hold up both for ever.
            if stopped():
                source.stop()
                abort(409, description=safety.STOPPED_FIRST.format("board feed"))
            if _connection_reason(field, port):
                source.stop()
                abort(409)
        return result


def bind(services):
    health = _report("inventory_health", "/api/health/inventory")

    def rows(call):
        # An inventory pane has object IDs but no table of its own.
        table = call.document.table or services.document(call.user, "inventory", {}).table
        allowed = set(call.document.objects)
        return [row for row in table.rows if row["id"] in allowed]

    def describe(call, devices, source):
        report = health(call)
        owners = {}
        for item in report["ports"]:
            owners.setdefault(canonical_port(item["port"]), []).extend(item["owners"])
        status = source.status() if source else None
        inputs = set(source.connected()) if source and services.field.hub is not None else set()
        result = []
        for row in devices:
            tags = owners.get(canonical_port(row["port"]))
            reason = _reason(services.field, row, tags, status, inputs)
            if not call.access.capabilities.get("local"):
                reason = "Use the local workspace."
            result.append(dict(row, owners=tags, reason=reason))
        dropped = None
        if (status and status["session_id"] is None and status["ports"]
                and set(status["ports"]) <= {d["port"] for d in devices}):
            dropped = status["dropped"]
        return dict(devices=result, observed_at=report["observed_at"],
                    expires_s=report["expires_s"], dropped=dropped)

    def inventory(call):
        local = call.access.capabilities.get("local")
        source = services.field.service("boards") if local else None
        return describe(call, rows(call), source)

    def selection(call):
        if not call.access.capabilities.get("local"):
            abort(403)
        request = call.request
        if "device" in request:
            key, value = "id", request["device"]
        elif request["mode"] == "passive":
            key, value = "port", request["port"]
        else:
            abort(400)
        for row in rows(call):
            if row[key] == value:
                return row
        abort(403, description="Select a board in Inventory before starting passive capture.")

    def classify(call):
        # The only operation on a resolved input is to observe its existing parser.
        selection(call)
        return {"READ"}, set()

    def passive(call):
        field = services.field
        match = selection(call)
        port = match["port"]
        manager = field.device_manager
        with field.starting() as open_for_work:
            if not open_for_work:
                abort(409)
            source = field.service("boards")
            with manager.firmware_choice(port):
                current = manager.stop_selection(port)
                if current is None or _digest([port, current.generation]) != match["id"]:
                    abort(409)
                report = describe(call, [match], source)
                device = report["devices"][0]
                if device["reason"]:
                    owners = ", ".join(device["owners"] or [])
                    why = device["reason"] + (f" In use by {owners}." if owners else "")
                    abort(409, description=why)
                return _start(field, source, port, call.stopped)

    passive.classify = classify
    return {"inventory.owners": inventory, "inventory.passive": passive,
            "inventory.passiveSelection": passive}
