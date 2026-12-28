"""Close decisions use stand-in work; no desktop or device is opened."""

import itertools
import threading

import pytest

from src.core.flash_engine import FlashEngine
from src.core.os_work import OSWorkService
from src.ui.web.server_lifecycle import (
    CloseWork,
    DesktopCloseHold,
    WorkTracker,
    close_work_facts,
    os_close_work,
    reviewed_writes,
    tracked_board_work,
)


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


def test_one_consequence_rule_covers_board_and_drive_phases():
    assert close_work_facts("erase", "writing") == (
        "The erase may still be running on the chip.", False)
    assert close_work_facts("erase", "unknown") == (
        "The erase may still be running on the chip.", False)
    assert close_work_facts("flash", "writing") == (
        "The board may be left without working firmware.", False)
    assert close_work_facts("backup", "reading") == (
        "This work can stop before writing to the board.", True)
    assert close_work_facts("OS image", "checking") == (
        "This work can stop before writing to the drive.", True)
    assert close_work_facts("OS image", "read-back") == (
        "The drive may be incomplete and need another write.", False)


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


def test_failed_fence_is_retried_before_a_later_close_is_allowed():
    calls = []

    def begin():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("fence did not stand")

    hold = DesktopCloseHold(lambda: (), begin)
    assert not hold.request().may_close
    assert hold.request().may_close
    assert calls == [True, True]


def test_tracked_board_work_changes_from_unknown_to_erase():
    tracker, engine = WorkTracker(), FlashEngine()
    release = tracker.reserve("erase on board A", must_finish=True,
                              kind="erase", target="board A", job="first")
    try:
        before_rows = tracked_board_work(tracker, engine)
        assert len(before_rows) == 1
        before, = before_rows
        assert (before.kind, before.target, before.phase, before.stoppable) == (
            "erase", "board A", "unknown", False)
        with engine._port_guard("board A", "erase", "first"):
            during, = tracked_board_work(tracker, engine)
            assert during.phase == "reading" and during.stoppable
            assert engine._writing()
            writing, = tracked_board_work(tracker, engine)
            assert writing.phase == "writing" and not writing.stoppable
            assert "erase" in writing.consequence
    finally:
        release()


def test_a_job_whose_last_event_is_pending_does_not_name_the_next_one_on_its_port():
    tracker, engine = WorkTracker(), FlashEngine()
    release = tracker.reserve("flash on board A", must_finish=True, kind="flash",
                              target="board A", job="first")
    try:
        with engine._port_guard("board A", "flash", "first"):
            assert engine._writing()
            row, = tracked_board_work(tracker, engine)
            first, = engine.close_work()
            assert (row.kind, row.phase, row.job) == ("flash", "writing", first["key"])
        with engine._port_guard("board A", "erase", "second"):
            assert engine._writing()
            second, = engine.close_work()
            assert second["key"] != first["key"]
            assert [(row.kind, row.phase, row.job)
                    for row in tracked_board_work(tracker, engine)] == [
                ("flash", "unknown", ""), ("erase", "writing", second["key"])]
        with engine._port_guard("board A", "backup"):
            backup, = engine.close_work()
            assert [(row.kind, row.phase, row.job)
                    for row in tracked_board_work(tracker, engine)] == [
                ("flash", "unknown", ""), ("backup", "reading", backup["key"])]
    finally:
        release()


class Holds:
    """An engine that answers with these holds and nothing else."""

    def __init__(self, *holds):
        self.holds = tuple({"port": "COM_A", "kind": kind, "id": work_id, "key": key,
                            "writing": writing, "over": False}
                           for key, kind, work_id, writing in holds)

    def close_work(self):
        return self.holds


def reservations_and_a_hold():
    jobs = list(itertools.product(("erase", "cyd-detect"), ("", "a", "b")))
    holds = [None, *itertools.product(("erase", "detect"), ("", "a", "b"), (True, False))]
    for count in range(3):
        for reserved in itertools.product(jobs, repeat=count):
            named = [job for _kind, job in reserved if job]
            if len(named) == len(set(named)):
                for hold in holds:
                    yield reserved, hold


def test_a_key_reaches_a_row_only_with_the_words_of_its_own_job():
    pairs, wrong = list(reservations_and_a_hold()), []
    assert len(pairs) == 455
    for reserved, hold in pairs:
        tracker = WorkTracker()
        for number, (kind, job) in enumerate(reserved):
            tracker.reserve(kind, must_finish=True, kind=kind, target="COM_A", job=job,
                            relation=f"relation {number}")
        rows = [[kind, "COM_A", f"relation {number}", "unknown", ""]
                for number, (kind, _job) in enumerate(reserved)]
        if hold is not None:
            kind, work_id, writing = hold
            own = next((row for row, (_kind, job) in zip(rows, reserved, strict=True)
                        if job and job == work_id), None)
            if own is None:
                own = [kind, "COM_A", "on", "", ""]
                rows.append(own)
            own[3:] = ["writing" if writing else "reading", "key"]
        shown = [[row.kind, row.target, row.relation, row.phase, row.job]
                 for row in tracked_board_work(
                     tracker, Holds(*[("key", *hold)] if hold else []))]
        if shown != rows:
            wrong.append((reserved, hold, shown))
    assert not wrong, f"{len(wrong)} of {len(pairs)}, the first: {wrong[0]}"


