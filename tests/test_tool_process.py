"""A tool the app runs, read without being held by it and ended with everything it started.

The tools here are plain Pythons, each with a short script of the test's own: they print,
start a child that sleeps, go silent or end. No esptool is started and no port is opened. A
child stands for what a tool starts and can hold a port with, as the second process of a
one-file build does with esptool.

Every run is made on a thread of its own, so that a run that hangs fails its test and not the
suite. Every process a tool says it started is ended when its test is over.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time

import psutil
import pytest

from src.core import flash_core, tool_process

#: What a child of a tool runs: it sleeps far longer than any test.
SLEEPS = "import time; time.sleep(120)"


def tool(script: str) -> list:
    return [sys.executable, "-c", script]


def starts_a_child(then: str = "", *, holding_the_output: bool = False) -> list:
    """A tool that starts a child that sleeps, says its own number and the child's, and then
    runs *then*. The child holds the tool's output open, or has none."""
    output = "sys.stdout" if holding_the_output else "subprocess.DEVNULL"
    return tool("import os, subprocess, sys, time\n"
                f"child = subprocess.Popen([sys.executable, '-c', {SLEEPS!r}], stdout={output})\n"
                "print('started', os.getpid(), child.pid, flush=True)\n" + then)


def running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def started(lines) -> list:
    """The numbers of the tool and its child, from the line in which the tool said them."""
    said = [line for line in lines if re.fullmatch(r"started \d+ \d+", line)]
    return [int(number) for number in said[0].split()[1:]] if said else []


@pytest.fixture
def bounded():
    """``bounded(call, within)`` calls *call* on a thread of its own and gives what it gave,
    or raises what it raised. A call that takes longer than *within* seconds fails the test.
    Every process a line handed to ``bounded.lines`` names is ended at the end of the test."""
    lines: list = []

    def call(function, within: float = 30.0):
        result: dict = {}

        def target():
            try:
                result["gave"] = function()
            except BaseException as exc:  # noqa: BLE001 - handed back to the test
                result["raised"] = exc

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join(within)
        assert not thread.is_alive(), f"the run was not over after {within} seconds"
        if "raised" in result:
            raise result["raised"]
        return result["gave"]

    call.lines = lines
    yield call
    for pid in started(lines):
        try:
            psutil.Process(pid).kill()
        except psutil.NoSuchProcess:
            pass


def test_a_tool_and_its_child_are_ended_when_what_reads_the_tool_fails(bounded):
    """What reads the lines can raise: a page that went away, a dialog that was closed. The
    tool was ended then, and the child it started went on and kept the port."""
    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            raise RuntimeError("the page went away")

    code = bounded(lambda: flash_core._run_stream(starts_a_child("time.sleep(120)"), on_line))

    assert code == -1 and bounded.lines[-1] == "[error] the page went away"
    assert [running(pid) for pid in started(bounded.lines)] == [False, False]


def test_a_tool_and_its_child_are_ended_on_an_interrupt(bounded):
    """An interrupt is no error of the reading, and is raised on, with the tool's tree ended."""
    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        bounded(lambda: flash_core._run_stream(starts_a_child("time.sleep(120)"), on_line))

    assert [running(pid) for pid in started(bounded.lines)] == [False, False]


def test_a_child_that_holds_the_output_open_does_not_hold_the_run(bounded):
    """The tool ended. A child it started inherited its output and sleeps. The run used to read
    until every holder of the output had closed it."""
    began = time.monotonic()

    code = bounded(lambda: flash_core._run_stream(
        starts_a_child(holding_the_output=True), bounded.lines.append), within=20)

    assert code == 0 and bounded.lines[-1] == "[exit 0]"
    assert time.monotonic() - began < tool_process.LEFT_OPEN + 5
    tool_pid, child = started(bounded.lines)
    assert not running(child), "what the tool left holding its output is ended"


def test_what_a_tool_left_holding_its_output_is_said_when_it_was_not_seen_to_end(
        bounded, monkeypatch):
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0.2)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)

    code = bounded(lambda: flash_core._run_stream(
        starts_a_child(holding_the_output=True), bounded.lines.append), within=20)

    assert code == 0
    assert bounded.lines[-2:] == [
        "[note] The app could not see the tool end, and it may still hold the port.", "[exit 0]"]


def test_a_program_that_is_no_program_was_not_started(tmp_path):
    """Windows refuses a file that is no program with an error of its own (193), and POSIX one
    with no leave to run it with another. Only a program that is not there was a start that
    failed: any other reason raised out of the runner, and the flash was said to have
    written what nobody knows."""
    text = tmp_path / "tool with a space.txt"
    text.write_text("no program", encoding="utf-8")
    lines: list = []

    code = flash_core._run_stream([str(text), "--port", "PORT-OF-A-TEST"], lines.append)

    assert code == tool_process.NOT_STARTED == 127
    assert len(lines) == 2 and lines[1].startswith("[error] ")


@pytest.mark.parametrize("error", [
    PermissionError(13, "Permission denied"), OSError(8, "Exec format error"),
    FileNotFoundError(2, "No such file or directory")], ids=["no leave", "no program", "not there"])
def test_every_reason_a_start_failed_for_is_a_start_that_failed(monkeypatch, error):
    def refused(*_args, **_options):
        raise error

    monkeypatch.setattr(subprocess, "Popen", refused)
    lines: list = []

    assert flash_core._run_stream(["/usr/bin/tool"], lines.append) == 127
    assert lines == ["$ /usr/bin/tool", f"[error] {error}"]


def test_a_line_a_tool_prints_reaches_the_app_while_the_tool_goes_on(bounded):
    """esptool 4.7 says that an erase begins with a plain ``print``, and Python holds such a
    line back while its output is a pipe. The app saw that an erase had begun only when it
    was over."""
    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line == "Erasing flash (this may take a while)...":
            raise RuntimeError("heard")

    script = "import time\nprint('Erasing flash (this may take a while)...')\ntime.sleep(120)"

    assert bounded(lambda: flash_core._run_stream(tool(script), on_line), within=20) == -1
    assert flash_core._tool_environment()["PYTHONUNBUFFERED"] == "1"
