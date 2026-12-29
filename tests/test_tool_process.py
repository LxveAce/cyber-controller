"""Short Python scripts stand in for tools and their children. A child can keep a port or output
pipe open after its parent exits. Each run has a thread and a controlled clock so a hung tool
fails only its own test. The test cleans up every reported process. No esptool runs or ports
open.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import psutil
import pytest

from src.core import flash_core, tool_process
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import get_protocol

#: How long a tool or its child sleeps here, far longer than ``bounded`` lets a run take: a run
#: that waited for one fails its test.
LONG = 600
#: What a child of a tool runs.
SLEEPS = f"import time; time.sleep({LONG})"
#: The name the runner calls a tool that is a Python.
PYTHON = os.path.basename(sys.executable)
PORT = "PORT-OF-A-TEST"


@pytest.mark.parametrize("line", [
    "$ esptool write_flash", "[exit 0]", "[ended] esptool ran for 2 minutes, so the app ended it.",
    "Hash of data verified.", "[100%] done", "[error] rtltool timed out",
])
@pytest.mark.parametrize("place", ["first", "middle", "last"])
def test_a_name_that_prints_a_tool_line_does_not_change_board_state(line, place):
    conn = SerialConnection(PORT)
    conn._set_state(ConnectionState.CONNECTED)
    device = Device(port=PORT, firmware="lxveos", connected=True)

    class Pool:
        def add(self, _target):
            pass

    ingest = TargetIngestor(Pool(), devices=SimpleNamespace(get_device=lambda _port: device))
    ingest.attach(conn, get_protocol("lxveos"))
    shown = []
    conn.on_line(shown.append)
    rows = {"first": [line, "AP: neighbor"],
            "middle": ["AP: neighbor", line, "AP: another"],
            "last": ["AP: neighbor", line]}[place]
    data = ("\n".join([f"AP: {line}", *rows]) + "\n").encode()

    class Wire:
        is_open = True

        @property
        def in_waiting(self):
            return len(data)

        def read(self, _size):
            nonlocal data
            if data:
                chunk, data = data, b""
                return chunk
            conn._stop_event.set()
            return b""

    conn._serial = Wire()
    conn._reader_loop()
    assert f"AP: {line}" in shown and line in shown
    assert ingest.prints_from_air(PORT) == ()
    assert device.arm_state == ""




def test_command_echo_keeps_its_origin_after_paths_are_shortened():
    lines = []
    code = tool_process.run(
        [sys.executable, "-c", "print('Hash of data verified.')"], lines.append,
        echo="Wrote 7 bytes at 0x1000 in 0.1 seconds.", name=PYTHON, silence=HANG)
    assert code == 0
    assert isinstance(lines[0], tool_process.CommandEcho)
    regions = flash_core.WrittenRegions()
    for line in lines:
        regions.line(line)
    assert (regions.count, regions.verified) == (0, False)


def tool(script: str) -> list:
    return [sys.executable, "-c", script]


def starts_a_child(then: str = "", *, holding_the_output: bool = False) -> list:
    """Report both process IDs before continuing. The sleeping child can inherit the output pipe."""
    output = "sys.stdout" if holding_the_output else "subprocess.DEVNULL"
    return tool("import os, subprocess, sys, time\n"
                f"child = subprocess.Popen([sys.executable, '-c', {SLEEPS!r}], stdout={output})\n"
                "print('started', os.getpid(), child.pid, flush=True)\n" + then)


#: How long a process the app ended may take to be gone before it is taken to have stayed. A
#: guard against a hang, not a measure: no assertion reads whether it passed.
HANG = 120


def running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def still_running(pids) -> list:
    """Wait for the OS before checking liveness because termination can take effect
    asynchronously.
    """
    pids = list(pids)
    for pid in pids:
        try:
            psutil.Process(pid).wait(HANG)
        except (psutil.NoSuchProcess, psutil.TimeoutExpired):
            pass
    return [running(pid) for pid in pids]


def left_running(mark: str) -> list:
    """Look for marked processes after the runner's own wait. Another wait would hide a surviving
    process until the test times out.
    """
    found = []
    for process in psutil.Process().children(recursive=True):
        try:
            if mark in " ".join(process.cmdline()) and running(process.pid):
                found.append(process)
        except psutil.Error:
            pass
    return found


def started(lines) -> list:
    """Parse the tool and child IDs from their output."""
    said = [line for line in lines if re.fullmatch(r"started \d+ \d+", line)]
    return [int(number) for number in said[0].split()[1:]] if said else []


class Clock:
    """Time advances only when the test moves the clock."""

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
def cut_after(monkeypatch, clock):
    """Freeze time through startup. After the matching line, the next empty read advances the
    clock beyond the silence limit.
    """
    read = tool_process.bytes_from

    def after(pattern: str) -> None:
        heard = bytearray()

        def bytes_from(output):
            chunk = read(output)
            if chunk:
                heard.extend(chunk)
            elif chunk is None and re.search(pattern, heard.decode("utf-8", "replace")
                                             .replace("\r\n", "\n")):
                clock.now += tool_process.TOOL_SILENCE
            return chunk

        monkeypatch.setattr(tool_process, "bytes_from", bytes_from)

    return after


@pytest.fixture
def bounded():
    """Run the call on a thread and propagate its result or exception. The deadline catches
    hangs. Teardown ends every process reported through bounded.lines.
    """
    lines: list = []

    def call(function, within: float = HANG):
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
    """If a page or dialog closes, its callback may raise while a child still holds the port."""
    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            raise RuntimeError("the page went away")

    code = bounded(lambda: flash_core._run_stream(starts_a_child(SLEEPS), on_line))

    assert code == -1 and bounded.lines[-1] == "[error] the page went away"
    assert still_running(started(bounded.lines)) == [False, False]


def test_a_tool_and_its_child_are_ended_on_an_interrupt(bounded):
    """Propagate interrupts after ending the process tree."""
    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        bounded(lambda: flash_core._run_stream(starts_a_child(SLEEPS), on_line))

    assert still_running(started(bounded.lines)) == [False, False]


def test_a_child_that_holds_the_output_open_does_not_hold_the_run(bounded):
    """A sleeping child can inherit the output pipe. Waiting for EOF would outlast the test."""
    code = bounded(lambda: flash_core._run_stream(
        starts_a_child(holding_the_output=True), bounded.lines.append))

    assert code is tool_process.OUTPUT_HELD
    assert "kept its output open" in bounded.lines[-1]
    tool_pid, child = started(bounded.lines)
    assert still_running([child]) == [False], "what the tool left holding its output is ended"


def test_what_a_tool_left_holding_its_output_is_said_when_it_was_not_seen_to_end(
        bounded, monkeypatch):
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0.2)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)

    code = bounded(lambda: flash_core._run_stream(
        starts_a_child(holding_the_output=True), bounded.lines.append))

    assert code is tool_process.OUTPUT_HELD
    assert tool_process.NOT_SEEN_GONE in bounded.lines[-1]


def test_a_program_that_is_no_program_was_not_started(tmp_path):
    """Windows reports error 193 for an invalid executable. POSIX can deny execution. Both are
    startup failures, so no write could have begun.
    """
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
    assert lines == ["$ tool", f"[error] {error}"]


def test_a_line_a_tool_prints_reaches_the_app_while_the_tool_goes_on(bounded):
    """Python can buffer esptool 4.7's erase notice in a pipe until the erase is over."""
    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line == "Erasing flash (this may take a while)...":
            raise RuntimeError("heard")

    script = "print('Erasing flash (this may take a while)...')\n" + SLEEPS

    assert bounded(lambda: flash_core._run_stream(tool(script), on_line)) == -1
    assert flash_core._tool_environment()["PYTHONUNBUFFERED"] == "1"


