from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.drive import service
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from src.core.field.hub import FieldHub

MISSING = "Recording queue full. Some rows are missing."
UNCERTAIN = "Recording may be incomplete."


@pytest.fixture
def recorder(tmp_path):
    store = SessionStore(tmp_path)
    writer = DriveRecorder(store, store.create("live", "test"), None, {}, None)
    yield writer
    writer.finish(True)


def check_saved(saved, dropped, *warnings):
    assert saved.counts["dropped"] == dropped
    assert [(w.code, w.text, w.lasting) for w in saved.warnings] == [
        ("storage", text, True) for text in warnings
    ]


def test_count_lost_survives_checkpoint(recorder):
    recorder.count_lost(3)
    assert recorder.counters()["dropped"] == 3
    assert [w.text for w in recorder.warnings()] == [MISSING]
    recorder.checkpoint()
    check_saved(recorder.store.load(recorder.session.id), 3, MISSING)
    recorder.count_lost(1)
    check_saved(recorder.finish(True), 4, MISSING)


def test_zero_and_finished_counts_change_nothing(recorder):
    recorder.count_lost(0)
    check_saved(recorder.finish(True), 0)
    recorder.count_lost(2, unsettled=True)
    assert recorder.counters()["dropped"] == 0
    assert not recorder.warnings()


@pytest.mark.parametrize("rows, unsettled", [(-1, False), (True, False), (1.5, False), (1, 1)])
def test_invalid_loss_changes_nothing(recorder, rows, unsettled):
    with pytest.raises(ValueError):
        recorder.count_lost(rows, unsettled=unsettled)
    check_saved(recorder.finish(True), 0)


def test_uncertainty_warns_once_without_counting_a_loss(recorder):
    recorder.count_lost(0, unsettled=True)
    recorder.count_lost(0, unsettled=True)
    assert recorder.counters()["dropped"] == 0
    assert [w.text for w in recorder.warnings()] == [UNCERTAIN]
    recorder.checkpoint()
    check_saved(recorder.store.load(recorder.session.id), 0, UNCERTAIN)
    recorder.finish(True)
    before = recorder.warnings()
    recorder.count_lost(0, unsettled=True)
    assert recorder.warnings() == before


@pytest.fixture
def drive(tmp_path):
    store = SessionStore(tmp_path)
    boards = SimpleNamespace(start=lambda *_: {"ok": True}, status=lambda: {"ok": True},
                             stop=Mock(return_value={"ok": True}))
    watch = SimpleNamespace(start=lambda *_: {"ok": True}, stop=lambda: {"ok": True})
    services = dict(drive_store=store, boards=boards, alert_watch=watch)
    ctx = SimpleNamespace(service=services.get, health=None, load_settings=dict, hub=FieldHub())
    engine = service.build(ctx)
    session = engine.start({"sources": ["boards"]})
    engine._uploads.offer = Mock(side_effect=lambda store, saved, asked: saved)
    yield engine, session.id, boards.stop, store
    engine.close()


def test_known_loss_keeps_the_upload_offer(drive):
    engine, key, stop, store = drive
    stop.return_value = {"ok": True, "lost": 7}
    assert engine.stop(key, keep=True).state == "stopped"
    check_saved(store.load(key), 7, MISSING)
    engine._uploads.offer.assert_called_once()


def test_no_loss_keys_leave_the_recorder_alone(drive):
    engine, key, _, store = drive
    recorder = engine._active.recorder
    recorder.count_lost = Mock(wraps=recorder.count_lost)
    engine.stop(key, keep=True)
    recorder.count_lost.assert_not_called()
    check_saved(store.load(key), 0)


@pytest.mark.parametrize("keep", [True, False])
def test_unsettled_stop_keeps_the_recording(drive, keep):
    engine, key, stop, store = drive
    stop.return_value = {"ok": False, "lost": 2, "settling": True}
    with pytest.raises(RuntimeError, match=r"^boards did not stop\.$"):
        engine.stop(key, keep=keep, confirm_discard=True)
    saved = store.load(key)
    assert saved.state == "stopped"
    check_saved(saved, 2, MISSING, UNCERTAIN)
    engine._uploads.offer.assert_not_called()
