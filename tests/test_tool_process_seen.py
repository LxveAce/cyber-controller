"""What a run saw reaches the caller that judges it, whatever the page does, and what is shown
stays as it was."""
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from src.core import tool_process
from src.core.tool_process import Command, RawLine, Seen, Touch

SLEEPS = "import time; time.sleep(60)"


def tool(script: str, *more: str) -> Command:
    return Command([sys.executable, "-c", script, *more], Touch.COMPUTER)


def run(command, on_line=lambda line: None, **given):
    """The answer of the run and what it saw."""
    seen = Seen()
    given = {"echo": "$ tool", "name": "tool", "silence": 60, **given}
    return tool_process.run(command, on_line, seen=seen, **given), seen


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


@pytest.mark.parametrize("printed, lines", [
    (b"Ready\nStop\n", [("Ready", True), ("Stop", True)]),
    (b"Ready\nStop", [("Ready", True), ("Stop", False)]),
    (b"Ready\r\nStop\r", [("Ready", True), ("Stop", True)]),
    (b"\n\nStop\n", [("", True), ("", True), ("Stop", True)]),
    (b"St\xffop\nStop\n", [("St\N{REPLACEMENT CHARACTER}op", False), ("Stop", True)]),
    (b"Stop \xc3", [("Stop \N{REPLACEMENT CHARACTER}", False)]),
    ("Stop\n".encode("utf-16-le"), [("S\0t\0o\0p\0", False), ("\0", False)]),
    (b"", []),
], ids=["whole", "no line end", "carriage returns", "empty lines", "a byte that is no letter",
        "a letter cut in two", "another encoding", "nothing"])
def test_each_line_says_whether_it_came_whole(printed, lines):
    shown = []

    code, seen = run(tool(f"import os; os.write(1, {printed!r})"), shown.append)

    assert (code, seen.lines) == (0, [RawLine(*line) for line in lines])
    assert shown[1:] == [text for text, _ in lines]
    assert seen.all_read


def test_the_page_gets_names_and_the_judge_what_was_printed(tmp_path):
    path = str(tmp_path / "Ready")
    shown = []

    _code, seen = run(tool("import sys; print(sys.argv[1])", path), shown.append)

    assert shown[1:] == ["Ready"]
    assert seen.lines == [RawLine(path, True)]
    assert "Ready" not in repr(seen), "a log that is handed the record shows no path"


def test_a_run_that_nobody_judges_says_what_it_said():
    said, seen_too = [], []
    command = tool("print('one'); print('two', end='')")

    tool_process.run(command, said.append, echo="$ tool", name="tool", silence=60)
    run(command, seen_too.append)

    assert said == seen_too == ["$ tool", "one", "two"]


def test_what_was_seen_of_a_tool_that_was_not_started(tmp_path):
    code, seen = run(Command([str(tmp_path / "missing")], Touch.COMPUTER))

    assert code is seen.code is tool_process.NOT_STARTED
    assert (seen.started, seen.gone, seen.lines, seen.left) == (False, True, [], None)


@pytest.mark.parametrize("at", ["before the echo", "at the echo"])
def test_what_was_seen_of_work_that_was_stopped_first(at):
    stop = threading.Event()
    if at == "before the echo":
        stop.set()

    with tool_process.for_work(stop):
        code, seen = run(tool(SLEEPS), lambda line: stop.set())

    assert code is seen.code is tool_process.CANCELLED
    assert (seen.started, seen.gone) == (False, True)


def test_what_was_seen_of_a_tool_the_app_ended():
    code, seen = run(tool("print('Ready', flush=True); " + SLEEPS), silence=1)

    assert code is seen.code is tool_process.SILENT
    assert (seen.started, seen.gone, seen.all_read, seen.left) == (True, True, True, None)
    assert seen.lines == [RawLine("Ready", True)]


def page_gone(at: str):
    def on_line(line):
        if line.startswith(at):
            raise RuntimeError("The page is gone.")
    return on_line