def test_a_last_line_with_no_line_end_is_passed_on():
    """esptool ends a run with a line of its own, and a tool can end with no line end."""
    lines: list = []

    assert flash_core._run_stream(tool("import sys; sys.stdout.write('Hard resetting...')"),
                                  lines.append) == 0
    assert lines[1:] == ["Hard resetting...", "[exit 0]"]


def test_a_tool_whose_output_closed_as_it_ended_is_not_waited_for(bounded, clock):
    """A closed pipe needs no grace period. With the clock frozen, such a wait would never end."""
    assert bounded(lambda: flash_core._run_stream(tool("print('done')"),
                                                  bounded.lines.append)) == 0


windows_only = pytest.mark.skipif(os.name != "nt", reason="the job is Windows'")


@windows_only
def test_a_windows_tool_is_assigned_before_it_is_resumed(monkeypatch):
    order = []
    start = subprocess.Popen
    assign = tool_process._job_holding
    resume_original = getattr(tool_process, "_resume_process", None)

    def popen(*args, **kwargs):
        order.append(("start", kwargs.get("creationflags", 0)))
        return start(*args, **kwargs)

    def holding(pid):
        order.append(("assign", pid))
        return assign(pid)

    def resume(process):
        order.append(("resume", process.pid))
        return resume_original(process) if resume_original is not None else None

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(tool_process, "_job_holding", holding)
    monkeypatch.setattr(tool_process, "_resume_process", resume, raising=False)
    lines = []
    assert tool_process.run(tool("print('ready')"), lines.append, echo="$ tool",
                            name="tool", silence=HANG) == 0
    assert [step[0] for step in order] == ["start", "assign", "resume"]
    assert order[0][1] & 0x4
    assert "ready" in lines


@windows_only
def test_failed_windows_admission_reports_no_tool_output(monkeypatch):
    def refused(pid):
        raise OSError(8, "job refused")

    monkeypatch.setattr(tool_process, "_job_holding", refused)
    lines = []
    code = tool_process.run(tool("print('ready')"), lines.append, echo="$ tool",
                            name="tool", silence=HANG)
    assert code is tool_process.NOT_STARTED
    assert "ready" not in lines


@windows_only
def test_failed_windows_resume_reaps_the_suspended_tool(monkeypatch):
    monkeypatch.setattr(tool_process._ntdll, "NtResumeProcess", lambda handle: 8)
    lines = []
    code = tool_process.run(tool("print('ready')"), lines.append, echo="$ tool",
                            name="tool", silence=HANG)
    assert code is tool_process.NOT_STARTED
    assert "ready" not in lines


@windows_only
def test_delayed_windows_admission_contains_the_first_child_on_cancel(monkeypatch):
    entered, release, stop = threading.Event(), threading.Event(), threading.Event()
    job_holding = tool_process._job_holding
    start = subprocess.Popen
    pid, flags = [], []

    def popen(*args, **kwargs):
        flags.append(kwargs.get("creationflags", 0))
        return start(*args, **kwargs)

    def delayed(process_pid):
        pid.append(process_pid)
        entered.set()
        assert release.wait(HANG)
        return job_holding(process_pid)

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(tool_process, "_job_holding", delayed)
    lines, result = [], {}

    def record(line):
        lines.append(line)
        if line.startswith("started "):
            stop.set()

    def work():
        with tool_process.for_work(stop):
            result["code"] = tool_process.run(starts_a_child(SLEEPS), record,
                                              echo="$ tool", name=PYTHON, silence=HANG)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        assert entered.wait(HANG)
        assert flags[0] & 0x4
        assert psutil.Process(pid[0]).children() == []
    finally:
        release.set()
        thread.join(HANG)
    assert not thread.is_alive()
    assert result["code"] is tool_process.CANCELLED
    assert still_running(started(lines)) == [False, False]


