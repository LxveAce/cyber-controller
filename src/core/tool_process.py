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
import itertools
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterable, NamedTuple, Optional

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
#: A console host can still be leaving the job just after its program exits.
_EXIT_GRACE = 1.6
#: How many reads of 64 KiB what a tool left in its pipe gets, however long they take: a pipe holds
#: less, so a slow computer loses no line of it.
_LEFT_READS = 16
#: How often a tool that prints nothing is looked at.
_TICK = 0.02
#: Whether the system counts everything a tool started. Windows does, in the job. On POSIX a program
#: can leave the session of its tool, and then shows only by the output, where it holds that open.
_ALL_COUNTED = os.name == "nt"

NOT_SEEN_GONE = "The app could not see the tool end, and it may still hold the port."
#: The same, for a tool that never takes the port (``off_the_port``).
NOT_SEEN_END = "The app could not see the tool end."
#: How the line begins in which the runner says that the app ended a tool, or asked it to end and
#: did not see that it did. It is the last line of such a run.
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
    #: The tool still ran, and the app asked it to end: it had printed nothing for longer than its
    #: limit.
    SILENT = -1
    #: The work the tool ran for was cancelled while it ran, and the app asked it to end. Or the app
    #: started none.
    CANCELLED = -2
    #: The tool still ran after its whole-run limit, and the app asked it to end, even if it kept
    #: printing.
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


def _so_it_ended(gone: bool) -> str:
    """The runner's words for what it did to a tool: that the app ended it only where it was seen
    gone."""
    return "so the app ended it." if gone else f"so the app asked it to end. {_not_seen_gone()}"


def silent_said(name: str, silence: float) -> str:
    """The runner's words for the tool *name* that the app ended after it had printed nothing
    for *silence* seconds."""
    return f"{name} printed nothing for {_how_long(silence)}, so the app ended it."


def ended_silent(on_line: Callable[[str], None], name: str, silence: float, *,
                 gone: bool = True) -> Cut:
    """Say that the app ended the tool *name* for its silence, or that it asked it to end and did
    not see it *gone*, and give what the run answers. The runner calls it once it has asked the
    tree to end, and a stand-in for the runner calls it to cut a run the way the runner does."""
    on_line(RunnerNotice(f"{ENDED_MARK}{name} printed nothing for {_how_long(silence)}, "
                         + _so_it_ended(gone)))
    return SILENT


def ended_timed_out(on_line: Callable[[str], None], name: str, whole: float, *,
                    gone: bool = True) -> Cut:
    on_line(RunnerNotice(f"{ENDED_MARK}{name} ran for {_how_long(whole)}, {_so_it_ended(gone)}"))
    return TIMED_OUT


def ended_cancelled(on_line: Callable[[str], None], name: str, *, gone: bool = True) -> Cut:
    """The same for a tool whose work was cancelled."""
    on_line(RunnerNotice(f"{ENDED_MARK}{WORK_CANCELLED}" + (
        f"ended {name}." if gone else f"asked {name} to end. {_not_seen_gone()}")))
    return CANCELLED


def ended_output_held(on_line: Callable[[str], None], name: str, *, gone: bool = True) -> Cut:
    """The same for a tool that ended by itself and left something that held its output open."""
    on_line(RunnerNotice(f"{ENDED_MARK}{name} finished, but something it started kept its output "
                         f"open, {_so_it_ended(gone)}"))
    return OUTPUT_HELD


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


class _ResumeRefused(OSError):
    """Windows confirmed the process never left its suspended state."""


def _resume_process(process: subprocess.Popen) -> None:
    status = _ntdll.NtResumeProcess(int(process._handle))
    if status != 0:
        raise _ResumeRefused(status, "The tool could not be resumed in its job")


