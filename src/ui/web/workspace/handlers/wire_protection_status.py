"""Pair the selected connection with recent activity on its port."""

from datetime import datetime

from flask import abort, request

from src.core.device_manager import _line_driver_result
from src.protocols import PROTOCOLS

from ..kit.providers import _digest
from .wire_reports import _report

_CHANGED = "The device changed. Reopen Inventory and select it again."


def _firmware(name):
    return name if isinstance(name, str) and (not name or name in PROTOCOLS) else None


def _time(value):
    try:
        return datetime.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def _history(records, port):
    for record in records:
        details = record["details"]
        if not isinstance(details, dict) or details.get("port") != port:
            continue
        action = record["action"]
        if action == "device_identify":
            fields = {key: details.get(key) if type(details.get(key)) is bool else None
                      for key in ("identified", "gated")}
        elif action in ("device_firmware_chosen", "device_firmware_cleared"):
            fields = {key: _firmware(details.get(key)) for key in ("from_firmware", "to_firmware")}
        else:
            continue
        # Older records can include free text even after the activity view masks named secrets.
        withheld = bool(details.keys() - fields.keys() - {"port", "user", "ip"}) or any(
            key in details and value is None for key, value in fields.items())
        yield dict(at=_time(record["at"]), action=action, **fields, withheld=withheld)


def _activity(report):
    if not report["kept"]:
        return {"kept": False}
    status = {key: report[key] for key in ("kept", "storage", "shown", "full", "unread")}
    loss = report["not_written"]
    status["not_written"] = None if loss is None else {
        "records": loss["records"], "from": _time(loss["from"]), "to": _time(loss["to"]),
    }
    return status


def _selection(manager, row):
    port = row["port"]
    with manager.firmware_choice(port):
        choice = manager.stop_selection(port)
        state = manager.port_state(port)
        if (choice is None or _digest([port, choice.generation]) != row["id"]
                or (state is not None) != row["connected"]):
            abort(409, description=_CHANGED)
        link = manager.get_connection(port) if state else None
        requested = getattr(link, "dtr", None)
        line = driver = None
        if isinstance(requested, bool):
            line = "high" if requested else "low"
            driver = _line_driver_result(link, requested)
        return dict(device=row["id"], port=port, firmware=_firmware(choice.firmware),
                    forced=choice.forced, state=state.value if state else None,
                    line_request=line, line_driver=driver, line_board="unverified")


def bind(services):
    activity = _report("activity_log", "/api/activity-log")

    def classify(call):
        # READ normally follows the live document. History belongs to the selected revision.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description=_CHANGED)
        if call.request["device"] not in call.document.objects:
            abort(403, description="Select a board in Inventory to read its identification history.")
        return {"READ"}, set()

    def read(call):
        table = call.document.table or services.document(call.user, "inventory", {}).table
        row = next((r for r in table.rows if r["id"] == call.request["device"]), None)
        if row is None:
            abort(409, description=_CHANGED)
        manager = services.field.device_manager
        identity = _selection(manager, row)
        report = activity(call)
        if identity != _selection(manager, row):
            abort(409, description=_CHANGED)
        return dict(identity=identity, activity=_activity(report),
                    history=list(_history(report.get("records", ()), row["port"])))

    read.classify = classify
    return {"inventory.identityHistory": read}
