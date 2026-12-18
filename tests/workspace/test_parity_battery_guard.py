"""Power changes at the Drive workspace boundary, with a real recorder and store."""

import json
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import current_thread
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.drive.recorder import DriveRecorder, recover
from src.core.drive.store import SessionStore
from src.core.field import files
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import PAGE, observe, opened, preflight, start

PREVIEW = "drive.power"
APPLY = "drive.protect"
CHOICE = {"platform": "host", "policy": "continue"}


@pytest.fixture
def drive(tmp_path):
    with opened(tmp_path / "live") as (client, headers, field, ingestor):
        health = {"battery_percent": 68, "charging": False}
        field.health = lambda: health
        boot = bootstrap(client, PAGE)[1]

        def send(command, data, decision=None, **changes):
            nonlocal boot
            event = dict(id=command, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=client.get(COMMANDS).json["revision"], request=data)
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": "true"} if decision else {}
            reply = client.post(INVOKE, headers=headers | extra, json=event | changes)
            if command == "drive.begin" and reply.status_code == 200:
                boot = bootstrap(client, PAGE)[1]
            return reply

        yield send, health, field, ingestor


def preview(send, **changes):
    reply = send(PREVIEW, CHOICE | changes)
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def review(send, data):
    reply = send(APPLY, data)
    assert reply.status_code == 428, reply.json
    assert data["record"] in reply.json["consequences"]
    return reply.json["decision"]


def apply_policy(send, **changes):
    data = preview(send, **changes)["action"]
    reply = send(APPLY, data, review(send, data))
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def test_low_charge_warns_and_refuses_previously_reviewed_start(drive):
    send, health, field, ingestor = drive
    data = preflight(send)
    decision = send("drive.begin", data).json["decision"]
    health["battery_percent"] = 9
    assert preview(send)["level"] == "low"
    health["battery_percent"] = 5
    power = preview(send)
    assert power["level"] == "critical" and power["blocked"] == "Start drive"
    assert send("drive.begin", data, decision).status_code == 409
    assert not send("drive.preflight", {"board": "USB-A"}).json["result"]["ok"]
    ingestor.add_event_observer.assert_not_called()
    health["charging"] = True
    assert preview(send)["charging"] == "Charging"
    assert not preview(send)["blocked"]
    start(send)
    assert field.service("drive").running()


def test_checkpoint_survives_power_change_and_recovers_without_shutdown(drive, tmp_path):
    send, health, field, ingestor = drive
    record = start(send)
    observe(ingestor)
    health["battery_percent"] = 4
    saved = apply_policy(send)
    assert saved["outcome"] == "saved" and saved["active"]
    assert saved["last"]["record"] == record and saved["last"]["rows"] == 1
    store = field.service("drive_store")
    assert store.load(record).state == "running"
    copy = SessionStore(tmp_path / "recovery")
    with DriveRecorder.active(store, record)._writer:
        shutil.copytree(store.root, copy.root)
    interrupted = recover(copy, record)
    assert interrupted.state == "incomplete"
    assert len(copy.read(record, "observations", 0, 10).rows) == 1
    assert recover(copy, record) == interrupted
    health.update(battery_percent=15, charging=True)
    DriveRecorder.active(store, record).checkpoint()
    assert preview(send)["last"] == saved["last"]
    assert field.service("drive").running()


def test_preview_follows_existing_battery_checkpoint_without_a_stop(drive):
    send, health, field, ingestor = drive
    record = start(send)
    observe(ingestor)
    health["battery_percent"] = 5
    recorder = DriveRecorder.active(field.service("drive_store"), record)
    recorder.checkpoint()
    power = preview(send, policy="stop")
    assert power["last"]["rows"] == 1
    assert power["outcome"] == "saved" and power["active"]
    assert power["pending"] == recorder.counters()["pending"]
    health.update(battery_percent=None, charging=None)
    unknown = preview(send, policy="stop")
    assert unknown["level"] == "unknown" and unknown["charging"] == "Charging unknown"
    assert unknown["last"] == power["last"] and not unknown["action"]
    assert field.service("drive").running()


