"""Run the Drive shell against the app with a simulated clock, disk and position feed."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.alerts.drive_watch import DriveWatch
from src.core.drive import recorder
from src.core.drive.front import Front
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import PAGE, opened

WARNINGS = "/api/drive/warnings"
COMMAND = "drive.acknowledge"
START = {"sources": ["boards"], "boards": {"ports": ["USB-A"]}}
EPOCH = 1700000000


@contextmanager
def recording(root):
    with opened(root) as (client, headers, field, _), patch.object(recorder, "Thread"):
        health = {"disk_free_bytes": 96 * 1024**2}
        field.health = lambda: health
        drive = field.service("drive")
        store = field.service("drive_store")
        session = drive.start(START)
        active = recorder.DriveRecorder.active(store, session.id)
        watch = DriveWatch(None, dict, root, front=Front(store, None, ""))
        watch.quiet(10)
        field.service("alert_watch").status = watch.status
        position = field.service("position")
        active.checkpoint()

        def sample(second, usable):
            clock = SimpleNamespace(time=lambda: EPOCH + second, monotonic=lambda: second)
            position.current = lambda: position.nearest(clock.time()) if usable else None
            position.status = lambda: {"usable": usable, "reason": "" if usable else "stale"}
            with patch.object(recorder, "time", clock):
                active._sample_position()

        def change(action):
            if action == "fail":
                with patch.object(store, "write_snapshot", side_effect=OSError):
                    active.checkpoint()
            elif isinstance(action, list):
                sample(*action)
            else:
                health["disk_free_bytes"] = action * 1024**2
                active.checkpoint()

        sample(0, True)
        try:
            yield client, headers, drive, active, change
        finally:
            drive.cancel_all()


@pytest.fixture
def running(tmp_path):
    with recording(tmp_path) as setup:
        yield setup


def command(client, target):
    boot = bootstrap(client, PAGE)[1]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=client.get(COMMANDS).json["revision"], request=target)


def confirm(client, headers, event, review):
    assert review.status_code == 428, review.json
    return client.post(INVOKE, json=event, headers=headers | {
        "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true",
    })


def test_quiet_storage_recurrence_and_stale_review(running):
    client, headers, drive, active, change = running
    state = client.get(WARNINGS).json
    low, = state["warnings"]
    assert state["quiet"] and low["code"] == "storage"
    target = dict(record=state["session_id"], occurrence=low["occurrence"])
    event = command(client, target)
    review = client.post(INVOKE, json=event, headers=headers)
    assert low["text"] in review.json["consequences"]
    assert confirm(client, headers, event, review).status_code == 200
    assert client.get(WARNINGS).json["warnings"] == [dict(low, acknowledged=True)]
    assert drive.state()["warnings"][0]["acknowledged"]
    change("fail")
    state = client.get(WARNINGS).json
    assert len(state["warnings"]) == 3 and state["quiet"]
    write = next(w for w in state["warnings"] if w["text"] == "Cannot save the recording.")
    event = command(client, dict(target, occurrence=write["occurrence"]))
    review = client.post(INVOKE, json=event, headers=headers)
    change(200)
    change("fail")
    assert confirm(client, headers, event, review).status_code == 409
    assert not any(w.acknowledged for w in active.warnings())
    change(96)
    assert client.get(WARNINGS).json["warnings"][-1]["occurrence"] != low["occurrence"]


def test_wrong_session_expired_revision_and_access_are_refused(running):
    client, headers, drive, active, change = running
    state = client.get(WARNINGS).json
    target = dict(record=state["session_id"], occurrence=state["warnings"][0]["occurrence"])
    event = command(client, target)
    assert client.application.test_client().get(WARNINGS).status_code == 401
    assert client.post(INVOKE, json=event).status_code == 403
    assert client.post(INVOKE, json=event, headers=headers | {"Forwarded": "for=192.0.2.1"}
                       ).status_code == 403
    assert client.post(INVOKE, json=dict(event, revision=event["revision"] + 1),
                       headers=headers).status_code == 409
    review = client.post(INVOKE, json=event, headers=headers)
    drive._active.stopping = True
    assert confirm(client, headers, event, review).status_code == 409
    drive.stop(active.session.id, keep=True)
    second = drive.start(START)
    current = drive._active.recorder
    current.checkpoint()
    new = client.get(WARNINGS).json["warnings"][0]["occurrence"]
    for wrong in (target, dict(target, record=second.id), dict(target, occurrence=new)):
        response = client.post(INVOKE, json=command(client, wrong), headers=headers)
        assert response.status_code == 409
    assert not current.warnings()[0].acknowledged


def test_sustained_fix_loss_and_recovery(running):
    client, _, _, active, change = running
    change(200)
    for sample in ([1, False], [15, False], [16, True], [20, False], [34, False]):
        change(sample)
        assert not client.get(WARNINGS).json["warnings"]
    change([35, False])
    lost, = client.get(WARNINGS).json["warnings"]
    assert lost["since"] == EPOCH + 20 and lost["notified_at"] == EPOCH + 35
    assert active.acknowledge_warning(lost["occurrence"])
    for sample in ([36, True], [38, False], [39, True], [41, True]):
        change(sample)
        assert client.get(WARNINGS).json["warnings"] == [dict(lost, acknowledged=True)]
    change([42, True])
    recovered = client.get(WARNINGS).json
    assert not recovered["warnings"]
    assert recovered["recovery"] == dict(since=EPOCH + 39, notified_at=EPOCH + 42)


if __name__ == "__main__":
    with TemporaryDirectory() as folder, recording(Path(folder)) as (client, _, _, _, change):
        for line in sys.stdin:
            message = json.loads(line)
            if "change" in message:
                change(message["change"])
                print("{}", flush=True)
                continue
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {
                PAGE, COMMANDS, INVOKE, WARNINGS, "/api/work/query",
            }
            visitor = client.application.test_client() if message.pop("anonymous", False) else client
            reply = visitor.open(**message)
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
