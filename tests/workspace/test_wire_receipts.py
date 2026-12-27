"""Broadcast through the signed-in workspace, with in-memory boards only."""

import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import ANY, patch

from src.core.broadcast import BROADCAST_ACTIONS, BroadcastEngine
from src.core.cross_comm import EventBus
from src.ui.web.broadcast_api import NO_HUB
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/operate/broadcast"
LOOK = "broadcast.look"


@contextmanager
def workspace():
    with (
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("serial.Serial.open", side_effect=AssertionError) as serial,
        patch("serial.tools.list_ports.comports", side_effect=AssertionError) as scan,
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        dm = app.extensions["cc_field"].device_manager
        dm.get_device("USB-A").firmware = "marauder"
        dm._connections["USB-A"] = SimpleNamespace(is_connected=True)
        dm.get_device("USB-B").connected = True
        bus = EventBus()
        engine = BroadcastEngine(dm, bus)
        app.config["cc_hub"] = SimpleNamespace(dm=dm, bus=bus, broadcast=engine)
        with (
            patch.object(engine, "plan", wraps=engine.plan) as plans,
            patch.object(engine, "dispatch", side_effect=AssertionError) as dispatch,
            patch.object(dm, "send_text", side_effect=AssertionError) as send,
            patch.object(dm, "send_bytes", side_effect=AssertionError) as send_bytes,
        ):
            client, headers = sign_in(app)
            yield client, headers, dm, plans
            for boundary in (network, serial, scan, dispatch, send, send_bytes):
                boundary.assert_not_called()


def drop_link(dm):
    dm._connections["USB-A"].is_connected = False
    dm._firmware_generation["USB-A"] = 1


class DriveSession:
    """A Drive session with work running until it is told to stop. It reaches no radio."""

    def __init__(self):
        self.on = True

    def running(self):
        return self.on

    def cancel_all(self):
        self.on = False

    close = cancel_all


def start_drive(app):
    ctx = app.extensions["cc_field"]
    assert "drive" not in ctx._services
    ctx._attempted.add("drive")
    ctx._services["drive"] = DriveSession()


def test_look_uses_current_boards_and_withholds_send_material():
    with workspace() as (client, headers, dm, plans):
        _, boot, _ = bootstrap(client, PAGE)
        snapshot = client.get(COMMANDS).json
        assert LOOK not in snapshot["disabled"]
        command = next(item for item in snapshot["commands"] if item["id"] == LOOK)
        assert command["requestSchema"] == {}
        assert command["dangerClass"] == ["READ"]
        assert "fixture" not in boot["capabilities"]
        event = dict(id=LOOK, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request={})
        for linked in (True, False):
            if not linked:
                drop_link(dm)
                assert client.get(COMMANDS).json["revision"] != snapshot["revision"]
            expected = client.get("/api/broadcast/intents").json
            plans.reset_mock()
            reply = client.post(INVOKE, headers=headers, json=event)
            assert reply.status_code == 200
            assert (reply.json["revision"] == event["revision"]) == linked
            assert [call.args[0] for call in plans.call_args_list] == list(BROADCAST_ACTIONS)
            for intent in expected:
                intent["signature"] = "[withheld]"
                plan = intent["plan"]
                if plan["words"]:
                    plan["words"] = "[withheld]"
                for board in plan["boards"]:
                    board["lines"] = ["[withheld]"] * len(board["lines"])
            assert reply.json["result"] == expected
            stop = next(item for item in expected if item["verb"] == "stop_all")
            assert stop["ready"] == int(linked)
            assert len(stop["skipped_boards"]) == 2 - int(linked)

        plans.reset_mock()
        stop = client.post(INVOKE, headers=headers, json=event | {"id": "stop-all"})
        assert stop.status_code == 409
        assert [row["port"] for row in stop.json["skipped"]] == ["USB-A", "USB-B"]
        plans.assert_called_once()


def test_denied_stale_and_unbound_requests_never_plan():
    with workspace() as (client, headers, _, plans):
        _, boot, _ = bootstrap(client, PAGE)
        snapshot = client.get(COMMANDS).json
        event = dict(id=LOOK, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request={})
        assert client.post(INVOKE, json=event).status_code == 403
        for change in (dict(revision=True), dict(registryRevision=None),
                       dict(request={"ports": "USB-A"})):
            assert client.post(INVOKE, headers=headers, json=event | change).status_code == 409
        assert client.post(INVOKE + "?ports=USB-A", headers=headers, json=event).status_code == 400
        commands = {item["id"] for item in snapshot["commands"]}
        assert "broadcast.intent" not in commands
        assert "broadcast.intent" not in snapshot["disabled"]
        response = client.post(INVOKE, headers=headers, json=event | {"id": "broadcast.intent"})
        assert response.status_code == 403
        for name in ("broadcast.line", "broadcast.transmit", "broadcast.stop"):
            assert name in commands
            assert name not in snapshot["disabled"]
            response = client.post(INVOKE, headers=headers, json=event | {"id": name})
            assert (response.status_code, response.json["refused"]) == (409, True)
        for _ in range(4):
            _, current, _ = bootstrap(client, PAGE)
        assert client.post(INVOKE, headers=headers, json=event).status_code == 409
        with client.session_transaction() as session:
            session["user"] = "different"
        assert client.post(INVOKE, headers=headers,
                           json=event | {"documentId": current["documentId"]}).status_code == 403
        plans.assert_not_called()


def test_missing_device_layer_preserves_service_refusal():
    with workspace() as (client, headers, _, plans):
        client.application.config["cc_hub"] = None
        _, boot, _ = bootstrap(client, PAGE)
        event = dict(id=LOOK, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=client.get(COMMANDS).json["revision"], request={})
        reply = client.post(INVOKE, headers=headers, json=event)
        assert reply.status_code == 503
        assert reply.json == {"error": NO_HUB, "requestId": ANY}
        plans.assert_not_called()


if __name__ == "__main__":
    # Browser requests travel over the test's pipes. No listening socket.
    with workspace() as (client, _, dm, plans):
        for line in sys.stdin:
            data = json.loads(line)
            if data.get("drop"):
                drop_link(dm)
                print("null", flush=True)
                continue
            if data.get("drive"):
                start_drive(client.application)
                print("null", flush=True)
                continue
            plans.reset_mock()
            response = client.open(**data)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True), plans=plans.call_count)),
                  flush=True)
            response.close()
