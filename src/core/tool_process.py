"""Start each tool with subprocess.Popen in its own POSIX session or assign it immediately to a
Windows job. Windows leaves children alive when a parent exits. The job lets the app stop the
tool and descendants it starts after assignment.

Read a nonblocking pipe and normalize line endings. Measure silence in bytes because tools
print connection dots without newlines and esptool 4.7 uses backspaces until a read finishes.
"""
from __future__ import annotations

import codecs
import enum
import io
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

#: How long esptool may print nothing before the app ends it, in seconds. esptool gives up
#: by itself on a step after 240 s at most (``MAX_TIMEOUT`` in its ``loader.py``, in 4.7.0
#: and in 5.3.0) and says so, so a healthy run is never silent this long.
ESPTOOL_SILENCE = 300.0
#: How long any other tool may print nothing. Nobody has measured how long a healthy run of
#: one is silent.
TOOL_SILENCE = 600.0
#: How long the app waits to see a tree it ended gone, in seconds. A process ends only when
#: what it asked of the system has been completed or cancelled, so this is not at once.
GONE_WAIT = 10.0
#: How long the output of a tool that has ended is still read when something the tool started
#: holds it open.
LEFT_OPEN = 1.0
#: How often a tool that prints nothing is looked at.
_TICK = 0.02

NOT_SEEN_GONE = "The app could not see the tool end, and it may still hold the port."
#: The same, for a tool that never takes the port (``off_the_port``).
NOT_SEEN_END = "The app could not see the tool end."
#: How the line begins in which the runner says that the app ended a tool. It is the last
#: line of such a run.
ENDED_MARK = "[ended] "
#: How the line begins in which the runner says that it started no tool, as the work it was
#: to run the tool for had been cancelled. It is the one line of such a run.
CANCELLED_MARK = "[cancelled] "
#: How the runner's words begin for a run whose work was cancelled.
WORK_CANCELLED = "The work was cancelled, so the app "


class Cut(enum.IntEnum):
    """How a run ended that its tool did not end with a code of its own. Each is the code
    such a run answers with, so that a caller that reads only codes reads it as before. A
    caller that has to tell such a run from a tool that ended with the same number by itself,
    or from another runner's, asks whether the answer *is* one of these."""

    #: As a shell answers for a program it could not start.
    NOT_STARTED = 127
    #: The app ended the tool: it printed nothing for longer than its limit.
    SILENT = -1
    #: The work the tool ran for was cancelled: the app ended the tool, or started none.
    CANCELLED = -2
    #: The app ended the tool after its whole-run limit, even if it kept printing.
    TIMED_OUT = -3

    #: The tool exited, but something it started kept its output open past the drain limit.
    OUTPUT_HELD = -4


NOT_STARTED, SILENT, CANCELLED, TIMED_OUT = (
    Cut.NOT_STARTED, Cut.SILENT, Cut.CANCELLED, Cut.TIMED_OUT)
OUTPUT_HELD = Cut.OUTPUT_HELD

#: Shared end descriptions for callers that need to explain a runner answer in their own
#: operation's message. The runner's full status line is still the log's source of detail.
END_WORDS = {
    NOT_STARTED: "could not start",
    SILENT: "printed nothing for too long",
    CANCELLED: "was cancelled",
    TIMED_OUT: "timed out",
    OUTPUT_HELD: "finished but something it started kept its output open",
}


#: The work each thread runs tools for: an event that is set once that work is asked to stop,
#: and where the trees the app ended for it and did not see gone are kept.
_work = threading.local()


@contextmanager
def for_work(stop: Optional[threading.Event], held: Optional[list] = None, *,
             check: Optional[Callable[[], bool]] = None):
    """Run the tools of this thread, while the block lasts, for work that *stop* is set for
    once it is asked to stop, or for no work with None: nothing stops those. A tree the app
    ends for that work and does not see gone may still hold the port, and is put in *held*:
    its ``gone()`` asks again, and ``close()`` lets go of it once it is gone. The work that was
    the thread's before is its work again after."""
    before = getattr(_work, "stop", None), getattr(_work, "held", None)
    previous_check = getattr(_work, "check", None)
    _work.stop, _work.held, _work.check = stop, held, check
    try:
        yield
    finally:
        _work.stop, _work.held = before
        _work.check = previous_check