class OwnedTree:
    """An admitted tool tree for callers that read another source beside its output.

    ``process`` is the parent, and ``output`` is its nonblocking stdout file descriptor.
    With ``split=True``, ``error`` is a separate nonblocking stderr descriptor; otherwise
    stderr joins stdout and ``error`` is None. ``gone()`` checks the whole tree, while
    ``process.poll()`` checks only the parent. ``end()`` asks the whole tree to stop and
    returns whether it was seen gone within the runner's bounded wait. Call ``close()``
    after the read or stop to release the job and pipes.

    The job has no limit that ends the tool with the app: where the app itself dies, a tool that
    writes a board is left to finish, since a finished write is worth more than half of one.

    Raises:
        OSError: the tool was not started, whatever refused it. Only where ``ran`` says so may the
            tool have run.
        StaleMark: the mark in *command* can start nothing.
    """

    process: Optional[subprocess.Popen] = None
    error: Optional[int] = None
    _job: Optional[int] = None
    _let_on = _closed = _seen_gone = False
    #: Something that left the tree outlived it. The app cannot see when that ends, so the tree is
    #: never said to be gone.
    outlived = False
    #: What is to be done once the tree is seen gone, and the lock over that step, since the owner
    #: of the port asks from another thread than the one that ran the tool.
    _once_gone: tuple = ()
    _going = threading.Lock()

    def __init__(self, command: Command, env, *, split: bool = False,
                 own: "Optional[Callable[[OwnedTree], None]]" = None) -> None:
        """*own* is called with the tree before its process exists. Whoever takes the tree there
        ends and closes it, also when this raises, and asks ``ran`` what was left behind."""
        # First of all, so that whoever started this tree finds it after an interrupt too.
        note, _work.note = getattr(_work, "note", None), None
        takers = [take for take in (note, own) if take is not None]
        for take in takers:
            take(self)
        mark = _mark_of(command)
        if mark is not None:
            mark._spend()
        flags = 0x4 if os.name == "nt" else 0  # CREATE_SUSPENDED
        try:
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if split else subprocess.STDOUT, bufsize=0, env=env,
                start_new_session=True, creationflags=flags)
            if os.name == "nt":
                self._job = _job_holding(self.process.pid)
            self.output = self.process.stdout.fileno()
            os.set_blocking(self.output, False)
            self.error = self.process.stderr.fileno() if split else None
            if self.error is not None:
                os.set_blocking(self.error, False)
            if os.name == "nt":
                self._let_on = True
                try:
                    _resume_process(self.process)
                except _ResumeRefused:
                    self._let_on = False
                    raise
        except BaseException as error:
            # A tool the app could not hold is not left to run where it cannot be ended, also
            # when an interrupt came between its start and the hold.
            if not takers:
                try:
                    self.end()
                finally:
                    self.close()
            if self.process is None and isinstance(error, (ValueError, TypeError)):
                # An argument that no program can be given, such as one with a zero byte.
                raise OSError(str(error)) from error
            raise

    @property
    def ran(self) -> bool:
        """Whether the tool may have done anything. On Windows its process is created suspended,
        and does nothing before the app lets it go on."""
        return self.process is not None and (os.name != "nt" or self._let_on)

    def gone(self) -> bool:
        """Whether the tool and everything it started have ended. Once they were seen gone they
        stay so. A tree that was let go of before can no longer be asked, and is not said to be."""
        if self.outlived:
            return False
        if not self._seen_gone and not self._closed and self._is_gone():
            with self._going:
                self._seen_gone, waiting, self._once_gone = True, self._once_gone, ()
            for do in waiting:
                do()
        return self._seen_gone

    def once_gone(self, do: Callable[[], object]) -> None:
        """Call *do* when the tree is seen gone: now, or by the ``gone()`` that sees it. For a tree
        that is closed before, never."""
        with self._going:
            if self.outlived or not self._seen_gone:
                self._once_gone += (do,)
                return
        do()

    def left_open(self) -> bool:
        """For a tree that was seen gone and is not closed: whether something holds its output open
        all the same. The tree is then no longer said to be gone. What is in the pipe is dropped."""
        if not _ALL_COUNTED and not self._closed and hasattr(self, "output"):
            self.outlived = b"" not in (bytes_from(self.output) for _ in range(_LEFT_READS))
        return self.outlived

    def _is_gone(self) -> bool:
        if self.process is None:
            return True
        if self.process.poll() is None:
            return False
        if os.name == "nt":
            if self._job is None:
                # It never came into its job, so it never ran and started nothing.
                return True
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
        if self.process is not None and not self._closed and not self._seen_gone:
            if self._job is not None:
                _kernel32.TerminateJobObject(self._job, 1)
            elif os.name == "nt":
                self.process.kill()
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except OSError:
                    pass
        deadline = time.monotonic() + GONE_WAIT
        while not self.gone():
            if self._closed or self.outlived or time.monotonic() >= deadline:
                return False
            time.sleep(_TICK)
        return True

    def close(self) -> None:
        self._closed = True
        try:
            if self._job is not None:
                _kernel32.CloseHandle(self._job)
                self._job = None
        finally:
            if self.process is not None:
                try:
                    self.process.stdout.close()
                finally:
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