@windows_only
@pytest.mark.parametrize("fails", ["CreateJobObjectW", "AssignProcessToJobObject"])
def test_a_tool_the_app_could_not_put_in_a_job_is_ended_and_was_not_started(bounded, monkeypatch,
                                                                           fails):
    """A process outside the job can outlive its children or leave them running."""
    import ctypes

    def refused(*_args):
        ctypes.set_last_error(8)
        return 0

    monkeypatch.setattr(tool_process._kernel32, fails, refused)
    monkeypatch.setattr(tool_process, "TOOL_SILENCE", 1.0)
    held = "a tool the app could not hold"

    code = bounded(lambda: flash_core._run_stream(tool(f"# {held}\n" + SLEEPS),
                                                  bounded.lines.append))

    assert code is tool_process.NOT_STARTED
    assert bounded.lines[1].startswith("[error] [WinError 8] ")
    assert left_running(held) == [], "it is not left running"


def test_a_tool_an_interrupt_kept_from_being_held_is_ended_and_the_interrupt_raised_on(
        bounded, monkeypatch):
    """An interrupt before job assignment can leave a tool outside the app's control."""
    held = "a tool an interrupt kept from being held"
    other = subprocess.Popen(tool(f"# {held}\n" + SLEEPS), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    launched = []
    popen = subprocess.Popen

    def start(argv, **options):
        process = popen(argv, **options)
        owned = psutil.Process(process.pid)
        launched.append((process, owned, owned.create_time()))
        return process

    monkeypatch.setattr(tool_process, "subprocess", SimpleNamespace(
        Popen=start, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE,
        STDOUT=subprocess.STDOUT))

    def interrupted(output, blocking):
        raise KeyboardInterrupt

    monkeypatch.setattr(tool_process.os, "set_blocking", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            bounded(lambda: flash_core._run_stream(tool(f"# {held}\n" + SLEEPS),
                                                   bounded.lines.append))
        assert other.poll() is None
        assert len(launched) == 1
        process, owned, created = launched[0]
        assert owned.create_time() == created
        assert process.returncode is not None
        try:
            owned.wait(timeout=HANG)
        except psutil.NoSuchProcess:
            pass
    finally:
        if other.poll() is None:
            other.kill()
        other.wait(timeout=HANG)
        for process, _, _ in launched:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=HANG)


@windows_only
def test_an_interrupt_as_a_tool_is_put_in_its_job_leaves_no_handle_open(bounded, monkeypatch):
    """An interrupt during assignment must close both job and process handles."""
    kernel32, opened, closed = tool_process._kernel32, [], []
    create, open_process, close = (kernel32.CreateJobObjectW, kernel32.OpenProcess,
                                   kernel32.CloseHandle)

    def created(*args):
        opened.append(create(*args))
        return opened[-1]

    def process_opened(*args):
        opened.append(open_process(*args))
        return opened[-1]

    def interrupted(*args):
        raise KeyboardInterrupt

    def closing(handle):
        closed.append(handle)
        return close(handle)

    monkeypatch.setattr(kernel32, "CreateJobObjectW", created)
    monkeypatch.setattr(kernel32, "OpenProcess", process_opened)
    monkeypatch.setattr(kernel32, "AssignProcessToJobObject", interrupted)
    monkeypatch.setattr(kernel32, "CloseHandle", closing)
    held = "a tool an interrupt met as it was put in its job"
    try:
        with pytest.raises(KeyboardInterrupt):
            bounded(lambda: flash_core._run_stream(tool(f"# {held}\n" + SLEEPS),
                                                   bounded.lines.append))
        assert len(opened) == 2 and [handle in closed for handle in opened] == [True, True]
        assert left_running(held) == [], "it is not left running"
    finally:
        for process in left_running(held):
            process.kill()


@windows_only
def test_a_tree_the_job_could_not_be_asked_about_is_not_taken_for_gone(bounded, monkeypatch):
    """A failed job query gives no evidence that the job is empty. A child could still be
    running.
    """
    monkeypatch.setattr(tool_process._kernel32, "QueryInformationJobObject", lambda *args: 0)
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)

    code = bounded(lambda: flash_core._run_stream(starts_a_child(), bounded.lines.append))

    assert code is tool_process.OUTPUT_HELD
    assert tool_process.NOT_SEEN_GONE in bounded.lines[-1]
    tool_pid, child = started(bounded.lines)

    def wait_for_the_child() -> None:
        # The child may end between being asked about and being waited for.
        try:
            psutil.Process(child).wait()
        except psutil.NoSuchProcess:
            pass

    bounded(wait_for_the_child)


def the_page_went_away(line: str) -> None:
    """What reads the lines of a tool that prints "done" fails on that line."""
    if line == "done":
        raise RuntimeError("the page went away")


def refuse_to_take_a_tool_into_a_job(monkeypatch) -> None:
    import ctypes

    def refused(*_args):
        ctypes.set_last_error(8)
        return 0

    monkeypatch.setattr(tool_process._kernel32, "AssignProcessToJobObject", refused)


#: How a run ends: what is done to it first, what reads its lines, and what it answers.
ENDS = {
    "it ended": (lambda monkeypatch: None, lambda line: None, 0),
    "the job did not take it": (refuse_to_take_a_tool_into_a_job, lambda line: None, 127),
    "what read it raised": (lambda monkeypatch: None, the_page_went_away, -1),
}
by_how_it_ends = pytest.mark.parametrize("how", [
    "it ended", pytest.param("the job did not take it", marks=windows_only),
    "what read it raised"])


@windows_only
@by_how_it_ends
def test_a_run_leaves_no_handle_of_the_system_open(monkeypatch, how):
    first, on_line, answer = ENDS[how]
    first(monkeypatch)

    def run():
        assert flash_core._run_stream(tool("print('done')"), on_line) == answer

    run()
    before = psutil.Process().num_handles()
    for _ in range(10):
        run()

    assert psutil.Process().num_handles() - before < 5, "a job or a pipe of each run is left"