class TargetChanged(Exception):
    """The board or the bytes for the next tool could not be confirmed."""


class PortChanged(TargetChanged):
    """The next tool would open a different device."""


class Touch(enum.Enum):
    """What a tool touches when it writes no board."""

    #: Files, the network or this computer's own radios. No board.
    COMPUTER = "computer"
    #: It talks to a board and writes nothing to it. A read can still restart a board.
    READS_BOARD = "reads board"


#: Held only in this module, so that a mark comes from ``_write_mark``.
_KEY = object()


class StaleMark(RuntimeError):
    """A start was handed a mark whose work has ended, or that a tool's start has spent. No
    process was created."""


class WriteMark:
    """The record that a board write is about to start, made by the owner of the work the
    write belongs to in one step with noting that the work is now writing. The app's close and
    a person's cancel read that note.

    A mark is good for the start of one tool while its work runs. The start that creates the
    process spends it, so a second tool asks the owner again, which is also a fresh look at
    whether the work was asked to stop.

    Only ``_write_mark`` makes one: the constructor refuses a caller that does not hold this
    module's private key. That is a convention with a first-run failure behind it. A module
    that reaches for the key can make a mark; one that does not fails the first time the line
    runs.
    """

    __slots__ = ("label", "_live", "_spent", "_lock")

    def __init__(self, key: object, label: str, live: Callable[[], bool]) -> None:
        if key is not _KEY:
            raise TypeError("A write mark is made by the owner of the work, with _write_mark.")
        #: What the work is, for the words of a refusal: "erase on COM5".
        self.label = label
        self._live = live
        self._spent = False
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"WriteMark({self.label!r})"

    def _why_not(self) -> str:
        """Why the mark can start nothing, or "" when it can start one tool."""
        if self._spent:
            return (f"The mark for the {self.label} was spent by the tool it was made for, so "
                    "no other tool was started.")
        if not self._live():
            return f"The {self.label} has ended, so the app started no tool for it."
        return ""

    def _spend(self) -> None:
        with self._lock:
            if why := self._why_not():
                raise StaleMark(why)
            self._spent = True


def _write_mark(label: str, live: Callable[[], bool]) -> WriteMark:
    """Make a mark for the work *label*. *live* says whether that work is still running."""
    return WriteMark(_KEY, label, live)


class Command(list):
    """An argv and what running it touches. It is a list, so everything that reads an argv
    reads it unchanged. A slice or a sum of one is a plain list again, so a command rebuilt
    from pieces has to be stated again.

    Raises:
        TypeError: *touches* is neither a ``Touch`` nor a ``WriteMark``.
    """

    __slots__ = ("touches",)

    def __init__(self, argv: Iterable[str], touches: Touch | WriteMark) -> None:
        if not isinstance(touches, (Touch, WriteMark)):
            raise TypeError("A tool start states what it touches: a Touch, or the mark of the "
                            f"board write it is, not {touches!r}.")
        super().__init__(argv)
        self.touches = touches


def _mark_of(command) -> Optional[WriteMark]:
    touches = getattr(command, "touches", None) if isinstance(command, Command) else None
    return touches if isinstance(touches, WriteMark) else None


def _refuse_a_stale_mark(command) -> None:
    """Raise ``StaleMark`` for a command whose mark can start nothing. A plain list states
    nothing yet, and is started as before."""
    mark = _mark_of(command)
    if mark is not None and (why := mark._why_not()):
        raise StaleMark(why)


def check_port() -> None:
    check = getattr(_work, "check", None)
    if check is not None and _on_the_port() and not check():
        raise PortChanged


@contextmanager
def off_the_port():
    """Run the tools of this thread, while the block lasts, as tools that never take the port,
    such as one that makes a file of a file on this computer. Such a tool is ended as any other,
    and its work's stop stops it. What the app ended of it and did not see gone cannot hold the
    port: it is let go of and not put in the work's *held* (``for_work``), and the words for it
    do not say that it may hold the port."""
    before = _on_the_port()
    _work.on_port = False
    try:
        yield
    finally:
        _work.on_port = before