class RawLine(NamedTuple):
    """A line as the tool printed it. It can hold a whole path, so it is never shown, logged or
    kept: what is shown is the line ``run`` says."""

    text: str
    #: Whether it came with its line end and every byte of it could be read.
    whole: bool


@dataclass(eq=False)
class Seen:
    """What one ``run`` saw, for a caller that judges the run. The runner writes it down before it
    says it, so it is all here too when *on_line* raises or an interrupt ends the run."""

    #: Whether the tool may have done anything at all.
    started: bool = False
    #: The parent exited but the app had to stop a program it left behind.
    stopped_child: bool = False
    #: Whether nothing of the tool is left, as far as was seen.
    gone: bool = True
    #: What the run answers. None when it was over before that was known.
    code: Optional[int] = None
    lines: list[RawLine] = field(default_factory=list, repr=False)
    #: Whether the lines are all that the tool printed until it was last looked at.
    all_read: bool = False
    #: The tree of a tool that was not seen gone.
    left: Optional[OwnedTree] = field(default=None, repr=False)


class _Output:
    """One output of a tool: what was read of it and is not passed on yet."""

    def __init__(self, output: int, say: Callable[[str], None], line_end: str,
                 lines: list[RawLine]) -> None:
        self.open = True
        self._lines = lines
        self._output, self._say, self._line_end = output, say, line_end
        self._text = ""
        self._decoder = io.IncrementalNewlineDecoder(
            codecs.getincrementaldecoder("utf-8")("replace"), True)

    def read(self) -> bool:
        """Read once, and say whether anything came."""
        chunk = bytes_from(self._output) if self.open else None
        if chunk == b"":
            self.open = False
        self._text += self._decoder.decode(chunk or b"")
        return bool(chunk)

    def pass_on(self, *, last: bool = False) -> None:
        """Pass each line on that is whole, and with *last* what is left without a line end."""
        if last:
            self._text += self._decoder.decode(b"", final=True)
        *lines, self._text = self._text.split("\n")
        # A zero byte is text in an encoding that is not the one read here.
        self._lines += (RawLine(line, "\N{REPLACEMENT CHARACTER}" not in line and "\0" not in line)
                        for line in lines)
        if last and self._text:
            self._lines.append(RawLine(self._text, False))
        for line in lines:
            self._say(line + self._line_end)
        if last and self._text:
            self._say(self._text)


def _gone_after_exit(tree: _Tree, exited: float) -> bool:
    """Allow a helper to finish. A work stop wakes the wait without changing the parent exit."""
    stop = getattr(_work, "stop", None)
    while not tree.gone():
        left = exited + _EXIT_GRACE - time.monotonic()
        if left <= 0 or stop_asked():
            return False
        if stop is None:
            time.sleep(min(left, _TICK))
        else:
            stop.wait(min(left, _TICK))
    return True


