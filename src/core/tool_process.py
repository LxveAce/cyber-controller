"""Start each tool with subprocess.Popen in its own POSIX session or assign it immediately to a
Windows job. Windows leaves children alive when a parent exits. The job lets the app stop the
tool and descendants it starts after assignment.

The tool is started with ``subprocess.Popen``. On Windows it is put into a job of the app's
own right after its start, and what it starts from then on is in the job too. On POSIX it
leads a session of its own. Either way the app can end the tool's whole tree: Windows does not
end the processes a process started when that process is ended.

Its output is read from a pipe that does not block, as ``nmap_runner.run_scan`` reads Nmap's,
so the app sees each byte as it comes and is never held by the tool. Bytes are read and
decoded here, with the line ends of every system read as one.
"""
from __future__ import annotations

import codecs
import enum
import io
import os
import signal
import subprocess
import time
from typing import Callable, Optional

#: How long the app waits to see a tree it ended gone, in seconds. A process ends only when
#: what it asked of the system has been completed or cancelled, so this is not at once.
GONE_WAIT = 10.0
#: How long the output of a tool that has ended is still read when something the tool started
#: holds it open.
LEFT_OPEN = 1.0
#: How often a tool that prints nothing is looked at.
_TICK = 0.02

NOT_SEEN_GONE = "The app could not see the tool end, and it may still hold the port."


class Cut(enum.IntEnum):
    """How a run ended that its tool did not end with a code of its own. Each is the code
    such a run answers with, so that a caller that reads only codes reads it as before."""

    #: As a shell answers for a program it could not start.
    NOT_STARTED = 127


NOT_STARTED = Cut.NOT_STARTED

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
    process = _kernel32.OpenProcess(_TO_PUT_IN_A_JOB, False, pid)
    joined = bool(process) and bool(_kernel32.AssignProcessToJobObject(job, process))
    error = ctypes.get_last_error()
    if process:
        _kernel32.CloseHandle(process)
    if not joined:
        _kernel32.CloseHandle(job)
        raise ctypes.WinError(error)
    return job


class _Tree:
    """A tool and every process it starts, held so that they can be ended together."""

    def __init__(self, argv, env) -> None:
        # A session of its own is a POSIX matter. Windows has the job.
        self.process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, bufsize=0, env=env,
                                        start_new_session=True)
        self._job: Optional[int] = None
        try:
            if os.name == "nt":
                self._job = _job_holding(self.process.pid)
            self.output = self.process.stdout.fileno()
            os.set_blocking(self.output, False)
        except OSError:
            # A tool the app could not hold is not left to run where it cannot be ended.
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
            _kernel32.QueryInformationJobObject(self._job, _ACCOUNTING, ctypes.byref(counted),
                                                ctypes.sizeof(counted), None)
            return counted.running == 0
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


def _bytes_from(output: int) -> Optional[bytes]:
    """What the tool printed since the last look: bytes, b"" once its output is closed, or
    None when nothing came."""
    try:
        return os.read(output, 65536)
    except BlockingIOError:
        return None


def _pass_on(tree: _Tree, say: Callable[[str], None]) -> None:
    """Pass each line the tool prints on to *say*, until the tool has ended and its output is
    closed, or until ``LEFT_OPEN`` seconds after it ended, when something it started still
    holds its output open. A last line with no line end is passed on too."""
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")("replace"), True)
    text, ended_at, output_open = "", None, True
    while True:
        chunk = _bytes_from(tree.output) if output_open else None
        if chunk:
            text += decoder.decode(chunk)
            *lines, text = text.split("\n")
            for line in lines:
                say(line)
            continue
        if chunk == b"":
            output_open = False
        if tree.process.poll() is not None:
            ended_at = ended_at or time.monotonic()
            if not output_open or time.monotonic() - ended_at >= LEFT_OPEN:
                break
        time.sleep(_TICK)
    text += decoder.decode(b"", final=True)
    if text:
        say(text)


def run(argv, on_line: Callable[[str], None], *, echo: str, env=None) -> int:
    """Run the tool *argv*, say *echo* and then each line the tool prints to *on_line*, and
    give its exit code.

    What is left of the tool when its run is over is ended: what it started that still holds
    its output open after it ended, and the whole tree when *on_line* raises. The error is then
    raised on. A tool that could not be started, whatever the system's reason, answers
    ``NOT_STARTED`` after a line with that reason.
    """
    on_line(echo)
    try:
        tree = _Tree(argv, env)
    except OSError as exc:
        on_line(f"[error] {exc}")
        return NOT_STARTED
    try:
        _pass_on(tree, on_line)
        gone = tree.gone() or tree.end()
    except BaseException:
        tree.end()
        raise
    finally:
        tree.close()
    if not gone:
        on_line(f"[note] {NOT_SEEN_GONE}")
    return tree.process.returncode