@by_how_it_ends
def test_a_run_closes_the_pipe_it_read_the_tool_from(monkeypatch, how):
    """Python warns when it has to close an abandoned file."""
    import gc
    import warnings

    first, on_line, answer = ENDS[how]
    first(monkeypatch)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always", ResourceWarning)
        assert flash_core._run_stream(tool("print('done')"), on_line) == answer
        gc.collect()

    assert [str(warning.message) for warning in seen
            if issubclass(warning.category, ResourceWarning)] == []


def test_a_tool_is_given_no_input(bounded, monkeypatch):
    """Inheriting the app's input can leave a tool waiting indefinitely."""
    handed = []
    start = subprocess.Popen

    def popen(*args, **options):
        handed.append(options.get("stdin"))
        return start(*args, **options)

    monkeypatch.setattr(subprocess, "Popen", popen)

    assert bounded(lambda: flash_core._run_stream(
        tool("import sys; print(repr(sys.stdin.read()))"), bounded.lines.append)) == 0
    assert bounded.lines[1] == "''" and handed == [subprocess.DEVNULL]


def test_a_tool_that_prints_nothing_is_ended_with_its_child_at_the_limit(bounded, cut_after):
    """A hung tool can hold the port indefinitely."""
    cut_after(r"started \d+ \d+\n")

    code = bounded(lambda: flash_core._run_stream(starts_a_child(SLEEPS),
                                                  bounded.lines.append))

    assert code is tool_process.SILENT and code == -1
    assert bounded.lines[-1] == (
        f"[ended] {PYTHON} printed nothing for 10 minutes, so the app ended it.")
    assert still_running(started(bounded.lines)) == [False, False]


def passed_on(monkeypatch, *reads):
    """Scripted reads use None for no data and empty bytes for EOF. Each chunk advances the clock
    by nine tenths of the silence limit. The tool runs until the last read.
    """
    clock = Clock()
    left = list(reads)

    def bytes_from(output):
        chunk = left.pop(0)
        if chunk:
            clock.now += 0.9 * tool_process.TOOL_SILENCE
        return chunk

    monkeypatch.setattr(tool_process, "time", clock)
    monkeypatch.setattr(tool_process, "bytes_from", bytes_from)
    tool_now = SimpleNamespace(output=None, gone=lambda: not left, end=lambda: True,
                               process=SimpleNamespace(poll=lambda: None if left else 0))
    lines: list = []
    cut, _gone = tool_process._pass_on(tool_now, lines.append, tool_process.TOOL_SILENCE)
    return lines, cut


def test_bytes_with_no_line_end_are_no_silence(monkeypatch):
    """esptool writes dots and backspaces without line endings. A whole timeout can pass between
    lines even while bytes keep arriving.
    """
    lines, cut = passed_on(monkeypatch, *[b".", None] * 3, b" connected\n", b"")

    assert (lines, cut) == (["... connected"], None)


def test_a_tool_that_keeps_printing_reaches_its_whole_run_limit(monkeypatch):
    clock = Clock()
    chunks = [b"row\n"] * 6
    monkeypatch.setattr(tool_process, "time", clock)

    def read(_output):
        chunk = chunks.pop(0) if chunks else b""
        if chunk:
            clock.now += 0.9
        return chunk

    monkeypatch.setattr(tool_process, "bytes_from", read)
    tree = SimpleNamespace(output=None, gone=lambda: True, end=lambda: True,
                           process=SimpleNamespace(poll=lambda: None if chunks else 0))
    lines = []
    cut, gone = tool_process._pass_on(tree, lines.append, silence=2, whole=2)
    assert (cut, gone) == (tool_process.TIMED_OUT, True)
    assert len(lines) >= 3 and all(line == "row" for line in lines)


def test_a_printing_tool_and_its_child_end_at_the_whole_run_limit(bounded, monkeypatch, clock):
    def on_line(line):
        bounded.lines.append(line)
        if line == "row":
            clock.now += 1

    code = bounded(lambda: tool_process.run(
        starts_a_child("for _ in range(1000000): print('row', flush=True)"), on_line,
        echo="$ tool", name=PYTHON, silence=10, whole=3))
    assert code is tool_process.TIMED_OUT
    assert len([line for line in bounded.lines if line == "row"]) >= 3
    assert still_running(started(bounded.lines)) == [False, False]


def test_a_byte_that_is_no_letter_is_one_mark_and_the_run_goes_on():
    lines: list = []

    assert flash_core._run_stream(tool(r"import sys; sys.stdout.buffer.write(b'\xff\n')"),
                                  lines.append) == 0
    assert lines[1:] == ["\N{REPLACEMENT CHARACTER}", "[exit 0]"]


def test_a_letter_that_two_reads_cut_in_two_is_whole_in_its_line(monkeypatch):
    """esptool 5 prints the path of each file it writes, and a path can hold any letter."""
    assert passed_on(monkeypatch, b"to 'caf\xc3", None, b"\xa9.bin'\n", b"") == (
        ["to 'café.bin'"], None)


def test_a_letter_the_tool_never_finished_is_one_mark_at_the_end(monkeypatch):
    assert passed_on(monkeypatch, b"done \xc3", b"") == (
        ["done \N{REPLACEMENT CHARACTER}"], None)


def test_a_tool_ended_for_its_silence_is_not_read_for_what_its_words_would_mean(
        bounded, cut_after):
    """Windows can return 1 for a terminated process. That code alone proves neither success nor
    whether the board entered download mode.
    """
    fatal = "A fatal error occurred: Failed to connect to ESP32: No serial data received."
    cut_after("can not exit the download mode over USB.\n")
    script = (f"print({fatal!r})\n"
              "print('esptool.py can not exit the download mode over USB.')\n" + SLEEPS)

    code = bounded(lambda: flash_core._run_stream(tool(script), bounded.lines.append))

    assert code is tool_process.SILENT
    assert fatal in bounded.lines and bounded.lines[-1].startswith("[ended] ")
    assert not [line for line in bounded.lines if line.startswith(("[exit", "[note]", "[hint]"))]