@pytest.mark.parametrize("first, second", [("one", "two"), ("two", "one")])
def test_two_holds_with_one_id_are_two_rows(first, second):
    tracker = WorkTracker()
    tracker.reserve("flash", must_finish=True, kind="flash", target="COM_A", job="a")
    engine = Holds((first, "flash", "a", True), (second, "backup", "a", False))
    assert [(row.kind, row.phase, row.job) for row in tracked_board_work(tracker, engine)] == [
        ("flash", "writing", first), ("backup", "reading", second)]


def test_only_a_job_shown_as_writing_is_a_reviewed_write():
    rows = [{"job": phase, "phase": phase} for phase in ("writing", "unknown", "reading", "stopped")]
    assert reviewed_writes(rows) == {"writing"}


def test_tracked_work_does_not_parse_its_display_label():
    tracker, engine = WorkTracker(), FlashEngine()
    release = tracker.reserve("flash with Sample on a desk", must_finish=True,
                              kind="flash", target="Sample on a desk", relation="with")
    try:
        row, = tracked_board_work(tracker, engine)
        assert (row.kind, row.target, row.phase) == (
            "flash", "Sample on a desk", "unknown")
        assert row.relation == "with"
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


def test_wait_choice_reports_release_without_a_second_close_request():
    active = [item()]
    waiting, release, closed = threading.Event(), threading.Event(), threading.Event()

    def wait():
        waiting.set()
        release.wait()
        active.clear()

    hold = DesktopCloseHold(lambda: tuple(active), lambda: None, wait=wait)
    hold.on_safe(closed.set)
    assert not hold.request().may_close
    assert not hold.close_when_safe().may_close
    try:
        assert waiting.wait(5)
        assert not closed.is_set()
    finally:
        release.set()
    assert closed.wait(5)
    assert hold.status().may_close


def test_wait_error_keeps_window_open_and_names_work():
    active = [item()]
    failed = threading.Event()

    def wait():
        raise TimeoutError("erase did not end")

    hold = DesktopCloseHold(lambda: tuple(active), lambda: None, wait=wait)
    hold.on_error(lambda: failed.set())
    assert not hold.request().may_close
    hold.close_when_safe()
    assert failed.wait(5)
    answer = hold.status()
    assert not answer.may_close and answer.work == tuple(active)
    assert "erase did not end" in answer.error


def test_stopped_checking_is_named_until_the_request_is_dismissed():
    stopped = ["External SSD"]
    hold = DesktopCloseHold(lambda: (), lambda: None,
                            before_request=lambda: stopped.pop(0) and ["External SSD"]
                            if stopped else [])
    first = hold.request()
    assert not first.may_close and first.requested
    assert [(work.phase, work.consequence) for work in first.work] == [
        ("stopped", "Nothing was written to this drive.")]
    assert hold.status().work == first.work
    hold.dismiss()
    assert not hold.status().requested
    assert hold.request().may_close


def test_second_close_after_a_bounded_error_can_finish():
    active = [item()]
    failed = threading.Event()
    hold = DesktopCloseHold(lambda: tuple(active), lambda: None,
                            wait=lambda: (_ for _ in ()).throw(TimeoutError("still erasing")))
    hold.on_error(failed.set)
    assert not hold.request().may_close
    hold.close_when_safe()
    assert failed.wait(5)
    assert not hold.status().may_close
    active.clear()
    assert hold.request().may_close


def test_bounded_wait_can_be_started_again_after_an_error():
    active = [item()]
    failed, waiting, release, closed = (threading.Event() for _ in range(4))
    calls = []

    def wait():
        calls.append(True)
        if len(calls) == 1:
            raise TimeoutError("still erasing")
        waiting.set()
        release.wait()
        active.clear()

    hold = DesktopCloseHold(lambda: tuple(active), lambda: None, wait=wait)
    hold.on_error(failed.set)
    hold.on_safe(closed.set)
    hold.request()
    hold.close_when_safe()
    assert failed.wait(5)
    assert hold.status().error == "still erasing"
    hold.close_when_safe()
    assert waiting.wait(5)
    assert hold.status().waiting
    release.set()
    assert closed.wait(5)
    assert len(calls) == 2


def test_explicit_close_asks_stop_and_reaches_teardown_once_with_held_port():
    row = CloseWork("erase", "board A", "unknown",
                    "The erase may still be running on the chip.", False)
    begun, stopped, teardown = [], [], []
    hold = DesktopCloseHold(lambda: (row,), lambda: begun.append(True),
                            stop_now=stopped.append)
    hold.on_safe(lambda: teardown.append(True))
    assert not hold.request().may_close
    reviewed = frozenset({"the erase"})
    assert hold.end_now(reviewed).may_close
    assert hold.request().may_close
    assert hold.end_now().may_close
    assert begun == [True]
    assert stopped == [reviewed]
    assert teardown == [True]


def test_engine_work_without_a_dispatch_reservation_still_holds_close():
    tracker, engine = WorkTracker(), FlashEngine()
    with engine._port_guard("board C", "restore"):
        assert engine._writing()
        running_rows = tracked_board_work(tracker, engine)
        assert len(running_rows) == 1
        running, = running_rows
        assert (running.kind, running.target, running.phase) == (
            "restore", "board C", "writing")
        try:
            engine.wait_for_close(0)
        except TimeoutError as exc:
            assert "board C" in str(exc)
        else:
            raise AssertionError("close wait missed an active board write")
    engine.wait_for_close(0)
