import json
import sys
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src.core import live_capture as live
from src.ui.web.field_wiring import FieldContext
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_live_capture import Source
from tests.workspace.test_providers import FRAMES, VIEWER
from tests.workspace.test_providers import capture as pcap
from tests.workspace.test_wire_frames import offline

PAGE = "/work/capture/capture-packets"
ANALYZE = "/work/analyze/packets"
START = "capture-packets.record"
STOP = "capture-packets.halt"
READ = "capture-packets.follow"
LIST = "capture-packets.interfaces"
REMOVE = "capture-packets.remove"


@contextmanager
def capture():
    with TemporaryDirectory() as root, offline() as (client, headers):
        field = client.application.extensions["cc_field"]
        field.load_settings = Mock(return_value={"_disclaimer_ack": True})
        with patch.object(live.install, "captures_dir", return_value=Path(root)), \
                patch.object(live, "Pcap", return_value=Source()):
            service = FieldContext.service(field, "live_capture")
        assert service is not None
        yield client, headers, service, field
        service.close()


@pytest.fixture
def page():
    with capture() as (client, headers, service, field):
        boot = bootstrap(client, PAGE)[1]

        def post(command, data, token=None, *, remote=False, **extra):
            event = dict(id=command, request=data, documentId=boot["documentId"],
                         revision=boot["revision"],
                         registryRevision=client.get(COMMANDS).json["revision"])
            confirm = ({"X-Workspace-Confirm": "true", "X-Workspace-Decision": token}
                       if token else {})
            return client.post(INVOKE, json=event | extra,
                               headers=headers | confirm | (VIEWER if remote else {}))

        listing = post(LIST, {}).json["result"]
        adapter, = listing["interfaces"]
        plan = dict(interface=adapter["id"], label=adapter["label"], filter="udp",
                    acknowledged=True, notice=listing["notice"], destination=listing["destination"])
        yield client, headers, service, field, plan, post, boot


def start(page):
    _, _, service, _, plan, post, _ = page
    review = post(START, plan)
    assert review.status_code == 428 and "Write" in review.json["consequences"]
    response = post(START, plan, review.json["decision"])
    assert response.status_code == 200, response.json
    service.source.ready.wait()
    return response.json["result"]["runId"]


def test_legacy_recording_requires_the_same_erase_review(page, monkeypatch):
    client, _, service, _, _, post, _ = page
    credentials = client.application.extensions["cc_web_credentials"]
    monkeypatch.setattr(type(credentials), "username", "cc-desktop")
    folder = service.root / ("b" * 32)
    folder.mkdir(parents=True)
    (folder / "frames-1.pcap").write_bytes(pcap(*FRAMES))
    service.saved[folder.name] = live.Recording.load(folder)
    request = {"runId": folder.name}
    review = post(REMOVE, request)
    assert review.status_code == 428 and "Erase" in review.json["consequences"]
    assert folder.exists()
    assert post(REMOVE, request, review.json["decision"]).status_code == 200
    assert not folder.exists()


def test_live_rows_stop_and_reopen_in_packets(page):
    client, _, service, _, _, post, boot = page
    run_id = start(page)
    assert service.source.opened == [(service.source.adapter, "udp")]
    status = post(READ, {"expression": "frame.number > 2"}).json["result"]
    assert status["state"] == "running" and status["packets"] == 5
    assert [row["frame.number"] for row in status["rows"]] == [5, 4, 3]
    assert post(READ, {"expression": "bad == 0"}).json["result"]["diagnostic"]
    assert post(STOP, {"runId": "other"}).status_code == 409
    assert post(STOP, {"runId": run_id}).status_code == 200
    service.latest.thread.join()
    result = post(READ, {"expression": ""}).json["result"]
    assert result["state"] == "stopped"
    file, = result["files"]
    boot.update(bootstrap(client, ANALYZE)[1])
    command = "packets.liveOpen"
    assert post(command, dict(runId=run_id, file="../other")).status_code == 409
    result = post(command, dict(runId=run_id, file=file)).json["result"]
    assert result["total"] == 5 and result["capturedHex"] == "01002a"
    view = bootstrap(client, ANALYZE + "?file=" + result["fileRef"])[1]
    assert view["hasTable"] and view["readOnly"]
    (service.latest.folder / file).write_bytes(b"changed")
    assert post(command, dict(runId=run_id, file=file)).status_code == 409


