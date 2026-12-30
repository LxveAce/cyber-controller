from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import pytest

from src.core.alerts.drive_watch import DriveWatch
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from src.core.field.alert import Alert
from src.core.field.drive import DriveWarning
from src.core.field.hub import FieldHub
from src.core.field.source import SourceRef
from tests.test_drive_service import field as field


@pytest.fixture
def book():
    from src.core.alerts.notices import NoticeBook

    return NoticeBook()


@pytest.fixture
def watch(tmp_path):
    live = DriveWatch(FieldHub(), dict, tmp_path)
    live.start("trip")
    yield live
    live.stop()


def detection(i, **changes):
    return replace(Alert(uuid4().hex, 100 + i, "flock", "private", "high", ("private",),
                         "wifi", str(i), "private", "private", -70, 1, 100 + i, 100 + i,
                         (SourceRef("board", "private"),), None, 100, "new", "", "trip"), **changes)


def test_count_every_admission_and_revision(watch):
    rows = [detection(i, state="silenced" if i < 2 else "new") for i in range(125)]
    for row in rows:
        watch._admit(row)
    watch._flood_notice("flock", 230, None, "wifi", 30)
    snap = watch.notices({})
    assert len(snap.rows) == 100 and snap.current.evicted == 26
    assert snap.rows[-1].message == "Many at once · Flock camera"
    total, = snap.current.rows
    assert (total.notices, total.held, total.reports) == (125, 2, 125)
    watch._revise(rows[0], 300, -60)
    watch._revise(rows[-1], 310, -40, (*rows[-1].sources, SourceRef("board", "two")))
    watch.dismiss(rows[-1].id)
    snap = watch.notices({})
    assert snap.current.rows == (replace(total, reports=127),)
    current = snap.rows[-2]
    assert current.state == "dismissed" and current.sources == ("Board (2)",)
    assert (current.count, current.at, current.last, current.peak) == (2, 224, 310, -40)
    assert "private" not in repr(snap)


def test_recent_revisions_survive_older_activity(watch):
    rows = [detection(i) for i in range(250)]
    for row in rows:
        watch._admit(row)
    for i, row in enumerate([rows[-1], *rows[:150]]):
        watch._revise(row, 500 + i, -50)
    assert watch.feed().rows[-1]["count"] == 2
    assert watch.notices({}).rows[-1].count == 2


def test_atomic_reports(watch):
    together = Barrier(2, timeout=5)

    def produce():
        for i in range(80):
            together.wait()
            row = detection(i, count=2)
            watch._admit(row)
            watch._revise(row, 400, -30)

    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(produce)
        for _ in range(80):
            together.wait()
            snap = watch.notices({})
            assert sum(t.reports for t in snap.current.rows) == sum(n.count for n in snap.rows)
        worker.result()
    assert watch.notices({}).current.rows[0].reports == 240


def test_discard_keeps_last_tally(watch):
    watch._admit(detection(1))
    watch.stop()
    watch.settle("stopped")
    first = watch.notices({}).current
    assert first.phase == "ended" and first.ended >= first.started
    watch.start("next")
    assert watch.notices({}).previous == first
    watch._admit(detection(2))
    watch.stop()
    watch.settle("discarded")
    snap = watch.notices({})
    assert snap.previous == first and snap.current.phase == "discarded"
    assert not snap.current.rows and not snap.rows and watch.feed().rows
    watch.start("third")
    assert watch.notices({}).previous == first
    watch.stop()
    watch.settle("incomplete")
    watch.start("fourth")
    assert watch.notices({}).previous.phase == "incomplete"