def _pass_on(tree: _Tree, say: Callable[[str], None], silence: float,
             *, whole: Optional[float] = None,
             say_error: Optional[Callable[[str], None]] = None,
             cancelled: Optional[threading.Event] = None,
             seen: Optional[Seen] = None) -> "tuple[Optional[Cut], bool]":
    """Pass each line the tool prints on to *say*, until the tool has ended and its output is
    closed, or until ``LEFT_OPEN`` seconds after it ended, when something it started still
    holds its output open. A last line with no line end is passed on too. Then end what is
    left of the tree.

    Before each look at a limit the process is asked, so a tool that has ended is told as one that
    ended, however long *say* took with its lines: None, or ``OUTPUT_HELD`` for the output held
    open. While it runs, ``CANCELLED`` when the work of this thread was asked to stop,
    ``TIMED_OUT`` after *whole* seconds, and ``SILENT`` when nothing came for *silence* seconds:
    each ends the tree there, and what was printed before is then read and passed on to its last
    line. And whether the tree was seen gone: only then is all that the tool printed known to have
    been read. The lines and the answer of the run are written down in *seen* too."""
    seen = Seen() if seen is None else seen
    line_end = "" if say_error is None else "\n"
    outputs = [_Output(tree.output, say, line_end, seen.lines)]
    if getattr(tree, "error", None) is not None:
        outputs.append(_Output(tree.error, say_error, line_end, seen.lines))

    def read_what_is_there(*, ended: bool) -> bool:
        """Read until nothing comes, and pass nothing on meanwhile, so a slow page takes none of
        the time. What still prints is left after ``LEFT_OPEN`` seconds: a tool that was not seen
        to end, or something that a tool which *ended* had started. Whether all was read."""
        until = time.monotonic() + LEFT_OPEN
        for reads in itertools.count(1):
            if (reads > _LEFT_READS or not ended) and time.monotonic() >= until:
                return False
            if not any([output.read() for output in outputs]):
                return True

    began = heard = time.monotonic()
    over_since = cut = None
    while True:
        now = time.monotonic()
        if tree.process.poll() is not None:
            over_since = now if over_since is None else over_since
            read_what_is_there(ended=True)
            if not any(output.open for output in outputs):
                break
            if now - over_since >= LEFT_OPEN or stop_asked():
                cut = OUTPUT_HELD
                break
            came = False
        else:
            if stop_asked() or cancelled is not None and cancelled.is_set():
                cut = CANCELLED
            elif whole is not None and now - began >= whole:
                cut = TIMED_OUT
            else:
                came = any([output.read() for output in outputs])
                if not came and time.monotonic() - heard >= silence:
                    cut = SILENT
            if cut is not None:
                # Checking a tree can itself take long enough for its parent to exit.
                gone = tree.gone()
                if tree.process.poll() is not None:
                    cut = None
                    continue
                break
        for output in outputs:
            output.pass_on()
        if came:
            heard = time.monotonic()
        else:
            time.sleep(_TICK)
    if cut is None:
        gone = _gone_after_exit(tree, over_since)
    elif cut is OUTPUT_HELD:
        gone = tree.gone()
    if not gone:
        seen.stopped_child = cut is None or cut is OUTPUT_HELD
        gone = tree.end()
    seen.all_read = read_what_is_there(ended=gone)
    seen.code = tree.process.poll() if cut is None else cut
    for output in outputs:
        output.pass_on(last=True)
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


class _NotStarted(Exception):
    """The system refused to start a tool, and no part of it ran. Its words are the system's."""


