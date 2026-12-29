"""Exercise Home and Drive with a temporary session store and two offline inputs."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

import pytest

from tests.workspace.test_dispatch import (
    COMMANDS, HOME, INVOKE, bootstrap, while_settings_are_held)
from tests.workspace.test_wire_drive_live import PAGE, observe, opened

CHECK = "inventory.driveCheck"
START = "inventory.driveStart"
STOP = "inventory.driveStop"


def document(client, headers, path):
    boot = bootstrap(client, path)[1]
    version = client.get(COMMANDS).json["revision"]

    def send(command, data, decision=None, *, forwarded=False, **changes):
        extra = {"Forwarded": "for=192.0.2.1"} if forwarded else {}
        if decision:
            extra.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
        event = dict(id=command, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=version, request=data)
        return client.post(INVOKE, headers=headers | extra, json=event | changes)

    return send


def draft(send, port):
    response = send(CHECK, {"board": port})
    assert response.status_code == 200, response.json
    result = response.json["result"]
    assert result["ok"] and result["board"] == port and result["free"] > 0
    return {"board": port, "check": result["check"]}


@pytest.mark.parametrize("port", ["USB-A", "USB-B"])
def test_two_launches_share_one_recorder_and_stop_keeps_work(tmp_path, port):
    with opened(tmp_path) as (client, headers, field, ingestor):
        field.device_manager.get_device("USB-B").connected = True
        first = document(client, headers, HOME)
        second = document(client, headers, HOME)
        one = draft(first, port)
        two = draft(second, "USB-B" if port == "USB-A" else "USB-A")
        review = first(START, one)
        other = second(START, two)
        assert review.status_code == other.status_code == 428
        assert "without uploading" in review.json["consequences"]
        ingestor.add_event_observer.assert_not_called()
        store = field.service("drive_store")
        assert not store.list()
        started = first(START, one, review.json["decision"])
        assert started.status_code == 200, started.json
        record = started.json["result"]["record"]
        assert second(START, two, other.json["decision"]).status_code == 409
        assert first(START, one, review.json["decision"]).status_code != 200
        assert second(CHECK, {"board": ""}).json["result"]["record"] == record
        assert field.service("boards").status()["ports"] == (port,)
        ingestor.add_event_observer.assert_called_once()
        if port == "USB-A":
            observe(ingestor)
        drive = document(client, headers, PAGE)
        live = drive("drive.monitor", {"record": record, "cursor": 0}).json["result"]
        assert live["record"] == record and live["sources"][0]["port"] == port
        assert second(STOP, {"record": "stale"}).status_code == 409
        ingestor.remove_event_observer.assert_not_called()
        field.load_settings = lambda: {"uploads": {"auto_upload": True}}
        stopped = while_settings_are_held(
            lambda: second(STOP, {"record": record}, forwarded=True))
        assert stopped.status_code == 200, stopped.json
        assert stopped.json["result"]["record"] == record
        assert first(STOP, {"record": record}).status_code == 409
        assert not field.service("drive").running()
        ingestor.remove_event_observer.assert_called_once()
        saved, = store.list()
        assert saved.id == record and saved.state == "stopped"
        if port == "USB-A":
            assert len(store.read(record, "observations", 0, 10).rows) == 1


def test_concurrent_confirmations_can_only_claim_one_recording(tmp_path):
    with opened(tmp_path) as (client, headers, field, ingestor):
        field.device_manager.get_device("USB-B").connected = True
        launch = Barrier(2, timeout=5)
        attempts = []
        for port in ("USB-A", "USB-B"):
            send = document(client, headers, HOME)
            data = draft(send, port)
            attempts.append((send, data, send(START, data).json["decision"]))

        def confirm(send, data, decision):
            launch.wait()
            return send(START, data, decision)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(confirm, *args) for args in attempts]
            responses = sorted((f.result() for f in futures), key=lambda r: r.status_code)
        assert [r.status_code for r in responses] == [200, 409]
        result = responses[0].json["result"]
        assert field.service("boards").status()["ports"] == (result["board"],)
        assert [s.id for s in field.service("drive_store").list()] == [result["record"]]
        ingestor.add_event_observer.assert_called_once()
        field._services["position"].status = lambda: pytest.fail("Stop queried position")
        assert send(STOP, {"record": result["record"]}).status_code == 200
        ingestor.remove_event_observer.assert_called_once()


def test_review_rejects_changed_inputs_and_foreign_access_without_start(tmp_path):
    with opened(tmp_path) as (client, headers, field, ingestor):
        field.device_manager.get_device("USB-B").connected = True
        send = document(client, headers, HOME)
        one, two = (draft(send, port) for port in ("USB-A", "USB-B"))
        assert one["check"] != two["check"]
        assert send(CHECK, {"board": ""}, forwarded=True).status_code == 403
        assert send(START, one, forwarded=True).status_code == 403
        assert send(START, one, revision=-1).status_code == 409
        assert send(START, one | {"board": "USB-B"}).status_code == 409
        decision = send(START, one).json["decision"]
        assert send(START, two, decision).status_code == 403
        decision = send(START, one).json["decision"]
        field.load_settings = lambda: {"drive": {"row_policy": "full"}}
        assert send(START, one, decision).status_code == 409
        field.load_settings = dict
        one = draft(send, "USB-A")
        decision = send(START, one).json["decision"]
        field.load_settings = lambda: {"uploads": {"auto_upload": True}}
        assert send(CHECK, {"board": "USB-A"}).json["result"]["ok"]
        assert send(START, one, decision).status_code == 409
        ingestor.add_event_observer.assert_not_called()
        assert not field.service("drive_store").list()


def test_single_device_home_does_not_offer_or_start_another_board(tmp_path):
    with opened(tmp_path) as (client, headers, field, ingestor):
        field.device_manager.get_device("USB-B").connected = True
        device = bootstrap(client, HOME)[1]["devices"][0]
        send = document(client, headers, HOME + "?device=" + device["id"])
        result = send(CHECK, {"board": ""}).json["result"]
        assert result["boards"] == [device["port"]]
        other = "USB-B" if device["port"] == "USB-A" else "USB-A"
        assert other not in str(send(CHECK, {"board": other}).json["result"])
        assert send(START, {"board": other, "check": result["check"]}).status_code == 409
        ingestor.add_event_observer.assert_not_called()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as (client, _, field, ingestor):
        field.device_manager.get_device("USB-B").connected = True
        for line in sys.stdin:
            request = json.loads(line)
            path = request["path"]
            assert path.startswith("/work/assets/") or path in {
                HOME, "/work/operate/calculator", "/work/settings/help", COMMANDS, INVOKE,
                "/api/work/query", "/api/work/boards", "/api/work/describe?page=inventory",
                "/api/work/describe?page=help",
            }
            if path == INVOKE:
                assert json.loads(request["data"])["id"] in {CHECK, START, STOP}
            with client.open(**request) as reply:
                print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                      body=reply.get_data(as_text=True))), flush=True)