def _on_the_port() -> bool:
    """Whether the tools this thread runs now may take the port (``off_the_port``)."""
    return getattr(_work, "on_port", True)


def _not_seen_gone() -> str:
    """The words for a tool of this thread that the app ended and did not see gone."""
    return NOT_SEEN_GONE if _on_the_port() else NOT_SEEN_END


def stop_asked() -> bool:
    """Whether the work this thread runs tools for was asked to stop."""
    stop = getattr(_work, "stop", None)
    return stop is not None and stop.is_set()


def _how_long(seconds: float) -> str:
    """*seconds* as a person says them: in minutes where they are whole minutes."""
    minutes, rest = divmod(seconds, 60)
    if minutes and not rest:
        return f"{minutes:g} minute" + ("" if minutes == 1 else "s")
    return f"{seconds:g} second" + ("" if seconds == 1 else "s")


def silent_said(name: str, silence: float) -> str:
    """The runner's words for the tool *name* that the app ended after it had printed nothing
    for *silence* seconds."""
    return f"{name} printed nothing for {_how_long(silence)}, so the app ended it."


def ended_silent(on_line: Callable[[str], None], name: str, silence: float, *,
                 gone: bool = True) -> Cut:
    """Say that the app ended the tool *name* for its silence, and give what the run answers.
    The runner calls it once it has ended the tree, and a stand-in for the runner calls it to
    cut a run the way the runner does."""
    on_line(RunnerNotice(ENDED_MARK + silent_said(name, silence)
                         + ("" if gone else " " + _not_seen_gone())))
    return SILENT


def ended_timed_out(on_line: Callable[[str], None], name: str, whole: float, *,
                    gone: bool = True) -> Cut:
    on_line(RunnerNotice(f"{ENDED_MARK}{name} ran for {_how_long(whole)}, so the app ended it."
                         + ("" if gone else " " + _not_seen_gone())))
    return TIMED_OUT


def ended_cancelled(on_line: Callable[[str], None], name: str, *, gone: bool = True) -> Cut:
    """Say that the app ended the tool *name* because its work was cancelled, and give what the
    run answers. The runner calls it once it has ended the tree, and so can a stand-in."""
    on_line(RunnerNotice(f"{ENDED_MARK}{WORK_CANCELLED}ended {name}." + (
        "" if gone else " " + _not_seen_gone())))
    return CANCELLED


def not_started_cancelled(on_line: Callable[[str], None], name: str) -> Cut:
    """Say that the app did not start the tool *name* because its work had been cancelled, and
    give what the run answers. The runner calls it, and so can a stand-in."""
    on_line(RunnerNotice(f"{CANCELLED_MARK}{WORK_CANCELLED}did not start {name}."))
    return CANCELLED


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    _ntdll.NtResumeProcess.restype = wintypes.LONG
    #: The rights ``AssignProcessToJobObject`` needs on the process (``winnt.h``).
    _TO_PUT_IN_A_JOB = 0x0100 | 0x0001  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    _ACCOUNTING = 1  # JobObjectBasicAccountingInformation

    class _Counted(ctypes.Structure):
        """``JOBOBJECT_BASIC_ACCOUNTING_INFORMATION``: four times, then the counts."""

        _fields_ = [("times", ctypes.c_int64 * 4), ("page_faults", wintypes.DWORD),
                    ("processes", wintypes.DWORD), ("running", wintypes.DWORD),
                    ("terminated", wintypes.DWORD)]


def _job_holding(pid: int) -> int:
    """A job of the app's own, new and with no limits, with the process *pid* in it. Such a
    job takes a process that is in another job already (Windows 8 and later)."""
    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        process = _kernel32.OpenProcess(_TO_PUT_IN_A_JOB, False, pid)
        try:
            joined = bool(process) and bool(_kernel32.AssignProcessToJobObject(job, process))
            error = ctypes.get_last_error()
        finally:
            if process:
                _kernel32.CloseHandle(process)
        if not joined:
            raise ctypes.WinError(error)
    except BaseException:
        # A job that does not hold the tool is let go of, also after an interrupt.
        _kernel32.CloseHandle(job)
        raise
    return job


