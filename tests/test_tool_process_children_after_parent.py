"""A tool that ended is told as one that ended, and what it left is still not waited for long."""

import os
import sys
import threading
import time

import pytest

from src.core import tool_process


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        self.now += 0.2
        return self.now


class _ParentDone:
    def poll(self):
        return 0


class _Tree:
    process = _ParentDone()
    output = 0

    def __init__(self):
        self.ended = False

    def gone(self):
        return False

    def end(self):
        self.ended = True
        return True


@pytest.mark.parametrize("case", ["brief", "late cancel", "stays", "stop all", "already gone"])
def test_after_exit_only_a_remaining_program_is_stopped(monkeypatch, case):
    tree = _Tree()
    seen = tool_process.Seen()
    cancelled = threading.Event()
    stop = threading.Event()
    elapsed = 0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        assert elapsed < 2
        if case == "late cancel":
            cancelled.set()
        if case == "stop all":
            stop.set()
        return stop.is_set()

    def gone():
        return case == "already gone" or (case in ("brief", "late cancel") and elapsed >= .04)

    monkeypatch.setattr(tree, "gone", gone)
    monkeypatch.setattr(tool_process, "bytes_from", lambda fd: b"")
    monkeypatch.setattr(tool_process.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(tool_process.time, "sleep", advance)
    monkeypatch.setattr(stop, "wait", advance)
    with tool_process.for_work(None if case == "brief" else stop):
        assert tool_process._pass_on(tree, pytest.fail, 5, cancelled=cancelled,
                                     seen=seen) == (None, True)
    assert seen.code == 0
    assert tree.ended == seen.stopped_child == (case in ("stays", "stop all"))
    if case == "already gone":
        assert elapsed == 0
    elif case == "stop all":
        assert stop.is_set() and elapsed <= tool_process._TICK
    elif case == "stays":
        assert 1.33 < elapsed < 2
    else:
        assert elapsed >= .04
        assert cancelled.is_set() == (case == "late cancel")


def test_a_work_stop_does_not_wait_out_the_open_pipe(monkeypatch):
    tree = _Tree()
    seen = tool_process.Seen()
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(tool_process, "bytes_from", lambda fd: b"" if tree.ended else None)
    monkeypatch.setattr(tool_process.time, "sleep", pytest.fail)
    with tool_process.for_work(stop):
        assert tool_process._pass_on(tree, pytest.fail, 5, seen=seen) == (
            tool_process.OUTPUT_HELD, True)
    assert tree.ended and seen.stopped_child


@pytest.mark.parametrize("kind", ["whole", "stop", "silence"])
def test_no_limit_of_the_tool_is_said_once_it_has_ended(monkeypatch, kind):
    clock = _Clock()
    tree = _Tree()
    monkeypatch.setattr(tool_process.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(tool_process.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(tool_process, "stop_asked", lambda: kind == "stop")
    monkeypatch.setattr(tool_process, "bytes_from", lambda output: b"" if tree.ended else None)
    cut, gone = tool_process._pass_on(tree, lambda line: None,
                                      silence=0.6 if kind == "silence" else 10,
                                      whole=0.6 if kind == "whole" else None)
    assert cut is tool_process.OUTPUT_HELD and gone and tree.ended
    assert clock.now < 2 + 2 * tool_process.LEFT_OPEN


@pytest.mark.parametrize("prints", [None, b"row\n"], ids=["silent", "printing"])
@pytest.mark.parametrize("counted", [True, False], ids=["Windows", "POSIX"])
def test_what_holds_the_output_of_a_tree_that_is_gone(monkeypatch, counted, prints):
    """On Windows, where the job counts all that a tool started, it is no part of the tool."""
    monkeypatch.setattr(tool_process, "_ALL_COUNTED", counted)
    monkeypatch.setattr(tool_process, "bytes_from", lambda output: prints)
    tree = object.__new__(tool_process.OwnedTree)
    tree.output = 0

    assert tree.left_open() is not counted
    assert tree.gone() is counted


def test_words_still_in_the_pipe_are_nothing_that_outlived_the_tool(monkeypatch):
    monkeypatch.setattr(tool_process, "_ALL_COUNTED", False)
    reads = [b"row\n", b"row\n", b""]
    monkeypatch.setattr(tool_process, "bytes_from", lambda output: reads.pop(0))
    tree = object.__new__(tool_process.OwnedTree)
    tree.output = 0

    assert not tree.left_open() and tree.gone()


#: Runs for as long as the file it is given is there.
_STAYS = """
import os, sys, time
until = time.monotonic() + 20
while os.path.exists(sys.argv[1]) and time.monotonic() < until:
    time.sleep(.02)
"""
#: A tool that leaves such a program behind, with its output, and ends.
_LEAVES = """
import subprocess, sys
subprocess.Popen([sys.executable, "-c", *sys.argv[1:]], stdout=sys.stdout, {how})
print("left it", end={end!r}, flush=True)
"""


def _leaving(lives, how="start_new_session=True", end="\n"):
    return tool_process.Command(
        [sys.executable, "-c", _LEAVES.format(how=how, end=end), _STAYS, str(lives)],
        tool_process.Touch.COMPUTER)


@pytest.fixture
def lives(tmp_path):
    """The file that keeps the program that was left running."""
    path = tmp_path / "lives"
    path.write_bytes(b"")
    yield path
    path.unlink(missing_ok=True)


def _gone_soon(tree):
    until = time.monotonic() + 10
    while not tree.gone() and time.monotonic() < until:
        time.sleep(.02)
    return tree.gone()


class _PageGone(Exception):
    """The page that shows the lines failed."""


def _page_that_fails(line):
    if line == "left it":
        raise _PageGone


class _NoTerminate:
    """The system's calls, but for the one that ends a job."""

    def __init__(self, calls):
        self._calls = calls

    def __getattr__(self, name):
        if name == "TerminateJobObject":
            return lambda job, code: 1
        return getattr(self._calls, name)


@pytest.fixture
def left(lives, monkeypatch):
    """Run a tool that leaves a program outside its tree, and give what was seen of it. On POSIX
    that program is in a session of its own. Nothing leaves a job on Windows, so there the tree is
    made to count its tool alone, as a process group does with such a program."""
    if os.name == "nt":
        monkeypatch.setattr(tool_process, "_ALL_COUNTED", False)
        monkeypatch.setattr(tool_process.OwnedTree, "_is_gone",
                            lambda tree: tree.process.poll() is not None)
        monkeypatch.setattr(tool_process, "_kernel32", _NoTerminate(tool_process._kernel32))
    held = []

    def run(page=lambda line: None, end="\n"):
        seen = tool_process.Seen()
        with tool_process.for_work(threading.Event(), held):
            try:
                tool_process.run(_leaving(lives, end=end), page, echo="$ tool", name="tool",
                                 silence=60, seen=seen)
            except _PageGone:
                pass
        assert held == ([] if seen.gone else [seen.left])
        return seen

    yield run
    lives.unlink(missing_ok=True)
    for tree in held:
        tree.close()


@pytest.mark.parametrize("page", [lambda line: None, _page_that_fails],
                         ids=["shown", "page failed"])
def test_a_tree_that_something_outlived_is_never_said_to_be_gone(left, lives, page):
    seen, told = left(page), []
    tree = seen.left
    tree.once_gone(lambda: told.append("gone"))
    assert not seen.gone and not tree.gone() and not tree.end()

    lives.unlink()
    time.sleep(.2)
    assert not tree.gone(), "the app cannot see what became of it"
    assert told == [], "the files of a write stay open, and its port stays busy"


def test_what_let_go_of_the_output_before_the_run_was_over_did_not_outlive_it(left, lives):
    """The page fails with the last words, once the program that was left has ended."""
    def page(line):
        if line == "left it":
            lives.unlink()
            time.sleep(1)
            raise _PageGone

    seen = left(page, end="")
    assert seen.gone and seen.left is None


@pytest.mark.skipif(os.name != "nt", reason="only Windows has jobs. On POSIX such a program is "
                                            "known by the output it holds")
def test_on_windows_a_program_that_detached_itself_is_still_counted(lives):
    detached = "creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP"
    tree = tool_process.OwnedTree(_leaving(lives, detached), None)
    try:
        tree.process.wait(20)
        assert not tree.gone()
        lives.unlink()
        assert _gone_soon(tree)
    finally:
        assert tree.end()
        tree.close()


@pytest.mark.skipif(os.name == "nt", reason="on Windows nothing leaves the job of its tool")
def test_on_posix_a_program_that_left_the_tools_session_is_not_said_to_have_ended(lives):
    lines = []

    code = tool_process.run(_leaving(lives), lines.append, echo="$ tool", name="tool", silence=60)

    assert code is tool_process.OUTPUT_HELD and lives.exists()
    assert lines[-1] == ("[ended] tool finished, but something it started kept its output open, so "
                         "the app asked it to end. " + tool_process.NOT_SEEN_GONE)


def test_child_continuously_printing_after_parent_is_bounded(monkeypatch):
    clock = _Clock()
    tree = _Tree()
    monkeypatch.setattr(tool_process.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(tool_process, "bytes_from",
                        lambda output: b"" if tree.ended else b"row\n")
    monkeypatch.setattr(tool_process, "stop_asked", lambda: False)
    cut, gone = tool_process._pass_on(tree, lambda line: None, silence=10, whole=10)
    assert cut is tool_process.OUTPUT_HELD and gone and tree.ended