@pytest.mark.parametrize("method", ["stop", "cancel", "watch_first", "broken"])
def test_service_ends_after_inputs(field, tmp_path, method):
    watch = DriveWatch(field.hub, dict, tmp_path, front=Front(field.service("drive_store"), None, ""))
    field.services["alert_watch"] = watch
    session = field.drive.start({"sources": ["hostradio"]})
    assert watch.notices({}).current.phase == "live"
    if method == "watch_first":
        watch.cancel_all()
        assert watch.notices({}).current.phase == "finishing"
    if method == "broken":
        field.services["hostradio"].stop = Mock(return_value={"ok": False})
        with pytest.raises(RuntimeError, match="hostradio did not stop"):
            field.drive.cancel_all()
    elif method == "stop":
        field.drive.stop(session.id, keep=True)
    else:
        field.drive.cancel_all()
    assert not field.drive.running()
    assert watch.notices({}).current.phase == "ended"


def test_ports_and_eviction(book):
    book.event("start_failed")
    book.board("secret", here=False)
    book.board("different", here=True)
    assert book.rows()[0][-1].state == "new"
    book.board("secret", here=True)
    assert book.rows()[0][-1].state == "cleared"
    assert "secret" not in repr(book.rows())
    for _ in range(63):
        book.event("start_failed")
    rows, lost = book.rows()
    assert len(rows) == 64 and lost == 1 and all(n.kind == "start_failed" for n in rows)


def test_one_open_stop_all(book):
    book.event("stop_all")
    book.event("stop_all")
    assert [n.state for n in book.rows()[0][-2:]] == ["ended", "new"]


def test_recorder_failure_and_recovery(book, tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    recorder = DriveRecorder(store, store.create("live", "drive"), None, {}, {}, notices=book)
    failed = Mock(side_effect=OSError("secret"))
    with monkeypatch.context() as patch:
        patch.setattr(store, "save", failed)
        recorder.checkpoint()
        row = book.rows()[0][0]
        assert row.kind == "save_failed" and row.state == "new"
        assert recorder.acknowledge_warning(row.id)
        same = book.rows()[0][0]
        assert same.id == row.id and same.state == "acknowledged"
    recorder.checkpoint()
    assert book.rows()[0][0].state == "cleared"
    with monkeypatch.context() as patch:
        patch.setattr(store, "save", failed)
        assert recorder.finish(True).state == "incomplete"
    DriveRecorder(store, store.create("live", "next"), None, {}, {}, notices=book).finish(True)
    last = [n for n in book.rows()[0] if n.kind == "save_failed"][-1]
    assert last.state == "new" and last.message == "The recording was not saved when it ended."


def test_restored_and_repeated_warning(book, tmp_path):
    store = SessionStore(tmp_path)
    session = replace(store.create("live", "drive"),
                      warnings=(DriveWarning("storage", "secret", 12, True, True),))
    recorder = DriveRecorder(store, session, None, {}, {}, notices=book)
    restored, = book.rows()[0]
    assert restored.state == "acknowledged" and restored.first == restored.at == 12
    assert restored.message == "Recording storage warning."
    recorder._warn("storage", "secret", lasting=True)
    assert [n.state for n in book.rows()[0]] == ["ended", "new"]
    recorder.finish(True)
    assert "secret" not in repr(book.rows())


def test_book_failure_cannot_break_stop_save_or_start(field, monkeypatch, caplog):
    from src.core.alerts.notices import tell

    field.notices = Mock()
    for method in ("event", "board", "warning"):
        getattr(field.notices, method).side_effect = RuntimeError("book")
    tell(field.notices, "board", "secret", here=False)
    session = field.drive.start({"sources": ["hostradio"]})
    assert field.drive.stop(session.id, keep=True).state == "stopped"
    field.notices.warning.assert_called()
    with monkeypatch.context() as patch:
        patch.setattr(DriveRecorder, "__init__", Mock(side_effect=OSError("disk")))
        with pytest.raises(OSError, match="disk"):
            field.drive.start({"sources": ["hostradio"]})
    field.notices.event.assert_called_once_with("start_failed")
    assert all(r.exc_info for r in caplog.records if "notice" in r.message.lower())
