"""The recorder names the runs that play and keeps the last ones that ended."""
from __future__ import annotations

import threading
import time

from src.core.macro_recorder import RUNS_KEPT, Macro, MacroRecorder, MacroStep, RunState
from tests.support.macro_runs import NO_BOARD


def _macro(name, *commands):
    return Macro(name=name, steps=[MacroStep(command=command) for command in commands])


def _play(recorder, name, port, *commands, send=lambda line: None, async_=False):
    return recorder.play(_macro(name, *commands), send, async_=async_, **{**NO_BOARD, "port": port})


def test_a_run_keeps_its_macro_its_board_its_start_and_its_steps(tmp_path):
    recorder = MacroRecorder(tmp_path)
    before = time.time()
    assert _play(recorder, "Scan", "COM7", "scanap", "stopscan")
    (run,) = recorder.runs()
    assert (run.name, run.port, run.total, run.state) == ("Scan", "COM7", 2, RunState.ENDED)
    assert before <= run.started <= time.time()
    assert run.outcome.ok and run.outcome.sent == (1, 2) and run.outcome.not_sent == ()


def test_the_runs_that_play_come_first_and_then_the_newest(tmp_path):
    recorder = MacroRecorder(tmp_path)
    _play(recorder, "First", "COM7", "a")
    _play(recorder, "Second", "COM8", "a")
    held, go = threading.Event(), threading.Event()

    def wait(line):
        held.set()
        assert go.wait(5)

    assert _play(recorder, "Now", "COM7", "a", send=wait, async_=True)
    assert held.wait(5)
    assert [run.name for run in recorder.runs()] == ["Now", "Second", "First"]
    assert recorder.runs()[0].state is RunState.PLAYING
    go.set()
    limit = time.monotonic() + 5
    while recorder.is_playing and time.monotonic() < limit:
        time.sleep(0.01)
    assert [run.name for run in recorder.runs()] == ["Now", "Second", "First"]
    assert recorder.runs()[0].state is RunState.ENDED


def test_only_the_last_runs_are_kept_whatever_their_board(tmp_path):
    recorder = MacroRecorder(tmp_path)
    for number in range(RUNS_KEPT + 3):
        _play(recorder, f"Run {number}", f"COM{number}", "a")
    assert [run.name for run in recorder.runs()] == [
        f"Run {number}" for number in range(RUNS_KEPT + 2, 2, -1)]


def test_a_macro_that_was_declined_is_no_run(tmp_path):
    recorder = MacroRecorder(tmp_path)
    assert not _play(recorder, "Asks", "COM7", "select -a {{INDEX}}")
    assert recorder.runs() == []
