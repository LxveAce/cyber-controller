"""A tool that ended is told as one that ended, one that was refused as one that never started, and
no notice says that the app ended a tool which it did not see end."""
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from src.core import tool_process
from src.core.tool_process import Command, Touch

SLEEPS = "import time; time.sleep(60)"
HELD = "esptool finished, but something it started kept its output open"


def tool(script: str) -> Command:
    return Command([sys.executable, "-c", script], Touch.COMPUTER)


class Clock:
    """Time that only the test moves."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    @staticmethod
    def sleep(seconds: float) -> None:
        time.sleep(seconds)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    held = Clock()
    monkeypatch.setattr(tool_process, "time", held)
    return held


@pytest.fixture
def made(monkeypatch):
    """The processes that were started. None of them outlives its test."""
    processes, popen = [], subprocess.Popen

    def start(*args, **options):
        processes.append(popen(*args, **options))
        return processes[-1]

    monkeypatch.setattr(subprocess, "Popen", start)
    yield processes
    for process in processes:
        process.kill()
        process.wait()


@pytest.mark.parametrize("limit", ["whole", "silence", "stop"])
def test_a_tool_that_ended_while_the_page_was_slow_is_told_as_ended(clock, made, limit):
    stop, lines = threading.Event(), []

    def slow_page(line):
        lines.append(line)
        if line == "one":
            made[0].wait()
            if limit == "stop":
                stop.set()
            else:
                clock.now += 1000

    with tool_process.for_work(stop):
        code = tool_process.run(
            tool("import sys; print('one', flush=True); print('two'); sys.exit(3)"), slow_page,
            echo="$ tool", name="tool", silence=600, whole=600 if limit == "whole" else None)

    assert code == 3 and not isinstance(code, tool_process.Cut)
    assert lines == ["$ tool", "one", "two"]


def an_ended_tool(monkeypatch, *reads):
    """The tree of a tool that has ended and left *reads* in its pipe."""
    left = list(reads)
    monkeypatch.setattr(tool_process, "bytes_from", lambda output: left.pop(0))
    return SimpleNamespace(output=0, gone=lambda: True, end=lambda: True,
                           process=SimpleNamespace(poll=lambda: 0))


def test_a_slow_page_does_not_make_a_closed_output_one_that_is_held_open(monkeypatch, clock):
    lines = []

    def slow_page(line):
        lines.append(line)
        clock.now += 5 * tool_process.LEFT_OPEN

    cut, gone = tool_process._pass_on(
        an_ended_tool(monkeypatch, b"one\n", None, b"two\n", b""), slow_page, silence=600)

    assert (lines, cut, gone) == (["one", "two"], None, True)


def test_a_slow_computer_loses_nothing_of_what_an_ended_tool_left(monkeypatch, clock):
    """What is left in a pipe is all there is, so the time it takes to read shows nothing."""
    tree, read = an_ended_tool(monkeypatch, *[b"line\n"] * 10, b""), tool_process.bytes_from

    def slowly(output):
        clock.now += 0.5 * tool_process.LEFT_OPEN
        return read(output)

    monkeypatch.setattr(tool_process, "bytes_from", slowly)
    lines = []

    cut, _gone = tool_process._pass_on(tree, lines.append, silence=600)

    assert (lines, cut) == (["line"] * 10, None)


def test_a_line_that_ends_in_a_carriage_return_is_a_line_like_any_other(monkeypatch, clock):
    lines = []

    tool_process._pass_on(an_ended_tool(monkeypatch, b"Stop\r", b""), lines.append, silence=600)

    assert lines == ["Stop"]


@pytest.mark.parametrize("argument", ["a\0b", None], ids=["a zero byte", "no text"])
def test_an_argument_no_program_can_be_given_starts_no_tool(argument, made):
    lines, command = [], Command([sys.executable, argument], Touch.COMPUTER)

    code = tool_process.run(command, lines.append, echo="$ tool", name="tool", silence=600)

    assert code is tool_process.NOT_STARTED and made == []
    assert len(lines) == 2 and lines[1].startswith("[error] ") and lines[1] != "[error] "
    assert tool_process.capture(command, whole=60) == tool_process.CaptureResult(
        tool_process.NOT_STARTED, "", "", True)
    with pytest.raises(OSError):
        tool_process.OwnedTree(command, None)


@pytest.mark.parametrize("runs", ["run", "capture"])
def test_an_error_of_the_page_is_not_taken_for_a_tool_that_was_refused(made, runs):
    def full(*line):
        if not isinstance(line[0], tool_process.CommandEcho):
            raise OSError(28, "No space left on device")

    command = tool("print('ready', flush=True); " + SLEEPS)
    with pytest.raises(OSError, match="No space left"):
        if runs == "run":
            tool_process.run(command, full, echo="$ tool", name="tool", silence=600)
        else:
            tool_process.capture(command, whole=None, on_line=full)

    assert made[0].poll() is not None


def interrupted(call, made, at=None):
    """Make *call*, with an interrupt when the runner first comes to the line *at* after a process
    was started. Give the lines of the runner it came to by then."""
    met, before = [], len(made)

    def trace(frame, event, _arg):
        if frame.f_code.co_filename != tool_process.__file__:
            return None
        place = frame.f_code.co_name, frame.f_lineno
        if event == "line" and len(made) > before and place not in met:
            met.append(place)
            if place == at:
                sys.settrace(None)
                raise KeyboardInterrupt
        return trace

    previous = sys.gettrace()
    sys.settrace(trace)
    try:
        call()
    finally:
        sys.settrace(previous)
    return met


@pytest.mark.parametrize("runs", ["run", "capture"])
def test_an_interrupt_anywhere_from_the_start_to_the_end_leaves_no_tool_running(made, monkeypatch,
                                                                                runs):
    monkeypatch.setattr(tool_process, "TOOL_SILENCE", 0.05)
    command = tool(SLEEPS)

    def call():
        if runs == "run":
            assert tool_process.run(command, lambda line: None, echo="$ tool", name="tool",
                                    silence=0.05) is tool_process.SILENT
        else:
            assert tool_process.capture(command, whole=None).code is tool_process.SILENT

    places = interrupted(call, made)
    assert {name for name, _ in places} >= {"__init__", "_own", "_pass_on", "end", "close"}
    for place in places:
        with pytest.raises(KeyboardInterrupt):
            interrupted(call, made, place)
        assert made[-1].poll() is not None, place


@pytest.mark.parametrize("say, ended, asked", [
    (lambda say, gone: tool_process.ended_silent(say, "esptool", 300, gone=gone),
     "esptool printed nothing for 5 minutes, so the app ended it.",
     "esptool printed nothing for 5 minutes, so the app asked it to end."),
    (lambda say, gone: tool_process.ended_timed_out(say, "esptool", 60, gone=gone),
     "esptool ran for 1 minute, so the app ended it.",
     "esptool ran for 1 minute, so the app asked it to end."),
    (lambda say, gone: tool_process.ended_cancelled(say, "esptool", gone=gone),
     "The work was cancelled, so the app ended esptool.",
     "The work was cancelled, so the app asked esptool to end."),
    (lambda say, gone: tool_process.ended_output_held(say, "esptool", gone=gone),
     f"{HELD}, so the app ended it.", f"{HELD}, so the app asked it to end."),
], ids=["silent", "timed out", "cancelled", "output held"])
def test_a_tool_that_was_not_seen_to_end_is_only_said_to_have_been_asked(say, ended, asked):
    lines = []

    say(lines.append, True)
    say(lines.append, False)
    with tool_process.off_the_port():
        say(lines.append, False)

    assert lines == [f"[ended] {ended}", f"[ended] {asked} {tool_process.NOT_SEEN_GONE}",
                     f"[ended] {asked} {tool_process.NOT_SEEN_END}"]


def test_a_tree_that_was_let_go_of_is_only_gone_where_it_was_seen_to_be(made):
    ended, left = (tool_process.OwnedTree(tool(SLEEPS), None) for _ in range(2))
    assert ended.end()
    ended.close()
    left.close()

    assert ended.gone() and ended.end()
    assert not left.gone() and not left.end()


@pytest.mark.skipif(os.name == "nt", reason="only on POSIX does a tool run before the app holds it")
def test_on_posix_a_tool_that_ran_is_not_told_as_one_that_was_refused(made, monkeypatch):
    def refused(output, blocking):
        raise OSError(9, "Bad file descriptor")

    monkeypatch.setattr(tool_process.os, "set_blocking", refused)

    with pytest.raises(OSError, match="Bad file descriptor"):
        tool_process.run(tool(SLEEPS), lambda line: None, echo="$ tool", name="tool", silence=600)

    assert made[0].poll() is not None