def test_a_tree_that_was_not_seen_to_end_is_said_with_its_silence(bounded, monkeypatch):
    monkeypatch.setattr(tool_process, "TOOL_SILENCE", 0.5)
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0.2)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)

    code = bounded(lambda: flash_core._run_stream(starts_a_child(SLEEPS),
                                                  bounded.lines.append))

    assert code is tool_process.SILENT
    assert bounded.lines[-1] == (
        f"[ended] {PYTHON} printed nothing for 0.5 seconds, so the app asked it to end. The app "
        "could not see the tool end, and it may still hold the port.")


@pytest.mark.parametrize("argv, name, silence", [
    (flash_core.esptool_argv("--port", PORT, "flash_id"), "esptool", 300),
    ([sys.executable, "--_run-esptool", "--port", PORT, "flash_id"], "esptool", 300),
    (["/usr/bin/dfu-util", "-D", "fw.dfu"], "/usr/bin/dfu-util", 600),
    (["C:/tools/qFlipper-cli.exe", "update"], "C:/tools/qFlipper-cli.exe", 600),
    ([sys.executable, "-m", "pip", "--version"], sys.executable, 600),
], ids=["esptool", "the esptool of a packaged build", "dfu-util", "qFlipper-cli",
        "another module"])
def test_esptool_has_five_minutes_and_any_other_tool_ten(monkeypatch, argv, name, silence):
    asked = []

    def run(argv, on_line, *, echo, name, silence, env=None):
        asked.append((name, silence))
        return 0

    monkeypatch.setattr(tool_process, "run", run)

    assert flash_core._run_stream(argv, lambda line: None) == 0
    assert asked == [(name, silence)]


@pytest.mark.parametrize("argv, warned", [
    (flash_core.esptool_argv("--port", PORT, "flash_id"), True),
    ([sys.executable, "--_run-esptool", "--port", PORT, "flash_id"], True),
    (["/usr/bin/dfu-util", "-D", "fw.dfu"], False)],
    ids=["esptool", "the esptool of a packaged build", "another tool"])
def test_an_esptool_out_of_range_is_said_before_it_runs(monkeypatch, argv, warned):
    monkeypatch.setattr(flash_core, "_ESPTOOL_VERSION_WARNED", False)
    monkeypatch.setattr(flash_core, "esptool_version", lambda: "6.0.0")
    monkeypatch.setattr(tool_process, "run", lambda argv, on_line, **how: 0)
    lines: list = []

    flash_core._run_stream(argv, lines.append)

    assert [line.startswith("[warn] esptool 6.0.0 is unsupported") for line in lines] == (
        [True, False] if warned else [False])


def test_esptool_is_let_be_silent_longer_than_it_waits_for_any_step():
    """esptool gives up on a step after 240 s at most, and says so. A run that is silent
    longer is held by something else."""
    from esptool.loader import MAX_TIMEOUT

    assert tool_process.ESPTOOL_SILENCE > MAX_TIMEOUT == 240
    assert tool_process.silent_said("esptool", tool_process.ESPTOOL_SILENCE) == (
        "esptool printed nothing for 5 minutes, so the app ended it.")
    assert tool_process.silent_said("dfu-util", tool_process.TOOL_SILENCE) == (
        "dfu-util printed nothing for 10 minutes, so the app ended it.")


@pytest.mark.parametrize("seconds, said", [
    (300, "5 minutes"), (600, "10 minutes"), (60, "1 minute"), (90, "90 seconds"),
    (30, "30 seconds"), (1, "1 second"), (0.5, "0.5 seconds"), (0, "0 seconds")])
def test_a_limit_is_said_as_a_person_says_it(seconds, said):
    assert tool_process._how_long(seconds) == said


def test_a_stand_in_cuts_a_run_the_way_the_runner_does():
    lines: list = []

    assert tool_process.ended_silent(lines.append, "esptool", 300) is tool_process.SILENT
    assert lines == ["[ended] esptool printed nothing for 5 minutes, so the app ended it."]


def for_work(stop: threading.Event, call):
    """Run the call on the worker thread whose stop flag cancellation sets."""
    def made():
        with tool_process.for_work(stop):
            return call()

    return made


def test_a_tool_and_its_child_are_ended_at_the_next_look_once_the_work_is_cancelled(bounded,
                                                                                    cut_after):
    """A silent tool gives the reader no callbacks. Cancellation must reach the runner before the
    silence timeout.
    """
    cut_after(r"started \d+ \d+\n")
    stop = threading.Event()

    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            stop.set()

    code = bounded(for_work(stop, lambda: flash_core._run_stream(starts_a_child(SLEEPS),
                                                                 on_line)))

    assert code is tool_process.CANCELLED and code == -2
    assert bounded.lines[-1] == f"[ended] The work was cancelled, so the app ended {PYTHON}."
    assert still_running(started(bounded.lines)) == [False, False]


def test_a_tool_that_prints_without_a_pause_is_ended_too(bounded):
    """Continuous output can keep the pipe readable. Check for cancellation even when reads never
    come up empty.
    """
    stop = threading.Event()

    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            stop.set()

    prints = "for _ in range(100000): print('Writing at 0x00010000... (3 %)', flush=True)"
    code = bounded(for_work(stop, lambda: flash_core._run_stream(starts_a_child(prints),
                                                                 on_line)))

    assert code is tool_process.CANCELLED
    assert still_running(started(bounded.lines)) == [False, False]


def test_a_run_for_work_that_was_cancelled_before_it_starts_starts_no_tool(bounded, monkeypatch):
    stop, started_here, start = threading.Event(), [], subprocess.Popen
    stop.set()

    def popen(*args, **options):
        started_here.append(args)
        return start(*args, **options)

    monkeypatch.setattr(subprocess, "Popen", popen)

    code = bounded(for_work(stop, lambda: flash_core._run_stream(tool(SLEEPS),
                                                                 bounded.lines.append)))

    assert code is tool_process.CANCELLED and started_here == []
    assert bounded.lines == [
        f"[cancelled] The work was cancelled, so the app did not start {PYTHON}."]


