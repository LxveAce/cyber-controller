"""A board write the web app starts itself is reserved and marked in one step by the work
tracker, which is what the app's close reads. The mark is live until the reservation is let go
of, and it is good for the start of one tool. No tool runs: every process the runner would
create is recorded and refused.
"""
from __future__ import annotations

import pytest

from src.core import tool_process
from src.core.backends import adb_backend
from src.core.lifecycle import ScopeClosedError
from src.ui.web.server_lifecycle import TrackedWork, WorkTracker

INSTALLER = "C:/tools/rayhunter-installer.exe"
ORBIC = "the Orbic at 192.168.1.1"


@pytest.fixture
def started(monkeypatch):
    """Each process the runner would create, recorded and never created."""
    seen = []

    def popen(argv, *args, **kwargs):
        seen.append(list(argv))
        raise OSError("no process is created in this test")

    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)
    return seen


def a_start(mark, said):
    return tool_process.run(tool_process.Command(["a-tool"], mark), said.append,
                            echo="$ a-tool", name="a-tool", silence=1)


def test_a_reserved_write_gives_its_release_and_a_mark_and_is_work_that_must_finish():
    tracker = WorkTracker()

    release, mark = tracker.reserve_write("Rayhunter install", kind="Rayhunter install",
                                          target=ORBIC)

    assert isinstance(mark, tool_process.WriteMark)
    assert mark.label == f"Rayhunter install on {ORBIC}"
    assert tracker.snapshot() == (
        TrackedWork("Rayhunter install", True, "Rayhunter install", ORBIC, "on"),)
    release()
    assert tracker.snapshot() == ()


def test_a_mark_whose_reservation_was_let_go_of_starts_no_process(started):
    tracker = WorkTracker()
    release, mark = tracker.reserve_write("qFlipper erase", kind="erase",
                                          target="the Flipper over USB")
    release()
    said = []

    with pytest.raises(tool_process.StaleMark):
        a_start(mark, said)

    assert started == [] and said == []


def test_a_mark_the_first_start_spent_starts_nothing_more(started):
    release, mark = WorkTracker().reserve_write("qFlipper wipe", kind="qFlipper wipe",
                                                target="the Flipper over USB")
    try:
        a_start(mark, [])
        with pytest.raises(tool_process.StaleMark):
            a_start(mark, [])
    finally:
        release()

    assert len(started) == 1


def test_a_closing_tracker_refuses_the_write_and_makes_no_mark(monkeypatch):
    tracker, made = WorkTracker(), []
    monkeypatch.setattr(tool_process, "_write_mark",
                        lambda *args: made.append(args) or pytest.fail("a mark was made"))
    tracker.close(0)

    with pytest.raises(ScopeClosedError):
        tracker.reserve_write("Rayhunter install", kind="Rayhunter install", target=ORBIC)

    assert made == [] and tracker.snapshot() == ()


def test_a_reservation_of_work_that_writes_no_board_gives_no_mark():
    tracker = WorkTracker()

    release = tracker.reserve("qFlipper backup", must_finish=True, kind="qFlipper backup",
                              target="the Flipper over USB")

    assert callable(release) and not isinstance(release, tuple)
    release()


def test_the_orbic_installer_is_not_run_without_a_mark():
    with pytest.raises(TypeError):
        adb_backend.install_orbic_network("a-password-of-a-test", print,
                                          runner=lambda argv, on_line: 0)


def test_the_orbic_installer_with_a_stale_mark_starts_no_process(monkeypatch, started):
    monkeypatch.setattr(adb_backend, "find_installer", lambda: INSTALLER)
    release, mark = WorkTracker().reserve_write("Rayhunter install", kind="Rayhunter install",
                                                target=ORBIC)
    release()

    with pytest.raises(tool_process.StaleMark):
        adb_backend.install_orbic_network("a-password-of-a-test", print, mark=mark)

    assert started == []


def test_the_orbic_installer_hands_its_runner_a_command_with_the_mark(monkeypatch):
    monkeypatch.setattr(adb_backend, "find_installer", lambda: INSTALLER)
    tracker, handed = WorkTracker(), []
    release, mark = tracker.reserve_write("Rayhunter install", kind="Rayhunter install",
                                          target=ORBIC)

    try:
        adb_backend.install_orbic_network("a-password-of-a-test", print, mark=mark,
                                          runner=lambda argv, on_line: handed.append(argv) or 0)
    finally:
        release()

    (command,) = handed
    assert isinstance(command, tool_process.Command)
    assert command.touches is mark
    assert command[:2] == [INSTALLER, "orbic"]
