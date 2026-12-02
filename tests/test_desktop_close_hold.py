"""Close decisions use stand-in work; no desktop or device is opened."""

from src.core.flash_engine import FlashEngine
from src.core.os_work import OSWorkService
from src.ui.web.server_lifecycle import (CloseWork, DesktopCloseHold, WorkTracker,
                                         os_close_work, tracked_board_work)


def item(kind="erase", phase="writing", target="board A"):
    return CloseWork(kind, target, phase, "The erase may still be running on the chip.",
                     phase != "writing")


def test_one_answer_names_simultaneous_dangerous_work():
    active = [item(), CloseWork("OS image", "External SSD", "read-back",
                               "The drive may be incomplete and need another write.", False)]
    begun = []
    hold = DesktopCloseHold(lambda: tuple(active), lambda: begun.append(True))
    answer = hold.request()
    assert answer.may_close is False
    assert [(work.kind, work.target, work.phase) for work in answer.work] == [
        ("erase", "board A", "writing"), ("OS image", "External SSD", "read-back")]
    assert begun == []


def test_safe_close_fences_before_answering_and_only_once():
    begun = []
    hold = DesktopCloseHold(lambda: (), lambda: begun.append(True))
    assert hold.request().may_close is True
    assert hold.request().may_close is True
    assert begun == [True]


def test_wait_choice_fences_and_releases_after_work_ends():
    active = [item()]
    begun = []
    hold = DesktopCloseHold(lambda: tuple(active), lambda: begun.append(True))
    assert not hold.request().may_close
    assert not hold.close_when_safe().may_close
    assert begun == [True]
    active.clear()
    assert hold.status().may_close
    assert begun == [True]


def test_failed_fence_keeps_window_held_with_error():
    def fail():
        raise RuntimeError("stop failed")

    hold = DesktopCloseHold(lambda: (), fail)
    answer = hold.request()
    assert not answer.may_close
    assert "stop failed" in answer.error


def test_tracked_board_work_changes_from_preparation_to_erase():
    tracker, engine = WorkTracker(), FlashEngine()
    release = tracker.reserve("erase on board A", must_finish=True)
    try:
        before, = tracked_board_work(tracker, engine)
        assert (before.kind, before.target, before.phase, before.stoppable) == (
            "erase", "board A", "preparing", True)
        with engine._port_guard("board A", "erase"):
            during, = tracked_board_work(tracker, engine)
            assert during.phase == "reading" and during.stoppable
            assert engine._writing()
            writing, = tracked_board_work(tracker, engine)
            assert writing.phase == "writing" and not writing.stoppable
            assert "erase" in writing.consequence
    finally:
        release()


def test_os_close_work_names_checking_and_read_back(tmp_path):
    from src.core.os_work import _Job

    class Scratch:
        def cleanup(self):
            pass

    work = OSWorkService(lambda _event: None, scratch_root=tmp_path)
    job = _Job("id", "owner", {"name": "External SSD", "size": 4096,
                                "identity": "disk"}, "unused", Scratch())
    work._jobs[job.work_id] = job
    job.phase = "checking"
    checking, = os_close_work(work)
    assert (checking.target, checking.phase, checking.stoppable) == (
        "External SSD", "checking", True)
    job.phase = "read-back"
    reading, = os_close_work(work)
    assert reading.phase == "read-back" and not reading.stoppable
    assert "incomplete" in reading.consequence