def test_a_tool_that_ended_by_itself_is_not_taken_for_one_the_app_ended(monkeypatch):
    """A stop after exit must still drain the last lines. The app didn't terminate the tool."""
    stop, reads = threading.Event(), [b"done\n", b""]
    stop.set()
    monkeypatch.setattr(tool_process, "time", Clock())
    monkeypatch.setattr(tool_process, "bytes_from", lambda output: reads.pop(0))
    ended = SimpleNamespace(output=None, gone=lambda: True, process=SimpleNamespace(poll=lambda: 0))
    lines: list = []

    with tool_process.for_work(stop):
        cut, _gone = tool_process._pass_on(ended, lines.append, tool_process.TOOL_SILENCE)

    assert (lines, cut) == (["done"], None)


def test_a_line_in_the_pipe_when_the_cancel_is_seen_is_passed_on(monkeypatch):
    """Drain pending output on cancellation or an erase already in progress may appear never to
    have started.
    """
    stop = threading.Event()
    stop.set()

    with tool_process.for_work(stop):
        lines, cut = passed_on(monkeypatch, b"Erasing flash (this may take a while)...\n", None)

    assert (lines, cut) == (["Erasing flash (this may take a while)..."], tool_process.CANCELLED)


def test_a_tool_the_app_could_not_see_end_is_read_for_a_moment_at_most(monkeypatch):
    """A tool whose exit is unconfirmed may keep printing. Read for at most LEFT_OPEN seconds."""
    clock, reads = Clock(), []

    def bytes_from(output):
        reads.append(clock.now)
        assert len(reads) < 100, "the pipe of a tool the app ended is read without end"
        clock.now += 0.25
        return b"Writing at 0x00001000... (3 %)\n"

    monkeypatch.setattr(tool_process, "time", clock)
    monkeypatch.setattr(tool_process, "bytes_from", bytes_from)
    stop = threading.Event()
    stop.set()
    printing = SimpleNamespace(output=None, gone=lambda: False, end=lambda: False,
                               process=SimpleNamespace(poll=lambda: None))
    lines: list = []

    with tool_process.for_work(stop):
        cut, gone = tool_process._pass_on(printing, lines.append, tool_process.TOOL_SILENCE)

    assert (cut, gone, len(lines)) == (tool_process.CANCELLED, False, tool_process.LEFT_OPEN / 0.25)


@pytest.mark.parametrize("cut", ["cancelled", "silent"])
def test_what_a_tool_printed_before_the_app_ended_it_is_read_to_its_last_line(
        bounded, monkeypatch, clock, cut):
    """A write notice may still be buffered after cancellation or timeout. Missing it could turn
    an interrupted write into a false report that nothing was written.
    """
    stop, read, held = threading.Event(), tool_process.bytes_from, []
    writing = "Writing at 0x00001000... (3 %)"

    def bytes_from(output):
        if held:
            return held.pop()
        chunk = read(output)
        if chunk and writing.encode() in chunk and not stop.is_set() and not clock.now:
            # Printed, and not read before the app ends the tool.
            held.append(chunk)
            if cut == "cancelled":
                stop.set()
            else:
                clock.now += tool_process.TOOL_SILENCE
            return None
        return chunk

    monkeypatch.setattr(tool_process, "bytes_from", bytes_from)

    code = bounded(for_work(stop, lambda: flash_core._run_stream(
        starts_a_child(f"print({writing!r}, flush=True)\n" + SLEEPS), bounded.lines.append)))

    ended = {"cancelled": f"[ended] The work was cancelled, so the app ended {PYTHON}.",
             "silent": f"[ended] {PYTHON} printed nothing for 10 minutes, so the app ended it."}
    assert code is {"cancelled": tool_process.CANCELLED, "silent": tool_process.SILENT}[cut]
    assert bounded.lines[-2:] == [writing, ended[cut]]


def test_a_cancelled_tool_that_was_not_seen_to_end_is_said_to_hold_the_port_maybe(
        bounded, monkeypatch, cut_after):
    cut_after(r"started \d+ \d+\n")
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    stop = threading.Event()

    def on_line(line: str) -> None:
        bounded.lines.append(line)
        if line.startswith("started "):
            stop.set()

    code = bounded(for_work(stop, lambda: flash_core._run_stream(starts_a_child(SLEEPS),
                                                                 on_line)))

    assert code is tool_process.CANCELLED
    assert bounded.lines[-1] == (
        f"[ended] The work was cancelled, so the app asked {PYTHON} to end. The app could not see "
        "the tool end, and it may still hold the port.")


def test_a_run_for_work_that_is_not_cancelled_ends_as_before(bounded):
    code = bounded(for_work(threading.Event(), lambda: flash_core._run_stream(
        tool("print('done')"), bounded.lines.append)))

    assert code == 0 and code is not tool_process.CANCELLED
    assert bounded.lines[1:] == ["done", "[exit 0]"]


def test_a_tool_that_ended_with_minus_two_by_itself_was_not_cancelled(monkeypatch):
    """On Linux and macOS an interrupt ends a tool with -2, the number of a cancelled run."""
    monkeypatch.setattr(tool_process, "run", lambda argv, on_line, **how: -2)
    lines: list = []

    code = flash_core._run_stream(["/usr/bin/tool"], lines.append)

    assert code == -2 and code is not tool_process.CANCELLED
    assert lines == ["[exit -2]"]


def test_a_stand_in_cuts_a_cancelled_run_the_way_the_runner_does():
    lines: list = []

    assert tool_process.ended_cancelled(lines.append, "esptool") is tool_process.CANCELLED
    assert tool_process.ended_cancelled(lines.append, "esptool", gone=False) is (
        tool_process.CANCELLED)
    assert tool_process.not_started_cancelled(lines.append, "esptool") is tool_process.CANCELLED
    assert lines == [
        "[ended] The work was cancelled, so the app ended esptool.",
        "[ended] The work was cancelled, so the app asked esptool to end. The app could not see "
        "the tool end, and it may still hold the port.",
        "[cancelled] The work was cancelled, so the app did not start esptool."]


