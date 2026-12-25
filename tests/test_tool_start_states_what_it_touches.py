"""A tool start states what it touches, and a start that writes a board carries the mark that
the work holding the board made for it. A mark from work that has ended, or one a start has
already spent, starts nothing. No tool runs and no port opens: every process the runner would
create is recorded and refused.
"""
from __future__ import annotations

import threading

import pytest

from src.core import flash_core, tool_process
from src.core.flash_engine import FlashEngine

PORT = "PORT-OF-A-TEST"
WORK = "0a1b2c3d"


@pytest.fixture
def started(monkeypatch):
    """Each process the runner would create, recorded and never created."""
    seen = []

    def popen(argv, *args, **kwargs):
        seen.append(list(argv))
        raise OSError("no process is created in this test")

    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)
    return seen


def a_start(command, said):
    return tool_process.run(command, said.append, echo="$ a-tool", name="a-tool", silence=1)


def test_a_mark_from_work_that_has_ended_starts_no_process(started):
    engine = FlashEngine()
    with engine._port_guard(PORT, "erase", WORK):
        mark = engine._writing()
    command, said = tool_process.Command(["a-tool", "--port", PORT], mark), []

    with pytest.raises(tool_process.StaleMark):
        a_start(command, said)
    with pytest.raises(tool_process.StaleMark):
        tool_process.capture(command, whole=1)
    with pytest.raises(tool_process.StaleMark):
        tool_process.OwnedTree(command, None)

    assert started == [] and said == [], "nothing is said and no process is created"


def test_writing_on_work_asked_to_stop_gives_no_mark_and_notes_nothing():
    engine = FlashEngine()

    with engine._port_guard(PORT, "erase", WORK):
        assert engine.cancel(PORT) == "asked"
        assert engine._writing() is None
        assert engine._busy_ports[PORT].writing is False


def test_work_that_holds_no_port_still_gets_a_mark():
    assert isinstance(FlashEngine()._writing(), tool_process.WriteMark)


def test_an_erase_without_a_mark_is_refused_before_any_process(started):
    with pytest.raises(TypeError):
        flash_core.erase(PORT, "esp32", print)

    assert started == []


def test_the_command_an_erase_hands_the_runner_carries_the_mark_writing_made(monkeypatch):
    engine, made, handed = FlashEngine(), [], []
    writing = engine._writing

    def noted(stoppable=True):
        made.append(writing(stoppable))
        return made[-1]

    def run_stream(command, on_line, **how):
        handed.append(command)
        return 0

    monkeypatch.setattr(engine, "_writing", noted)
    monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    assert engine.erase_outcome(PORT, chip="esp32", work_id=WORK).ok

    [command] = handed
    assert isinstance(command, tool_process.Command)
    assert command.touches is made[-1]
    assert isinstance(command.touches, tool_process.WriteMark)
    assert command.touches.label == f"erase on {PORT}"


def test_a_mark_made_by_hand_is_refused():
    with pytest.raises(TypeError):
        tool_process.WriteMark(object(), "erase on COM5", lambda: True)


@pytest.mark.parametrize("touches", [None, "computer", True, "the class of touches"])
def test_a_command_refuses_a_statement_that_is_neither_a_touch_nor_a_mark(touches):
    if touches == "the class of touches":
        touches = tool_process.Touch
    with pytest.raises(TypeError):
        tool_process.Command(["a-tool"], touches)


def test_a_slice_or_a_sum_of_a_command_is_a_plain_list():
    command = tool_process.Command(["a-tool", "--port", PORT], tool_process.Touch.READS_BOARD)

    assert command == ["a-tool", "--port", PORT]
    assert type(command[1:]) is list
    assert type(command + ["more"]) is list
    assert type(list(command)) is list


def test_a_mark_starts_one_process_and_a_second_start_with_it_starts_none(started):
    mark = tool_process._write_mark("erase on COM5", lambda: True)
    first, second = [], []

    assert a_start(tool_process.Command(["a-tool"], mark), first) == tool_process.NOT_STARTED
    with pytest.raises(tool_process.StaleMark):
        a_start(tool_process.Command(["a-tool"], mark), second)

    assert started == [["a-tool"]]
    assert second == []


def test_a_start_its_work_cancelled_before_the_process_leaves_the_mark_unspent(started):
    """The runner's refusal comes before the process, so the mark was not used by a tool."""
    mark = tool_process._write_mark("erase on COM5", lambda: True)
    asked = threading.Event()
    asked.set()

    with tool_process.for_work(asked):
        assert a_start(tool_process.Command(["a-tool"], mark), []) == tool_process.CANCELLED
    a_start(tool_process.Command(["a-tool"], mark), [])

    assert started == [["a-tool"]]


def test_a_statement_that_touches_no_board_starts_as_often_as_it_is_given(started):
    command = tool_process.Command(["a-tool", "--version"], tool_process.Touch.COMPUTER)

    a_start(command, [])
    a_start(command, [])

    assert started == [["a-tool", "--version"]] * 2


def test_a_plain_list_is_still_started_as_before(started):
    assert a_start(["a-tool"], []) == tool_process.NOT_STARTED
    assert started == [["a-tool"]]