def test_interface_filter_and_consent_bound_to_review(page):
    client, _, service, field, plan, post, boot = page
    assert client.post(INVOKE, json={"id": START}).status_code == 403
    assert post(LIST, {}, remote=True).status_code == 403
    assert post(START, plan, remote=True).status_code == 403
    assert post(START, plan | {"acknowledged": False}).status_code == 403
    assert post(START, plan | {"notice": "No data recorded."}).status_code == 403
    assert post(START, plan | {"destination": "elsewhere"}).status_code == 403
    assert post(START, plan | {"interface": "other"}).status_code == 409
    assert post(START, plan | {"label": "other"}).status_code == 409
    assert post(START, plan | {"filter": "host example.org"}).status_code == 400
    decision = post(START, plan).json["decision"]
    assert post(START, plan | {"filter": "tcp port 80"}, decision).status_code == 403
    decision = post(START, plan).json["decision"]
    assert post(START, plan, decision, revision=boot["revision"] + 1).status_code == 409
    field.load_settings.return_value = {}
    assert post(START, plan).status_code == 403
    field.load_settings.return_value = {"_disclaimer_ack": True}
    service.source.interfaces = Mock(side_effect=live.Unavailable(live.MISSING))
    assert post(LIST, {}).json["result"]["reason"] == live.MISSING
    assert post(START, plan).status_code == 503
    assert not service.source.opened


def test_saved_runs_survive_restart_and_removal_requires_fresh_confirmation(page):
    client, _, service, field, plan, post, boot = page
    run_id = start(page)
    request = {"runId": run_id}
    assert post(REMOVE, request).status_code == 409
    field.stop_all()
    service.latest.thread.join()
    file, = service.latest.files
    service.source = Source()
    start(page)
    field.stop_all()
    service.latest.thread.join()
    service.close()
    reopened = live.Captures(service.root, Source())
    field._services["live_capture"] = reopened
    assert not reopened.history("another operator")
    history = post(READ, {"expression": ""}).json["result"]["saved"]
    assert {row["runId"] for row in history} == {run_id, service.latest.id}
    boot.update(bootstrap(client, ANALYZE)[1])
    result = post("packets.liveOpen", dict(runId=run_id, file=file)).json["result"]
    assert result["total"] == 5
    boot.update(bootstrap(client, PAGE)[1])
    assert post(REMOVE, request, remote=True).status_code == 403
    decision = post(REMOVE, request)
    assert decision.status_code == 428 and "Erase" in decision.json["consequences"]
    assert post(REMOVE, {"runId": service.latest.id}, decision.json["decision"]).status_code == 403
    token = post(REMOVE, request).json["decision"]
    assert post(REMOVE, request, token).status_code == 200
    assert not (service.root / run_id).exists()
    assert (service.latest.folder / file).is_file()
    request = {"runId": service.latest.id}
    token = post(REMOVE, request).json["decision"]
    (service.latest.folder / file).write_bytes(b"unrelated")
    assert post(REMOVE, request, token).status_code == 409
    assert (service.latest.folder / file).read_bytes() == b"unrelated"


def test_decoded_addresses_and_large_file_handoff(page):
    client, _, service, _, plan, post, boot = page
    service.source = Source(pcap(*FRAMES, bytes(50000)))
    plan["filter"] = "udp port 53"
    run_id = start(page)
    assert service.source.opened == [(service.source.adapter, "udp port 53")]
    report = post(READ, {"expression": 'source == "10.0.0.1"'}).json["result"]
    row, = report["rows"]
    assert row["destination"] == "10.0.0.2" and "udp" in row["frame.protocols"]
    post(STOP, {"runId": run_id})
    service.latest.thread.join()
    file, = service.latest.files
    boot.update(bootstrap(client, ANALYZE)[1])
    opened = post("packets.liveOpen", dict(runId=run_id, file=file)).json["result"]
    assert opened["total"] == 4


@pytest.mark.parametrize("route", [False, True])
def test_stop_all(page, route):
    client, headers, service, field, plan, post, _ = page
    plan["filter"] = ""
    start(page)
    if route:
        response = client.post("/api/broadcast/intent", headers=headers, json={"verb": "stop_all"})
        assert response.status_code == 503  # No board hub in this test.
        assert "live_capture" in response.json.get("field_stopped", [])
        for thread in field._stopping["live_capture"]:
            thread.join()
    else:
        field.stop_all()
    assert service.latest.stop.is_set()
    service.latest.thread.join()
    assert post(READ, {"expression": ""}).json["result"]["state"] == "stopped"


def serve():
    output = sys.stdout
    with redirect_stdout(StringIO()), capture() as (client, _, service, field):
        for line in sys.stdin:
            message = json.loads(line)
            if message["path"] == PAGE and service.latest:
                service.source.interfaces = Mock(side_effect=live.Unavailable(live.MISSING))
            response = client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), file=output, flush=True)


if __name__ == "__main__":
    serve()
