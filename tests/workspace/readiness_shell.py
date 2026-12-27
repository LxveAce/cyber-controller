"""Signed-in Inventory with a controllable cache and no device discovery."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

from src.ui.web.workspace.handlers import readiness
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.panel_shell import respond
from tests.workspace.test_readiness import HATS, NOON, REPORT, passive, populate


def tell(desk, value):
    if "elapsed" in value:
        desk.now = NOON + value["elapsed"]
    if value.get("empty"):
        desk.manager._devices.clear()
        desk.field._services.clear()
        desk.ops.receivers = desk.ops._has_serial = ()
    if "viewer" in value:
        desk.field.local_only = not value["viewer"]
    if "port" in value:
        port = value["port"]
        desk.manager.get_device(port).connected = value.get("connected", True)
        desk.monitor.observe(SimpleNamespace(event_type="link_state", data=value["data"]), port)
    if "available" in value:
        desk.client.application.extensions["cc_accessory_health"] = desk.monitor if value["available"] else None
    return sum(guard.call_count for guard in desk.guards)


def answer(desk, request):
    if "tell" in request:
        return tell(desk, request["tell"])
    if request["path"] == "/api/work/invoke":
        event = json.loads(request["body"])
        if event["id"] not in (REPORT, HATS):
            return dict(status=409, contentType="application/json",
                        body=json.dumps(dict(refused=True, code="unavailable", error="No live data.")))
    return respond(desk.client, request)


if __name__ == "__main__":
    with workspace_app() as app, passive() as guards:
        desk = signed_in(app, "inventory")
        desk.guards = guards
        desk.field = app.extensions["cc_field"]
        desk.manager = desk.field.device_manager
        desk.ops = app.extensions["cc_receiver_checks"].__self__
        desk.monitor = app.extensions["cc_accessory_health"]
        desk.monitor._wall = desk.monitor._now = lambda: desk.now
        desk.now = NOON + 300
        populate(desk)
        with patch.object(readiness, "time", lambda: desk.now):
            for line in sys.stdin:
                print(json.dumps(answer(desk, json.loads(line))), flush=True)