def test_a_page_that_fails_while_the_tool_runs_leaves_what_was_read_by_then(made):
    seen = Seen()
    script = "import os; os.write(1, b'Ready\\nWriting\\n'); " + SLEEPS

    with pytest.raises(RuntimeError, match="The page is gone"):
        tool_process.run(tool(script), page_gone("Ready"), echo="$ tool", name="tool", silence=60,
                         seen=seen)

    assert (seen.started, seen.gone, seen.code, seen.all_read) == (True, True, None, False)
    assert seen.lines == [RawLine("Ready", True), RawLine("Writing", True)]
    assert made[0].poll() is not None


@pytest.mark.parametrize("printed, silence, at, code", [
    (b"Ready\nDone", 60, "Done", 3), (b"", 0.2, "[ended]", tool_process.SILENT)],
    ids=["the last line", "the notice"])
def test_a_page_that_fails_once_the_run_is_over_changes_nothing_of_it(printed, silence, at, code):
    seen = Seen()
    script = f"import os, time; os.write(1, {printed!r}); time.sleep({1000 * (silence < 1)}); " \
             "os._exit(3)"

    with pytest.raises(RuntimeError, match="The page is gone"):
        tool_process.run(tool(script), page_gone(at), echo="$ tool", name="tool", silence=silence,
                         seen=seen)

    assert (seen.code, seen.gone, seen.all_read) == (code, True, True)
    assert type(seen.code) is type(code)


def test_a_page_that_fails_at_the_echo_started_nothing(made):
    seen = Seen()

    with pytest.raises(RuntimeError):
        tool_process.run(tool(SLEEPS), page_gone("$ tool"), echo="$ tool", name="tool", silence=60,
                         seen=seen)

    assert (seen.started, seen.gone, seen.code, made) == (False, True, None, [])


def test_a_tool_that_is_not_seen_gone_is_left_with_what_it_printed_so_far(made, monkeypatch):
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process.OwnedTree, "_is_gone", lambda tree: False)
    held, stop, done = [], threading.Event(), []

    with tool_process.for_work(stop, held):
        code, seen = run(tool("print('Ready', flush=True); " + SLEEPS),
                         lambda line: line == "Ready" and stop.set())

    assert code is seen.code is tool_process.CANCELLED
    assert (seen.started, seen.gone, seen.all_read) == (True, False, True)
    assert seen.lines == [RawLine("Ready", True)]
    assert held == [seen.left]
    seen.left.once_gone(lambda: done.append("files"))
    assert not seen.left.gone() and done == []
    monkeypatch.undo()
    made[0].wait()
    while not seen.left.gone():
        time.sleep(0.01)
    assert done == ["files"]
    assert seen.left.gone() and done == ["files"], "it is done once"
    seen.left.once_gone(lambda: done.append("late"))
    assert done == ["files", "late"]
    seen.left.close()


def test_a_tool_that_goes_on_printing_was_not_read_to_its_end(monkeypatch):
    clock = SimpleNamespace(now=0.0, sleep=lambda seconds: None)
    clock.monotonic = lambda: clock.now
    stop, seen = threading.Event(), Seen()
    stop.set()

    def bytes_from(output):
        clock.now += 0.25
        return b"Ready\n"

    monkeypatch.setattr(tool_process, "time", clock)
    monkeypatch.setattr(tool_process, "bytes_from", bytes_from)
    printing = SimpleNamespace(output=0, gone=lambda: False, end=lambda: False,
                               process=SimpleNamespace(poll=lambda: None))

    with tool_process.for_work(stop):
        cut = tool_process._pass_on(printing, lambda line: None, silence=60, seen=seen)

    assert cut == (tool_process.CANCELLED, False)
    assert (seen.all_read, len(seen.lines)) == (False, 4)


@pytest.mark.skipif(os.name == "nt", reason="on Windows the tool has not run by then")
def test_on_posix_a_tool_the_app_could_not_take_hold_of_was_started(made, monkeypatch):
    def interrupted(output, blocking):
        raise KeyboardInterrupt

    monkeypatch.setattr(tool_process.os, "set_blocking", interrupted)
    seen = Seen()

    with pytest.raises(KeyboardInterrupt):
        tool_process.run(tool(SLEEPS), lambda line: None, echo="$ tool", name="tool", silence=60,
                         seen=seen)

    assert (seen.started, seen.gone) == (True, True)
    assert made[0].poll() is not None
