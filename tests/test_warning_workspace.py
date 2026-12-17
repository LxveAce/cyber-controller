from unittest.mock import Mock, patch

import pytest

from src.core.drive import recorder
from src.core.drive.store import SessionStore
from src.ui.web.workspace.kit.routes import discover


@pytest.fixture
def active(tmp_path):
    store = SessionStore(tmp_path)
    with patch.object(recorder, "Thread"):
        drive = recorder.DriveRecorder(store, store.create("live", "Loop"), None, {},
                                       {"disk_free_bytes": 0})
        yield drive
        drive.finish(True)


def test_same_time_recurrence_and_resume_reject_old_acknowledgements(active):
    with patch.object(recorder, "time", Mock(time=lambda: 1700000000.0)):
        active.checkpoint()
        first, = active.warning_snapshot()["warnings"]
        for _ in range(2):
            assert active.acknowledge_warning(first["occurrence"])
        active.health["disk_free_bytes"] = 150 * 1024**2
        active.checkpoint()
        assert active.store.load(active.session.id).warnings[0].acknowledged
        active.health["disk_free_bytes"] = 160 * 1024**2
        active.checkpoint()
        assert not active.store.load(active.session.id).warnings
        active.health["disk_free_bytes"] = 0
        active.checkpoint()
        again, = active.warning_snapshot()["warnings"]
        assert again["since"] == first["since"]
        assert not active.acknowledge_warning(first["occurrence"])
        saved = active.finish(True)
        assert not active.acknowledge_warning(again["occurrence"])
        resumed = recorder.DriveRecorder(active.store, saved, None, {}, active.health)
        resumed.checkpoint()
        assert not resumed.acknowledge_warning(again["occurrence"])
        assert not resumed.warnings()[0].acknowledged
        resumed.finish(True)


def test_new_evidence_loss_reopens_only_that_warning(active):
    active.evidence.errors = 1
    active.health["battery_percent"] = 4
    active.checkpoint()
    low, lost, battery = active.warning_snapshot()["warnings"]
    assert low["code"] == lost["code"] == "storage"
    assert "battery" in battery["text"].lower()
    assert active.acknowledge_warning(lost["occurrence"])
    assert active.warning_snapshot()["warnings"] == [low, dict(lost, acknowledged=True), battery]
    active.evidence.dropped += 1
    assert not active.acknowledge_warning(lost["occurrence"])
    first, newer, last = active.warning_snapshot()["warnings"]
    assert (first, last) == (low, battery)
    assert not newer["acknowledged"] and newer["occurrence"] != lost["occurrence"]


def test_failed_save_retries_keep_the_same_occurrence_until_a_success(active):
    active.health["disk_free_bytes"] = 200 * 1024**2
    with patch.object(active.store, "write_snapshot", side_effect=OSError):
        active.checkpoint()
        faults = active.warning_snapshot()["warnings"]
        assert len(faults) == 2
        for item in faults:
            assert active.acknowledge_warning(item["occurrence"])
        active.checkpoint()
        assert all(w.acknowledged for w in active.warnings())
    active.checkpoint()
    remaining, = active.warnings()
    assert remaining.lasting and remaining.acknowledged
    with patch.object(active.store, "write_snapshot", side_effect=OSError):
        active.checkpoint()
        assert len(active.warnings()) == 2
        assert not any(w.acknowledged for w in active.warnings())


def test_drive_discovers_the_panel():
    page = next(module for module in discover() if module["slug"] == "drive")
    assert page["script"] == "pages/capture/drive.js"
    assert "pages/capture/drive/warning.js" in page["extensions"]
    assert {"name": "warning", "title": "Recording warnings"} in page["panels"]
