"""Exercise the signed-in receiver page with in-memory claims and decoder records."""

import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.field.sdr import DecoderJob, Receiver
from src.core.hostradio import service as wifi
from src.core.sdr import service as sdr
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/devices/receivers"
COMMAND = "receivers.refresh"
RECEIVER = "rtlsdr:private-serial"


def blocked(*args, **kwargs):
    pytest.fail("Unexpected hardware, network, process or job access")


@contextmanager
def desktop():
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(wifi.wifi_inventory, "wifi_adapters", blocked),
        patch.object(wifi.HostRadioService, "start", blocked),
        patch.object(sdr.discovery, "list_receivers", blocked),
        patch.object(sdr.SdrService, "start", blocked),
        patch.object(sdr.JobStore, "load", return_value=()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        decoder = field._services["sdr"] = sdr.build(field)
        host = field._services["hostradio"] = wifi.build(field)
        host._adapters = [dict(interface="wifi0", phy="phy0", reason="Driver unavailable",
                               serial="private-adapter", path="private-path")]
        job = DecoderJob(id="recording", decoder="rtl_433", receiver_id=RECEIVER, options={},
                         state="ended", started_at=10, ended_at=20, end_words="",
                         records=17, dropped=3, program="rtl_433")
        decoder._jobs[job.id] = job
        claim = owner.claim(RECEIVER, "reader")
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]
        with patch.object(host, "status", wraps=host.status) as reads:
            yield SimpleNamespace(app=app, client=client, headers=headers, boot=boot, html=html,
                                  field=field, owner=owner, job=job, claim=claim, reads=reads)


def event_for(desk):
    snapshot = desk.client.get(COMMANDS).json
    command, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"]
    assert command["confirmation"] == "none" and command["requestSchema"] == {}
    assert COMMAND not in snapshot["disabled"]
    return dict(id=COMMAND, registryRevision=snapshot["revision"], request={},
                documentId=desk.boot["documentId"], revision=desk.boot["revision"])


def verify_read(desk, response):
    assert response.status_code == 200
    assert b"private-" not in response.data
    result = response.json["result"]
    adapter, = result["hostradio"]["adapters"]
    assert adapter["serial"] == adapter["path"] == "[withheld]"
    assert adapter["reason"] == "Driver unavailable"
    row, = result["sdr"]["receivers"]
    assert row["owner"] == desk.owner.owner_of(RECEIVER)
    assert row["available"] is (row["owner"] is None)
    job, = row["jobs"]
    record = desk.job.to_json()
    assert job == {key: record[key] for key in (
        "id", "decoder", "state", "started_at", "ended_at", "records", "dropped"
    )}
    return row


def test_shared_reader_stays_reserved_through_cancellation_and_partial_release():
    with desktop() as desk:
        event = event_for(desk)

        def read():
            return verify_read(desk, desk.client.post(INVOKE, json=event, headers=desk.headers))

        second = desk.owner.claim(RECEIVER, "reader", share=True)
        assert read()["leases"] == 2
        desk.owner.cancel_all()
        desk.owner.release(second)
        held = read()
        assert held["leases"] == 1 and held["cancel_requested"] and not held["available"]
        desk.owner.release(desk.claim)
        free = read()
        assert free["leases"] == 0 and free["available"] and free["owner"] is None
        assert desk.reads.call_count == 3


def test_cached_inventory_survives_release_without_discovery_or_decoder_history():
    with desktop() as desk:
        receiver = Receiver(id="hackrf:private-id", kind="hackrf", serial="private-id",
                            product="Receiver", label="Receiver private-id", index=0, tuner="",
                            owner=None, ppm_applied=None, ppm_pending=None, last_check=None)
        with patch.object(sdr.discovery, "list_receivers", return_value=[receiver]):
            assert desk.client.get("/api/sdr/receivers").status_code == 200
        event = event_for(desk)

        def read():
            reply = desk.client.post(INVOKE, json=event, headers=desk.headers)
            assert reply.status_code == 200 and b"private-" not in reply.data
            rows = reply.json["result"]["sdr"]["receivers"]
            cached, = (row for row in rows if row["in_inventory"])
            assert cached["kind"] == receiver.kind and not cached["jobs"]
            return cached

        lease = desk.owner.claim(receiver.id, "listener")
        held = read()
        assert held["owner"] == "listener" and not held["available"]
        desk.owner.release(lease)
        free = read()
        assert free["owner"] is None and free["available"]


def test_missing_or_closed_owner_does_not_imply_availability():
    with desktop() as desk:
        event = event_for(desk)

        def read():
            response = desk.client.post(INVOKE, json=event, headers=desk.headers)
            assert response.status_code == 200
            return response.json["result"]["sdr"]["receivers"]

        desk.owner.release(desk.claim)
        desk.owner.close()
        assert read()[0]["available"] is False
        desk.field._services["receiver_owner"] = None
        row, = read()
        assert row["available"] is None and row["leases"] is None
        desk.field._services["sdr"] = None
        assert read() == []


def test_refusal_before_receiver_read():
    with desktop() as desk:
        event = event_for(desk)
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        assert desk.client.post(INVOKE, json=event).status_code == 403
        for change in (dict(documentId="expired"), dict(revision=None),
                       dict(request={"receiver_id": "auto"}), dict(registryRevision="")):
            reply = desk.client.post(INVOKE, json=event | change, headers=desk.headers)
            assert reply.status_code == 409
        with desk.client.session_transaction() as session:
            session["user"] = "different"
        assert desk.client.post(INVOKE, json=event, headers=desk.headers).status_code == 403
        desk.reads.assert_not_called()


def browser_session():
    with redirect_stderr(StringIO()), desktop() as desk:
        client = desk.client
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            headers = {"X-Workspace-Document": message["document"]}
            assert message["document"] == desk.boot["documentId"]
            if "event" not in message:
                reply = client.get(COMMANDS, headers=headers)
                revision = reply.json["revision"]
            else:
                assert message["csrf"] == desk.headers["X-CSRF-Token"]
                headers["X-CSRF-Token"] = message["csrf"]
                event = message["event"]
                assert event == dict(id=COMMAND, request={}, documentId=message["document"],
                                     revision=desk.boot["revision"], registryRevision=revision)
                before = desk.reads.call_count
                if before == 1:
                    desk.owner.release(desk.claim)
                if before == 2:
                    for _ in range(4):
                        bootstrap(client)
                reply = client.post(INVOKE, headers=headers, json=event)
                if before == 2:
                    assert reply.status_code == 409 and desk.reads.call_count == before
                else:
                    verify_read(desk, reply)
                    assert desk.reads.call_count == before + 1
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