def test_a_tool_that_never_takes_the_port_leaves_nothing_with_the_work(bounded, monkeypatch):
    """An offline file conversion can't hold a port. Only tools outside that block can leave the
    port in doubt.
    """
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    held: list = []

    def runs():
        with tool_process.for_work(threading.Event(), held):
            with tool_process.off_the_port():
                made = flash_core._run_stream(tool("print('made')"), bounded.lines.append)
            written = flash_core._run_stream(tool("print('written')"), bounded.lines.append)
        return made, written

    try:
        assert bounded(runs) == (0, 0)
        assert [tree.process.args[-1] for tree in held] == ["print('written')"]
    finally:
        for tree in held:
            tree.close()
    assert [line for line in bounded.lines if line.startswith("[note]")] == [
        "[note] The app could not see the tool end.",
        "[note] The app could not see the tool end, and it may still hold the port."]


def test_a_tool_that_never_takes_the_port_is_stopped_with_its_work(bounded):
    stop = threading.Event()
    stop.set()

    def runs():
        with tool_process.for_work(stop, []), tool_process.off_the_port():
            return flash_core._run_stream(tool(SLEEPS), bounded.lines.append)

    assert bounded(runs) is tool_process.CANCELLED
    assert bounded.lines == [
        f"[cancelled] The work was cancelled, so the app did not start {PYTHON}."]


def test_a_tool_off_the_port_that_the_app_ended_is_not_said_to_hold_the_port():
    lines: list = []

    with tool_process.off_the_port():
        tool_process.ended_cancelled(lines.append, "nrfutil", gone=False)
        tool_process.ended_silent(lines.append, "nrfutil", 600, gone=False)
    tool_process.ended_cancelled(lines.append, "nrfutil", gone=False)

    assert lines == [
        "[ended] The work was cancelled, so the app asked nrfutil to end. The app could not see "
        "the tool end.",
        "[ended] nrfutil printed nothing for 10 minutes, so the app asked it to end. The app could "
        "not see the tool end.",
        "[ended] The work was cancelled, so the app asked nrfutil to end. The app could not see "
        "the tool end, and it may still hold the port."]


PASSWORD = "s3cr3t-pw"


@pytest.fixture
def client(monkeypatch, tmp_path):
    """The real app, signed in, and its CSRF token."""
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.security.web_auth import new_csrf_token
    from src.ui.web.app import create_app

    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        session["csrf"] = new_csrf_token()
        client.csrf = session["csrf"]
    return client


def test_a_flipper_operation_that_hangs_ends_the_request_with_its_answer(bounded, client,
                                                                         monkeypatch, cut_after):
    """qFlipper-cli waits for a Flipper with no limit of its own, and the request with it."""
    from src.core import qflipper_tool

    cut_after("Waiting for devices...\n")
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(sys.executable, None, "PATH"))
    monkeypatch.setattr(qflipper_tool, "build_erase_argv",
                        lambda cli: [cli, "-c", "print('Waiting for devices...'); " + SLEEPS])

    answer = bounded(lambda: client.post("/api/qflipper/control", headers={
        "X-CSRF-Token": client.csrf}, json={"op": "erase", "confirm": True}))

    body = answer.get_json()
    assert answer.status_code == 200
    assert (body["ok"], body["op"], body["rc"]) == (False, "erase", -1)
    assert body["log"][1:] == [
        "Waiting for devices...", f"[ended] {PYTHON} printed nothing for 10 minutes, so the app "
        "ended it.",
        f"[error] {flash_core.tool_ended(tool_process.SILENT, sys.executable).message}"]


@pytest.mark.parametrize("code,gone", [
    (0, True), (0, False), (tool_process.CANCELLED, True),
    (tool_process.TIMED_OUT, True),
])
def test_qflipper_control_uses_its_owned_tree_outcome(client, monkeypatch, code, gone):
    from src.core import flash_core, qflipper_tool

    cli = "qflipper-cli-stand-in"
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(cli, None, "PATH"))
    monkeypatch.setattr(qflipper_tool, "build_erase_argv", lambda chosen: [chosen, "erase"])

    class Tree:
        def gone(self):
            return gone

    tree = Tree()

    def run(argv, on_line, **_kwargs):
        assert argv == [cli, "erase"]
        if not tree.gone():
            on_line(tool_process.RunnerNotice(f"[note] {tool_process.NOT_SEEN_GONE}"))
        return code

    monkeypatch.setattr(tool_process, "run", run)
    answer = client.post("/api/qflipper/control", headers={"X-CSRF-Token": client.csrf},
                         json={"op": "erase", "confirm": True})
    body = answer.get_json()
    expected = flash_core.tool_ended(code, cli, seen_gone=gone)
    assert answer.status_code == 200
    assert body["ok"] is expected.ok
    assert (body["op"], body["rc"]) == ("erase", code)
    if expected.ok:
        assert body["log"] == ["[exit 0]"]
    else:
        assert body["log"][-1] == f"[error] {expected.message}"
        assert "[exit 0]" not in body["log"]


