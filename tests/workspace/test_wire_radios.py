"""A signed-in workspace backed by an in-memory LoRa session and real receiver claims."""

import json
import re
import sys
import time
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.lora import session
from src.core.sdr.owner import Busy, ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/devices/lora"
COMMAND = "lora.peers"
RECEIVER = "lora-usb:2-1"


@contextmanager
def offline():
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected device, network, process or listener start")

    device = dict(port="2-1", bus=2, address=4, serial="private-a", product="USB radio", kind="generic")
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(session.radios, "open_radio", blocked),
        patch.object(session.radios, "list_radios", return_value=[device]) as inventory,
        patch.object(session.LoraService, "start", blocked),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = ReceiverOwner()
        field._services["receiver_owner"] = owner
        service = field._services["lora"] = session.build(field)
        service._reservation.claim(RECEIVER, "lora-listener")
        service._selected = session._Selection.identify(device, [device])
        service._radio_id = "lora:2-4"
        service._radio = SimpleNamespace()
        service._turn = session.plans.plan_for("US", ["longfast"])[0]
        service._turns = [service._turn]
        peer = session.companion_feed._peer(dict(num=42, long_name="Ridge", last_heard=time.time() - 90))
        service._companion(peer)
        service._companion(replace(peer, public_key="a" * 64,
                                   reported=dict(lat=0.125, lon=0.375, time=peer.last_seen)))
        service._feed.dropped = 3
        client, headers = sign_in(app)
        with (patch.object(service, "nodes", wraps=service.nodes) as reads,
              patch.object(service, "status", wraps=service.status) as states):
            yield SimpleNamespace(app=app, client=client, headers=headers, field=field,
                                  service=service, owner=owner, device=device, peer=peer,
                                  reads=reads, states=states, inventory=inventory)