def _resume_process(process: subprocess.Popen) -> None:
    status = _ntdll.NtResumeProcess(int(process._handle))
    if status != 0:
        raise OSError(status, "The tool could not be resumed in its job")


class OwnedTree:
    """An admitted tool tree for callers that read another source beside its output.

    ``process`` is the parent, and ``output`` is its nonblocking stdout file descriptor.
    With ``split=True``, ``error`` is a separate nonblocking stderr descriptor; otherwise
    stderr joins stdout and ``error`` is None. ``gone()`` checks the whole tree, while
    ``process.poll()`` checks only the parent. ``end()`` asks the whole tree to stop and
    returns whether it was seen gone within the runner's bounded wait. Call ``close()``
    after the read or stop to release the job and pipes.
    """

    def __init__(self, command: Command, env, *, split: bool = False) -> None:
        mark = _mark_of(command)
        if mark is not None:
            mark._spend()
        flags = 0x4 if os.name == "nt" else 0  # CREATE_SUSPENDED
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE if split else subprocess.STDOUT,
                                        bufsize=0, env=env,
                                        start_new_session=True, creationflags=flags)
        self._job: Optional[int] = None
        try:
            if os.name == "nt":
                self._job = _job_holding(self.process.pid)
            self.output = self.process.stdout.fileno()
            os.set_blocking(self.output, False)
            self.error = self.process.stderr.fileno() if split else None
            if self.error is not None:
                os.set_blocking(self.error, False)
            if os.name == "nt":
                _resume_process(self.process)
        except BaseException:
            # A tool the app could not hold is not left to run where it cannot be ended, also
            # when an interrupt came between its start and the hold.
            if self._job is not None:
                _kernel32.TerminateJobObject(self._job, 1)
            self.process.kill()
            self.process.wait()
            self.close()
            raise

    def gone(self) -> bool:
        """Whether the tool and everything it started have ended."""
        if self.process.poll() is None:
            return False
        if self._job is not None:
            counted = _Counted()
            answered = _kernel32.QueryInformationJobObject(
                self._job, _ACCOUNTING, ctypes.byref(counted), ctypes.sizeof(counted), None)
            # A job that did not answer says nothing of what still runs in it.
            return bool(answered) and counted.running == 0
        try:
            os.killpg(self.process.pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass
        return False

    def end(self) -> bool:
        """End the tool and everything it started, and say whether they were seen gone within
        ``GONE_WAIT`` seconds."""
        if self._job is not None:
            _kernel32.TerminateJobObject(self._job, 1)
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except OSError:
                pass
        deadline = time.monotonic() + GONE_WAIT
        while not self.gone():
            if time.monotonic() >= deadline:
                return False
            time.sleep(_TICK)
        return True

    def close(self) -> None:
        if self._job is not None:
            _kernel32.CloseHandle(self._job)
            self._job = None
        self.process.stdout.close()
        if self.process.stderr is not None:
            self.process.stderr.close()


_Tree = OwnedTree


def bytes_from(output: int) -> Optional[bytes]:
    """What the tool printed since the last look: bytes, b"" once its output is closed, or
    None when nothing came."""
    try:
        return os.read(output, 65536)
    except BlockingIOError:
        return None


def _pass_on(tree: _Tree, say: Callable[[str], None], silence: float,
             *, whole: Optional[float] = None,
             say_error: Optional[Callable[[str], None]] = None,
             cancelled: Optional[threading.Event] = None) -> "tuple[Optional[Cut], bool]":
    """Pass each line the tool prints on to *say*, until the tool has ended and its output is
    closed, or until ``LEFT_OPEN`` seconds after it ended, when something it started still
    holds its output open. A last line with no line end is passed on too. Then end what is
    left of the tree.

    ``SILENT`` when the tree printed nothing for *silence* seconds, and
    ``CANCELLED`` when the work of this thread was asked to stop: either ends the
    tree there, and what the tool printed before it was ended is then read and passed on to
    its last line. None otherwise. And whether the tree was seen gone: only then is all that
    the tool printed known to have been read."""
    streams = []
    outputs = [(tree.output, say)]
    if getattr(tree, "error", None) is not None:
        outputs.append((tree.error, say_error))
    for output, callback in outputs:
        streams.append({"output": output, "say": callback, "open": True, "text": "",
                        "decoder": io.IncrementalNewlineDecoder(
                            codecs.getincrementaldecoder("utf-8")("replace"), True)})
    heard, ended_at, cut = time.monotonic(), None, None
    started_at = heard

    def take(stream: dict, chunk: bytes) -> None:
        stream["text"] += stream["decoder"].decode(chunk)
        *lines, stream["text"] = stream["text"].split("\n")
        for line in lines:
            stream["say"](line + "\n" if say_error is not None else line)

    while True:
        if (stop_asked() or cancelled is not None and cancelled.is_set()) and not tree.gone():
            cut = CANCELLED
            break
        now = time.monotonic()
        if whole is not None and now - started_at >= whole:
            cut = TIMED_OUT
            break
        if now - heard >= silence:
            cut = SILENT
            break
        if tree.process.poll() is not None:
            ended_at = ended_at or now
            if any(stream["open"] for stream in streams) and now - ended_at >= LEFT_OPEN:
                cut = OUTPUT_HELD
                break
        chunks = [(stream, bytes_from(stream["output"])) for stream in streams if stream["open"]]
        if any(chunk for _, chunk in chunks):
            for stream, chunk in chunks:
                if chunk:
                    take(stream, chunk)
                elif chunk == b"":
                    stream["open"] = False
            heard = time.monotonic()
            continue
        for stream, chunk in chunks:
            if chunk == b"":
                stream["open"] = False
        if tree.process.poll() is not None:
            if not any(stream["open"] for stream in streams):
                break
        time.sleep(_TICK)
    gone = tree.gone() or tree.end()
    if cut:
        # The words of the work go by every line the tool printed before it was ended. A tree
        # that is gone has all it printed in the pipe; one that is not may go on printing.
        until = time.monotonic() + LEFT_OPEN
        while time.monotonic() < until:
            chunks = [(stream, bytes_from(stream["output"])) for stream in streams
                      if stream["open"]]
            if not any(chunk for _, chunk in chunks):
                break
            for stream, chunk in chunks:
                if chunk:
                    take(stream, chunk)
    for stream in streams:
        stream["text"] += stream["decoder"].decode(b"", final=True)
        if stream["text"]:
            stream["say"](stream["text"])
    return cut, gone


def _as_names(argv) -> list:
    """Each absolute path among the words of *argv*, the longest first, with the name of the
    file or folder it names."""
    paths = sorted({word for word in map(str, argv) if os.path.isabs(word)}, key=len,
                   reverse=True)
    return [(path, os.path.basename(path.rstrip("\\/")) or path) for path in paths]


class CommandEcho(str):
    """A line the app wrote for the log, rather than a line printed by the tool."""


class RunnerNotice(str):
    """A status line from the runner, rather than a line printed by the tool."""


class CaptureHandle:
    """A thread-safe request to end an owned capture and anything it started."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()


@dataclass(frozen=True)
class CaptureResult:
    code: int
    stdout: str
    stderr: str
    seen_gone: bool


def capture(command: Command, *, whole: Optional[float],
            handle: Optional[CaptureHandle] = None,
            on_line: Optional[Callable[[str, bool], None]] = None) -> CaptureResult:
    """Capture both output streams while owning the tool's whole process tree.

    *on_line* receives each line and whether it came from stderr. A cancelled handle starts
    no next tool. A callback failure ends the tree before the exception reaches the caller.
    A command whose mark can start nothing raises ``StaleMark`` before anything else.
    """
    _refuse_a_stale_mark(command)
    if stop_asked() or handle is not None and handle.is_cancelled():
        return CaptureResult(CANCELLED, "", "", True)
    try:
        tree = _Tree(command, None, split=True)
    except OSError:
        return CaptureResult(NOT_STARTED, "", "", True)

    stdout: list[str] = []
    stderr: list[str] = []

    def collect(parts: list[str], is_error: bool):
        def say(line: str) -> None:
            parts.append(line)
            if on_line is not None:
                on_line(line, is_error)
        return say

    gone = False
    try:
        cut, gone = _pass_on(tree, collect(stdout, False), TOOL_SILENCE, whole=whole,
                             say_error=collect(stderr, True),
                             cancelled=handle._cancelled if handle is not None else None)
    except BaseException:
        gone = tree.end()
        raise
    finally:
        tree.close()
    return CaptureResult(cut if cut is not None else tree.process.returncode,
                         "".join(stdout), "".join(stderr), gone)


def run(command: Command, on_line: Callable[[str], None], *, echo: str, name: str,
        silence: float, env=None, whole: Optional[float] = None) -> int:
    """Run the tool *command*, say *echo* and then each line the tool prints to *on_line*, and
    give its exit code.

    The echo is a ``CommandEcho`` string, so a reader can show it without taking it for a
    line printed by the tool.

    In every line said, each absolute path of *command* shows as the name of what it names: the
    lines go to a page and to a log a person can export.

    A tool that prints nothing for *silence* seconds is ended with everything it started, and
    the run answers ``SILENT`` after the line of ``ended_silent``, which calls the tool *name*,
    a path of *command* as its name. *whole* also ends a tool after that many seconds even when
    it keeps printing, and answers ``TIMED_OUT``.
    What a tool printed before the app ended it is said before that line, to its last line.

    A run for work that was asked to stop (``for_work``) starts no tool. A tool that runs when
    its work is asked to stop is ended with everything it started at the run's next look. Each
    answers ``CANCELLED``, after the line of ``not_started_cancelled`` or ``ended_cancelled``.

    What is left of the tool when its run is over is ended too: what it started that still
    holds its output open after it ended, and the whole tree when *on_line* raises. The error
    is then raised on. A tree the app ended and did not see gone goes to the work of the thread
    (``for_work``), where there is one, unless the tool never takes the port (``off_the_port``).
    A tool that could not be started, whatever the system's reason, answers ``NOT_STARTED``
    after a line with that reason. An interrupt that comes before the app holds the tool ends
    the tool, and is raised on.

    A command whose mark is for work that has ended, or was spent by another start, raises
    ``StaleMark`` first: nothing is said and no process exists. A plain list is started as
    before.
    """
    _refuse_a_stale_mark(command)
    names = _as_names(command)

    def say(line: str) -> None:
        kind = type(line) if isinstance(line, (CommandEcho, RunnerNotice)) else str
        for path, its_name in names:
            line = line.replace(path, its_name)
        on_line(kind(line))

    if stop_asked():
        return not_started_cancelled(say, name)
    check_port()
    say(CommandEcho(echo))
    # A progress callback can take time. Recheck just before creating the process.
    check_port()
    if stop_asked():
        return not_started_cancelled(say, name)
    try:
        tree = _Tree(command, env)
    except OSError as exc:
        say(RunnerNotice(f"[error] {exc}"))
        return NOT_STARTED
    gone = False
    try:
        cut, gone = _pass_on(tree, say, silence, whole=whole)
    except BaseException:
        gone = tree.end()
        raise
    finally:
        held = getattr(_work, "held", None) if _on_the_port() else None
        if gone or held is None:
            tree.close()
        else:
            tree.process.stdout.close()
            held.append(tree)
    if cut is SILENT:
        return ended_silent(say, name, silence, gone=gone)
    if cut is TIMED_OUT:
        return ended_timed_out(say, name, whole, gone=gone)
    if cut is CANCELLED:
        return ended_cancelled(say, name, gone=gone)
    if cut is OUTPUT_HELD:
        say(RunnerNotice(f"{ENDED_MARK}{name} finished, but something it started kept its "
                         "output open, so the app ended it." + (
                             "" if gone else " " + _not_seen_gone())))
        return OUTPUT_HELD
    if not gone:
        say(RunnerNotice(f"[note] {_not_seen_gone()}"))
    return tree.process.returncode