def test_power_restored_during_checkpoint_cancels_only_the_stop(drive):
    send, health, field, ingestor = drive
    start(send)
    observe(ingestor)
    health["battery_percent"] = 2
    write = files.atomic_write
    request_thread = current_thread()

    def restored(path, data):
        write(path, data)
        if path.name == "session.json" and current_thread() is request_thread:
            health["charging"] = True

    with patch.object(files, "atomic_write", restored):
        result = apply_policy(send, policy="stop")
    assert result["outcome"] == "changed" and result["last"]["rows"] == 1
    assert result["active"] and field.service("drive").running()


def test_platform_preview_requires_local_review_and_stops_only_the_recording(drive):
    send, health, field, ingestor = drive
    record = start(send)
    observe(ingestor)
    health["battery_percent"] = 3
    host = preview(send)["host"]
    other = "Linux" if host != "Linux" else "Windows"
    foreign = preview(send, platform=other, policy="stop")
    assert foreign["action"] is None and other in foreign["preview"]
    data = preview(send, platform=host, policy="stop")["action"]
    assert send(APPLY, data | {"platform": other}).status_code == 409
    decision = review(send, data)
    assert field.service("drive").running()
    edited = send(APPLY, data | {"policy": "continue"}, decision)
    assert edited.status_code == 403 and edited.json["error"] == "Decision expired or changed."
    assert send(APPLY, data, revision=-1).status_code == 409
    result = apply_policy(send, policy="stop")
    assert result["outcome"] == "saved" and not result["active"]
    assert field.service("drive_store").load(record).state == "stopped"
    assert not field.service("drive").running()
    ingestor.remove_event_observer.assert_called_once()
    assert preview(send)["last"] == result["last"]


@pytest.mark.parametrize("level,charging", [(4, True), (None, False), (4, None), (8, False),
                                             (0, False)])
def test_power_change_voids_review(drive, level, charging):
    send, health, field, _ = drive
    start(send)
    health["battery_percent"] = 4
    data = preview(send, policy="stop")["action"]
    decision = review(send, data)
    health.update(battery_percent=level, charging=charging)
    assert send(APPLY, data, decision).status_code == 409
    assert field.service("drive").running()
    power = preview(send, policy="stop")
    assert power["percent"] == level
    if level != 0:
        assert power["action"] is None


def test_external_power_is_not_proof_of_charging(drive):
    send, health, field, _ = drive
    start(send)
    health.clear()
    health["battery_percent"] = 2
    with patch("psutil.sensors_battery", return_value=SimpleNamespace(power_plugged=True)):
        power = preview(send, policy="stop")
        assert "unknown" in power["charging"].lower()
        assert power["action"] is None
    assert field.service("drive").running()
    assert send(PREVIEW, CHOICE | {"policy": "shutdown"}).status_code == 400


@pytest.mark.parametrize("fail_final", [False, True])
def test_storage_failure_never_promises_a_save(drive, fail_final):
    send, health, field, ingestor = drive
    record = start(send)
    observe(ingestor)
    health["battery_percent"] = 4
    first = apply_policy(send)["last"]
    write = files.atomic_write

    def full(path, data):
        if path.name == "session.json":
            if not fail_final or json.loads(data)["state"] == "stopped":
                raise OSError("no space")
        write(path, data)

    with patch.object(files, "atomic_write", full):
        observe(ingestor)
        result = apply_policy(send, policy="stop")
        assert result["outcome"] == ("incomplete" if fail_final else "failed")
        assert result["active"] is not fail_final
        assert result["risk"] and result["last"]["record"] == record
        if not fail_final:
            assert result["last"] == first
            assert apply_policy(send)["outcome"] == "failed"
    if not fail_final:
        assert apply_policy(send)["outcome"] == "saved"
    assert field.service("drive_store").load(record).state == "running"


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as (client, _, field, ingestor):
        health = {}
        field.health = lambda: health
        for line in sys.stdin:
            message = json.loads(line)
            health.update(message.pop("health"))
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {
                PAGE, COMMANDS, INVOKE, "/api/work/query", "/api/drive/warnings",
            }
            reply = client.open(**message)
            if path == INVOKE and reply.status_code == 200 and reply.json["id"] == "drive.begin":
                observe(ingestor)
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