def _own(command: Command, env, follow: "Callable[[_Tree], tuple[Optional[Cut], bool]]",
         seen: Seen, *, held: Optional[list] = None, **how) -> "tuple[int, bool]":
    """Start the tool *command* and hand its tree to *follow*, which gives how the run was cut, if
    it was, and whether the tree was seen gone. Give the cut or else the tool's own code, and that.

    One block holds the tool from its start to its end, so whatever comes in between ends it. What
    it cannot hold is an interrupt inside the call that creates the process. On Windows that
    process is still suspended. Where the work keeps a list of trees, the tree goes in before
    launch and comes out only once it was seen gone.
    """
    tree = None
    gone = None

    def own(starting: OwnedTree) -> None:
        nonlocal tree
        tree = starting
        seen.left, seen.gone = tree, False
        if held is not None:
            held.append(tree)

    def finish() -> None:
        nonlocal gone
        _work.note = None
        if tree is None:
            return
        seen.started = seen.started or tree.ran
        if gone is None:
            gone = tree.process is None or (tree.end() and not tree.left_open())
        if gone or held is None:
            tree.close()
        else:
            tree.process.stdout.close()
        if gone:
            seen.gone, seen.left = True, None
            if held is not None and tree in held:
                held.remove(tree)

    try:
        _work.note = own
        try:
            started = _Tree(command, env, **how)
        except OSError as error:
            if tree is not None and tree.ran:
                raise
            raise _NotStarted(str(error)) from error
        if tree is None:
            own(started)
        seen.started = True
        cut, ended = follow(tree)
        gone = ended and (cut is None or not tree.left_open())
        return tree.process.returncode if cut is None else cut, gone
    finally:
        try:
            finish()
        except BaseException:
            # An interrupt can arrive while handling a failed callback, even in close().
            finish()
            raise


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
    stdout: list[str] = []
    stderr: list[str] = []

    def collect(parts: list[str], is_error: bool):
        def say(line: str) -> None:
            parts.append(line)
            if on_line is not None:
                on_line(line, is_error)
        return say

    try:
        code, gone = _own(
            command, None, lambda tree: _pass_on(
                tree, collect(stdout, False), TOOL_SILENCE, whole=whole,
                say_error=collect(stderr, True),
                cancelled=handle._cancelled if handle is not None else None), Seen(), split=True)
    except _NotStarted:
        return CaptureResult(NOT_STARTED, "", "", True)
    return CaptureResult(code, "".join(stdout), "".join(stderr), gone)


def run(command: Command, on_line: Callable[[str], None], *, echo: str, name: str,
        silence: float, env=None, whole: Optional[float] = None,
        seen: Optional[Seen] = None) -> int:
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
    None of these is said of a tool that has ended by then, however late the run comes to look.

    A run for work that was asked to stop (``for_work``) starts no tool. A tool that runs when
    its work is asked to stop is ended with everything it started at the run's next look. Each
    answers ``CANCELLED``, after the line of ``not_started_cancelled`` or ``ended_cancelled``.

    What is left of the tool when its run is over is ended too: what it started that still
    holds its output open after it ended, and the whole tree when *on_line* raises. The error
    is then raised on. A tree the app ended and did not see gone goes to the work of the thread
    (``for_work``), where there is one, unless the tool never takes the port (``off_the_port``).
    A tool that could not be started, whatever the reason, answers ``NOT_STARTED`` after a line
    with that reason: also for an argument no program can be given. An interrupt ends the tool, and
    is raised on.

    A command whose mark is for work that has ended, or was spent by another start, raises
    ``StaleMark`` first: nothing is said and no process exists. A plain list is started as
    before.

    *seen*, a new ``Seen``, is filled with what the run saw, for a caller that judges the run. Its
    lines are as the tool printed them, with whole paths.
    """
    _refuse_a_stale_mark(command)
    names = _as_names(command)
    # Handed on only where it was asked for: a stand-in for the reader may not know it.
    noted = {} if seen is None else {"seen": seen}
    seen = Seen() if seen is None else seen

    def say(line: str) -> None:
        kind = type(line) if isinstance(line, (CommandEcho, RunnerNotice)) else str
        for path, its_name in names:
            line = line.replace(path, its_name)
        on_line(kind(line))

    if stop_asked():
        seen.code = CANCELLED
        return not_started_cancelled(say, name)
    check_port()
    say(CommandEcho(echo))
    # A progress callback can take time. Recheck just before creating the process.
    check_port()
    if stop_asked():
        seen.code = CANCELLED
        return not_started_cancelled(say, name)
    try:
        code, gone = _own(
            command, env, lambda tree: _pass_on(tree, say, silence, whole=whole, **noted), seen,
            held=getattr(_work, "held", None) if _on_the_port() else None)
    except _NotStarted as refused:
        seen.code = NOT_STARTED
        say(RunnerNotice(f"[error] {refused}"))
        return NOT_STARTED
    if code is SILENT:
        return ended_silent(say, name, silence, gone=gone)
    if code is TIMED_OUT:
        return ended_timed_out(say, name, whole, gone=gone)
    if code is CANCELLED:
        return ended_cancelled(say, name, gone=gone)
    if code is OUTPUT_HELD:
        return ended_output_held(say, name, gone=gone)
    if not gone:
        say(RunnerNotice(f"[note] {_not_seen_gone()}"))
    return code
