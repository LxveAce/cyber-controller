from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.uploads.queue import NOT_SENT
from tests.test_drive_service import field as field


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