def event_for(desk):
    _, boot, _ = bootstrap(desk.client, HOME)
    snapshot = desk.client.get(COMMANDS).json
    command, = (c for c in snapshot["commands"] if c["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert COMMAND not in snapshot["disabled"] and "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                request={"radio_id": ""}, registryRevision=snapshot["revision"])


def change_radio(desk):
    desk.device["address"] = 8
    desk.owner.cancel_all()
    with pytest.raises(Busy):
        desk.owner.claim(RECEIVER, "another-listener")
    desk.service._reservation.close()
    desk.owner.claim(RECEIVER, "survey")
    desk.service._companion(replace(desk.peer, name="Valley", node_id="0000002b",
                                    last_seen=time.time() - 12))


def check_report(desk, reply):
    assert reply.status_code == 200
    result = reply.json["result"]
    assert result["listener"] == session.LoraService.status(desk.service)
    page = session.LoraService.nodes(desk.service).to_json()
    for row in page["rows"]:
        row["public_key"] = "[withheld]"
        if row["reported"]:
            row["reported"].update(lat="[withheld]", lon="[withheld]")
    assert result["peers"] == page
    assert page["dropped"] == 3 and page["rows"][-1]["heard"] == 2
    assert b"private-" not in reply.data and b"a" * 64 not in reply.data
    assert page["rows"][-1]["reported"]["lat"] == "[withheld]"
    return result


def test_session_snapshot_identity_and_ownership():
    with offline() as desk:
        event = event_for(desk)

        def read():
            return check_report(desk, desk.client.post(INVOKE, json=event, headers=desk.headers))

        first = read()
        assert first["listener"]["nodes"] == 1
        assert first["radios"][0]["owner"] == "lora-listener"
        desk.device["serial"] = "private-b"
        assert "identity changed" in read()["conflict"]
        desk.device["serial"] = "private-a"
        desk.owner.cancel_all()
        assert "still reserved" in read()["conflict"]
        change_radio(desk)
        latest = read()
        assert latest["listener"]["nodes"] == 2
        assert latest["radios"][0]["id"] == "lora:2-8"
        assert latest["radios"][0]["owner"] == "survey"
        assert desk.reads.call_count == desk.inventory.call_count == 4
        desk.device["address"] = 4
        assert "no longer owns" in read()["conflict"]


def test_pinned_read_requires_the_same_active_listener():
    with offline() as desk:
        event = event_for(desk)
        event["request"]["radio_id"] = "lora:2-4"

        def submit():
            return desk.client.post(INVOKE, json=event, headers=desk.headers)

        check_report(desk, submit())
        desk.device["serial"] = "private-b"
        assert submit().status_code == 409
        desk.device["serial"] = "private-a"
        desk.owner.cancel_all()
        denied = submit()
        assert denied.status_code == 409 and "still reserved" in denied.json["error"]
        change_radio(desk)
        assert submit().status_code == 409
        desk.service._turn = None
        assert submit().status_code == 409
        desk.reads.assert_called_once_with(0, 500, attach=False)


def test_drive_ownership_refuses_another_listener():
    with offline() as desk:
        event = event_for(desk)
        desk.service._session_id = "drive"
        report = check_report(desk, desk.client.post(INVOKE, json=event, headers=desk.headers))
        assert report["listener"]["session_id"] == "drive"
        for path in ("/api/lora/listen", "/api/lora/listen/stop"):
            reply = desk.client.post(path, json={}, headers=desk.headers)
            assert reply.status_code == 409
        assert desk.owner.owner_of(RECEIVER) == "lora-listener"
        assert desk.service._thread is None


def test_refuse_before_reading_the_session():
    with offline() as desk:
        event = event_for(desk)
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        assert desk.client.post(INVOKE, json=event).status_code == 403
        for change in (dict(documentId="expired"), dict(revision=None), dict(registryRevision=""),
                       dict(request={"port": "auto"})):
            assert desk.client.post(INVOKE, json=event | change, headers=desk.headers).status_code == 409
        event["request"]["radio_id"] = "auto"
        assert desk.client.post(INVOKE, json=event, headers=desk.headers).status_code == 403
        event["request"]["radio_id"] = ""
        with desk.client.session_transaction() as signed_in:
            signed_in["user"] = "other"
        assert desk.client.post(INVOKE, json=event, headers=desk.headers).status_code == 403
        desk.states.assert_not_called()
        desk.reads.assert_not_called()
        desk.inventory.assert_not_called()


def test_missing_services_and_partial_inventory():
    with offline() as desk:
        event = event_for(desk)
        desk.field._services["receiver_owner"] = None
        report = check_report(desk, desk.client.post(INVOKE, json=event, headers=desk.headers))
        assert "unknown" in report["conflict"]
        desk.inventory.side_effect = OSError
        report = check_report(desk, desk.client.post(INVOKE, json=event, headers=desk.headers))
        assert report["radios"] is None
        desk.field._services["lora"] = None
        assert desk.client.post(INVOKE, json=event, headers=desk.headers).status_code == 503
        desk.field._services.update(lora=desk.service, receiver_owner=desk.owner)


def browser_session():
    with redirect_stderr(StringIO()), offline() as desk:
        client = desk.client
        html, boot, _ = bootstrap(client, HOME)
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', html)}
        print(json.dumps(dict(html=html, assets=assets)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            assert message["document"] == boot["documentId"]
            if "event" not in message:
                reply = client.get(COMMANDS, headers={"X-Workspace-Document": message["document"]})
                revision = reply.json["revision"]
            else:
                event = message["event"]
                assert event["registryRevision"] == revision
                assert event["documentId"] == boot["documentId"] and event["revision"] == boot["revision"]
                assert message["csrf"] == desk.headers["X-CSRF-Token"]
                assert event["id"] in ("lora.refresh", COMMAND)
                pinned = event["request"].get("radio_id")
                if pinned:
                    assert pinned == "lora:2-4"
                    desk.owner.cancel_all()
                elif desk.reads.call_count == 1:
                    change_radio(desk)
                elif desk.reads.call_count == 2:
                    for _ in range(4):
                        bootstrap(client)
                reply = client.post(INVOKE, json=event, headers=desk.headers)
                if pinned:
                    assert reply.status_code == 409 and desk.reads.call_count == 1
                elif event["id"] == COMMAND:
                    if reply.status_code == 409:
                        assert desk.reads.call_count == 2 and desk.inventory.call_count == 3
                        print(json.dumps(dict(status=409, json=reply.json)), flush=True)
                        return
                    check_report(desk, reply)
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