def test_an_installer_that_hangs_ends_the_install_with_its_answer(bounded, client, monkeypatch,
                                                                  tmp_path, cut_after):
    """The request needs a deadline even when the installer goes silent. The stand-in script
    receives the installer's arguments.
    """
    from src.core.backends import adb_backend
    from tests.support.orbic import confirmed, stand_in

    cut_after("Logging in...\n")
    monkeypatch.setattr(adb_backend, "find_installer", lambda *args, **kw: sys.executable)
    stand_in(monkeypatch)
    (tmp_path / "orbic").write_text("print('Logging in...', flush=True)\n" + SLEEPS,
                                    encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    answer = bounded(lambda: confirmed(
        lambda path, body: client.post(path, json=body, headers={"X-CSRF-Token": client.csrf}),
        {"admin_password": PASSWORD, "admin_ip": "192.168.1.1"}))

    body = answer.get_json()
    assert answer.status_code == 200 and (body["ok"], body["rc"]) == (False, -1)
    assert body["log"][1:] == [
        "Logging in...", f"[ended] {PYTHON} printed nothing for 10 minutes, so the app ended it.",
        f"[error] {flash_core.tool_ended(tool_process.SILENT, sys.executable).message}"]
    assert body["log"][0] == (f"$ {PYTHON} orbic --admin-ip 192.168.1.1 "
                              "--admin-username admin --admin-password ***"), (
        "one prompt, and the password masked")
    assert PASSWORD not in str(body)


def a_mark_for_an_install():
    """A mark for an install of a test, whose work runs for as long as the test does."""
    return tool_process._write_mark("an install of the test", lambda: True)


def test_an_install_the_app_ended_is_not_said_to_have_installed_nothing(monkeypatch):
    """Silence can't rule out a login or changes to files on the device."""
    from src.core.backends import adb_backend

    monkeypatch.setattr(adb_backend, "find_installer", lambda *args, **kw: "installer")

    def runner(argv, on_line):
        on_line("[install] uploading rayhunter-daemon")
        return tool_process.ended_silent(on_line, "installer", tool_process.TOOL_SILENCE)

    lines: list = []

    assert adb_backend.install_orbic_network(PASSWORD, lines.append,
                                             mark=a_mark_for_an_install(),
                                             runner=runner).code == -1
    assert lines[1:] == [
        "[ended] installer printed nothing for 10 minutes, so the app ended it.",
        f"[error] {flash_core.tool_ended(tool_process.SILENT, 'installer').message}"]


def test_an_installer_that_ended_with_minus_one_by_itself_was_not_ended_by_the_app(monkeypatch):
    """On POSIX a tool that a hang-up ended answers -1, the number of a run the app ended."""
    from src.core.backends import adb_backend

    monkeypatch.setattr(adb_backend, "find_installer", lambda *args, **kw: "installer")
    lines: list = []

    assert adb_backend.install_orbic_network(PASSWORD, lines.append,
                                             mark=a_mark_for_an_install(),
                                             runner=lambda argv, on_line: -1).code == -1
    assert lines == [f"[error] {flash_core.tool_ended(-1, 'installer').message}"]


@pytest.mark.parametrize("code", [0, 3, 127])
def test_an_installer_that_ends_by_itself_answers_as_before(code, tmp_path):
    """A tool can return the same code the runner uses for launch failure."""
    from src.core.backends import adb_backend

    lines: list = []
    answer = adb_backend._default_installer_runner(tool_process.Command(
        [sys.executable, "-c", f"print('done'); raise SystemExit({code})", "--admin-password",
         PASSWORD], a_mark_for_an_install()), lines.append)

    assert answer == code and lines[1:] == ["done"]
    assert PASSWORD not in str(lines)


#: What esptool 5.3.0 says when it has read a flash into a file (``cmds.py``, ``read_flash``).
READ_INTO = ("import sys; print(f\"Read 4194304 bytes from 0x00000000 in 1.0 seconds "
             "(33.6 kbit/s) to '{sys.argv[2]}'.\"); print(sys.argv[1], 'holds it')")


def test_a_page_gets_the_name_of_a_file_and_not_its_path(tmp_path):
    """Both the page and exported log can expose local paths from command echoes or esptool 5
    output.
    """
    folder = tmp_path / "backups of mine"
    backup = folder / "the backup.bin"
    lines: list = []

    code = flash_core._run_stream([sys.executable, "-c", READ_INTO, str(folder), str(backup),
                                   "0x0", "fw.bin"], lines.append)

    assert code == 0
    assert lines == [
        f"$ {PYTHON} -c {READ_INTO} backups of mine the backup.bin 0x0 fw.bin",
        "Read 4194304 bytes from 0x00000000 in 1.0 seconds (33.6 kbit/s) to 'the backup.bin'.",
        "backups of mine holds it", "[exit 0]"]


def test_a_program_that_could_not_be_started_is_named_by_its_name(monkeypatch):
    def not_there(*_args, **_options):
        raise FileNotFoundError(2, "No such file or directory", "/opt/tools/dfu-util")

    monkeypatch.setattr(subprocess, "Popen", not_there)
    lines: list = []

    assert flash_core._run_stream(["/opt/tools/dfu-util", "-D", "fw.dfu"], lines.append) == 127
    assert lines == ["$ dfu-util -D fw.dfu",
                     "[error] [Errno 2] No such file or directory: 'dfu-util'"]


def test_the_installer_is_named_by_its_name(tmp_path):
    from src.core.backends import adb_backend

    lines: list = []
    adb_backend._default_installer_runner(tool_process.Command(
        [sys.executable, "-c", "print('done')", "--admin-password", PASSWORD],
        a_mark_for_an_install()), lines.append)

    assert lines == [f"$ {PYTHON} -c print('done') --admin-password ***", "done"]


@pytest.mark.parametrize("word, name", [
    (os.path.join(os.sep, "tools", "esptool"), "esptool"),
    (os.path.join(os.sep, "backups", "") , "backups"), (os.sep, os.sep)],
    ids=["a file", "a folder with a separator after it", "the top of a drive"])
def test_a_path_is_shown_as_the_name_of_what_it_names(word, name):
    assert tool_process._as_names([word]) == [(word, name)]


def test_an_installer_that_could_not_be_started_answers_as_before(tmp_path):
    from src.core.backends import adb_backend

    lines: list = []

    assert adb_backend._default_installer_runner(tool_process.Command(
        [str(tmp_path / "no-installer.exe"), "--admin-password", PASSWORD],
        a_mark_for_an_install()), lines.append) == 1
    assert lines[1].startswith("[error] ") and PASSWORD not in str(lines)
