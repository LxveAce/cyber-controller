from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import request as web_request

from src.core.uploads.queue import NOT_SENT
from src.ui.web import drive_api, gate_api
from tests.test_drive_api import _record
from tests.test_drive_api import drive as drive
from tests.test_drive_service import field as field

WAIT = 20


def test_a_discard_waiting_on_the_upload_queue_spares_a_resumed_drive(field, monkeypatch):
    drive = field.drive
    store = field.service("drive_store")

    def admit():
        drive.cancel_all()
        drive.resume(record)
        return 0

    field.services["uploads"] = SimpleNamespace(admit=admit)
    record = drive.start({"sources": ["boards"]}).id
    field.ingestor.publish("ap_found", {"bssid": "02:00:00:00:00:01", "ssid": "test"})
    delete = Mock(side_effect=AssertionError("Tried to delete the resumed drive"))
    monkeypatch.setattr(store, "delete", delete)

    with pytest.raises(ValueError, match="No matching drive is running"):
        drive.stop(record, keep=False, confirm_discard=True)

    assert drive.running()
    assert store.load(record).state == "running"
    assert len(store.read(record, "observations", 0, 2).rows) == 1


def test_a_stop_waiting_on_the_lock_spares_a_resumed_drive(field):
    drive = field.drive
    record = drive.start({"sources": ["hostradio"]}).id
    lock = drive._lock

    @contextmanager
    def resume_before_lock():
        drive._lock = lock
        drive.cancel_all()
        drive.resume(record)
        with lock:
            yield

    drive._lock = resume_before_lock()
    with pytest.raises(ValueError, match="No matching drive is running"):
        drive.stop(record, keep=True, upload_admission=NOT_SENT)

    assert drive.running()
    assert drive.stop(record, keep=True, upload_admission=NOT_SENT).state == "stopped"


class StopLock:
    def __init__(self, lock, waiting):
        self.lock = lock
        self.waiting = waiting

    def __enter__(self):
        if web_request and web_request.endpoint == "drive_stop":
            self.waiting.set()
        return self.lock.__enter__()

    def __exit__(self, *args):
        return self.lock.__exit__(*args)


@pytest.fixture
def routes(monkeypatch, request):
    waiting = Event()
    monkeypatch.setattr(drive_api, "Lock", lambda: StopLock(Lock(), waiting))
    # The routes capture the lock when the app is built.
    client, ctx, services = request.getfixturevalue("drive")
    return client, ctx, services, waiting


@pytest.mark.parametrize("keep", [False, True])
def test_stop_while_resume_opens_inputs_leaves_the_recording_running(routes, keep):
    client, ctx, services, waiting = routes
    url = _record(client, ctx.hub)
    service = services["drive"]
    service.cancel_all()
    service._lock = StopLock(service._lock, waiting)
    opening = Event()

    def start(*args):
        opening.set()
        assert waiting.wait(WAIT)
        return {"ok": True}

    services["boards"].start = start
    with ThreadPoolExecutor(1) as pool:
        resume = pool.submit(client.application.test_client().post, url + "/resume", json={})
        assert opening.wait(WAIT)
        reply = client.post(url + "/stop", json={"keep": keep, "confirm_discard": True})
        assert resume.result(WAIT).status_code == 200

    services["drive_store"].delete.assert_not_called()
    assert reply.status_code == 409
    assert reply.json == {"error": "This drive was resumed after your request. It is still "
                                   "recording. Nothing was stopped or deleted."}
    assert service.running()


@pytest.mark.parametrize("keep", [False, True])
def test_deleting_another_drive_does_not_delay_the_stop_until_after_resume(routes, keep):
    client, ctx, services, waiting = routes
    service = services["drive"]
    other = _record(client, ctx.hub)
    service.cancel_all()
    url = _record(client, ctx.hub)
    record = url.rsplit("/", 1)[1]
    store = services["drive_store"]
    deleting = Event()
    order = []

    def delete(key, *, confirm):
        if key == record:
            order.append("discard")
            return
        deleting.set()
        assert waiting.wait(WAIT)
        service.cancel_all()
        try:
            service.resume(record)
        except ValueError:
            assert store.load(record).state == "discarded"
        else:
            order.append("resume")

    store.delete.side_effect = delete
    other_client = client.application.test_client()
    with ThreadPoolExecutor(1) as pool:
        removal = pool.submit(other_client.delete, other, json={"confirm": True})
        assert deleting.wait(WAIT)
        reply = client.post(url + "/stop", json={"keep": keep, "confirm_discard": True})
        assert removal.result(WAIT).status_code == 200

    assert order == (["resume"] if keep else ["discard"])
    assert reply.status_code == 200
    assert reply.json["state"] == ("stopped" if keep else "discarded")
    assert service.running() is keep


def test_immediate_discard_deletes_the_requested_drive(drive):
    client, ctx, services = drive
    url = _record(client, ctx.hub)
    reply = client.post(url + "/stop", json={"keep": False, "confirm_discard": True})
    assert reply.status_code == 200 and reply.json["state"] == "discarded"
    services["drive_store"].delete.assert_called_once_with(url.rsplit("/", 1)[1], confirm=True)


@pytest.mark.parametrize("another_running", [False, True])
def test_stop_without_a_matching_drive_does_not_report_a_resume(drive, another_running):
    client, ctx, services = drive
    url = _record(client, ctx.hub)
    services["drive"].cancel_all()
    if another_running:
        _record(client, ctx.hub)
    reply = client.post(url + "/stop", json={"keep": False, "confirm_discard": True})
    assert reply.status_code == 400
    assert reply.json == {"error": "Invalid drive request or session data."}
    assert services["drive"].running() is another_running
    services["drive_store"].delete.assert_not_called()


def test_delete_while_stop_prepares_upload_files_answers_both_requests(drive, monkeypatch):
    client, ctx, services = drive
    ctx.local_only, ctx.vault = True, lambda: None
    monkeypatch.setattr(gate_api, "allows_operator", lambda vault: True)
    writing, deleted = Event(), Event()
    store = services["drive_store"]

    def offer(files, *, imported, asked_at):
        assert asked_at == 0
        list(files)
        return {}

    def write_export(key, name, data):
        writing.set()
        assert deleted.wait(WAIT)
        raise FileNotFoundError(name)

    services["uploads"] = SimpleNamespace(admit=lambda: 0, offer=offer)
    store.write_export = write_export
    store.delete.side_effect = lambda key, confirm: deleted.set()
    url = _record(client, ctx.hub)
    other_client = client.application.test_client()
    with ThreadPoolExecutor(1) as pool:
        stop = pool.submit(other_client.post, url + "/stop", json={"keep": True})
        assert writing.wait(WAIT)
        removal = client.delete(url, json={"confirm": True})
        reply = stop.result(WAIT)

    assert removal.status_code == 200 and removal.json == {"ok": True}
    store.delete.assert_called_once_with(url.rsplit("/", 1)[1], confirm=True)
    assert reply.status_code == 200 and reply.json["state"] == "stopped"
    assert "Drive saved. Upload preparation failed." in [w["text"] for w in reply.json["warnings"]]
