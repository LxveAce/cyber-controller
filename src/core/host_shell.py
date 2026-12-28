"""Run line commands on the computer hosting Cyber Controller. The serial terminal handles
connected devices separately.

This is remote code execution by nature, so it is DISABLED by default and wrapped in a strict envelope the
web layer enforces before ever constructing a session (see :func:`host_shell_availability`):

    * OFF unless the operator explicitly opts in with ``CC_WEB_HOST_SHELL=1``;
    * REFUSED whenever ``CC_WEB_ALLOW_LAN=1`` — a host shell must never be reachable from a LAN, even
      deliberately; if the web server is in its LAN-exposed mode the host shell stays off, full stop;
    * loopback-only (the server must be bound to 127.0.0.1/localhost);
    * spawned as the CURRENT user with no privilege elevation.

Pipes support line commands. Full-screen applications need a PTY or ConPTY, so resize does
nothing here.

Nothing here touches or bypasses the serial safety gates — it is a separate, opt-in host
console with its own gate.
"""
from __future__ import annotations

import enum
import logging
import os
import subprocess
import threading
from typing import Callable, Optional

# Only the web layer reads these from the environment. Never take them from a request.
_CONSENT_ENV = "CC_WEB_HOST_SHELL"   # must be exactly "1" to enable the host shell at all (default OFF)
_ALLOW_LAN_ENV = "CC_WEB_ALLOW_LAN"  # if "1", the host shell is REFUSED (never LAN-reachable)
_SHELL_CMD_ENV = "CC_HOST_SHELL_CMD"  # optional absolute path to override the spawned shell

OutputCb = Callable[[str], None]
log = logging.getLogger(__name__)


class Wrote(enum.Enum):
    """What came of writing to the shell's input."""
    WRITTEN = "written"      # every byte went into the shell's input and was flushed
    CLOSED = "closed"        # no running process: nothing was written
    UNCERTAIN = "uncertain"  # the write or the flush raised: part of it may have gone


def exit_words(code: Optional[int], *, over: bool = True) -> str:
    if not over:
        return "\r\n[host shell closed its output and may still be running]\r\n"
    tail = "" if code is None else f" (code {code})"
    return f"\r\n[host shell exited{tail}]\r\n"


def default_shell() -> list[str]:
    """The shell to spawn: an explicit ``CC_HOST_SHELL_CMD`` override, else the platform default
    (``%COMSPEC%``/cmd.exe on Windows, ``$SHELL``/`/bin/sh` on POSIX). No arguments — commands arrive on
    stdin, one line at a time."""
    override = os.environ.get(_SHELL_CMD_ENV)
    if override:
        return [override]
    if os.name == "nt":
        return [os.environ.get("COMSPEC", "cmd.exe")]
    return [os.environ.get("SHELL", "/bin/sh")]


def host_shell_availability(*, is_loopback: bool, allow_lan: bool, consent: bool) -> tuple[bool, str]:
    """Return ``(enabled, human_reason)`` without I/O or global state. Require opt-in, no LAN
    exposure and a loopback bind. Report the most actionable blocker first.
    """
    if not consent:
        return False, "host shell is disabled — set CC_WEB_HOST_SHELL=1 to enable it (loopback only)"
    if allow_lan:
        return False, "host shell refuses to run while CC_WEB_ALLOW_LAN=1 — it must never be reachable from a LAN"
    if not is_loopback:
        return False, "host shell is loopback-only (the server is not bound to 127.0.0.1/localhost)"
    return True, "enabled"


def availability_from_env(*, is_loopback: bool) -> tuple[bool, str]:
    """:func:`host_shell_availability` with the two policy flags read from the environment."""
    return host_shell_availability(
        is_loopback=is_loopback,
        allow_lan=os.environ.get(_ALLOW_LAN_ENV) == "1",
        consent=os.environ.get(_CONSENT_ENV) == "1",
    )


class HostShellSession:
    """Stream combined stdout and stderr through ``on_output`` as the current user. The web
    layer must check :func:`host_shell_availability` before construction. The session does
    not repeat that check. ``on_exit`` is called once, in place of the exit words in the output,
    when the process exits or its output ends. The code is None for a process that is still there.
    """

    def __init__(self, on_output: OutputCb, *,
                 on_exit: Optional[Callable[[Optional[int]], None]] = None,
                 shell_cmd: Optional[list[str]] = None, cwd: Optional[str] = None) -> None:
        self._on_output = on_output
        self._on_exit = on_exit
        self._cmd = shell_cmd or default_shell()
        self._cwd = cwd or os.path.expanduser("~")
        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        # A shell that stops reading blocks a write. kill() must not wait for that write.
        self._write_lock = threading.Lock()

    @property
    def is_alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def start(self) -> None:
        """Spawn the shell (idempotent) and begin pumping its output. No elevation: it inherits exactly the
        privileges of the process CC runs as."""
        with self._lock:
            if self.is_alive:
                return
            self._proc = subprocess.Popen(  # noqa: S603 — intentional host shell, gated by the web layer
                self._cmd,
                cwd=self._cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,   # merge stderr into stdout so it reads like one terminal
                bufsize=0,
                close_fds=True,
            )
            told = threading.Lock()
            self._reader = threading.Thread(target=self._pump, args=(self._proc, told),
                                            name="host-shell-reader", daemon=True)
            self._reader.start()
            threading.Thread(target=self._watch, args=(self._proc, self._reader, told),
                             name="host-shell-watcher", daemon=True).start()

    def _pump(self, proc: subprocess.Popen, told: threading.Lock) -> None:
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                self._safe_emit(chunk.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 — the reader thread must never take down the process
            pass
        finally:
            # The output can end a moment before the process has its exit code.
            try:
                code = proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                code = None
            self._tell_end(code, told)

    def _watch(self, proc: subprocess.Popen, reader: threading.Thread,
               told: threading.Lock) -> None:
        """A program the shell started can hold the output open after the shell has exited."""
        code = proc.wait()
        reader.join(timeout=1)  # The last output comes before the end.
        self._tell_end(code, told)

    def _tell_end(self, code: Optional[int], told: threading.Lock) -> None:
        if not told.acquire(blocking=False):
            return
        if self._on_exit is None:
            self._safe_emit(exit_words(code, over=code is not None))
            return
        try:
            self._on_exit(code)
        except Exception:  # noqa: BLE001 — the reader thread must never take down the process
            log.exception("The end of the host shell could not be reported")

    def _safe_emit(self, text: str) -> None:
        try:
            self._on_output(text)
        except Exception:  # noqa: BLE001 — a broken sink must not kill the reader
            pass

    def write(self, data: str, *, still: Optional[Callable[[], bool]] = None) -> Wrote:
        """Write raw bytes to the shell's stdin (no automatic newline). *still* says whether the
        writer may still write. It is asked last, after any wait for an earlier write."""
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return Wrote.CLOSED
            if still is not None and not still():
                return Wrote.CLOSED
            left = memoryview(data.encode("utf-8", "replace"))
            try:
                while left:
                    # The unbuffered pipe may take part of a line.
                    left = left[proc.stdin.write(left):]
                proc.stdin.flush()
            except (OSError, ValueError) as error:
                log.warning("A write to the host shell did not finish: %s", type(error).__name__)
                return Wrote.UNCERTAIN
            return Wrote.WRITTEN

    def send_line(self, line: str, *, still: Optional[Callable[[], bool]] = None) -> Wrote:
        """Submit one command line (newline appended for the platform)."""
        return self.write(line.rstrip("\r\n") + os.linesep, still=still)

    def resize(self, cols: int, rows: int) -> None:  # noqa: ARG002 — API stub
        """Pipes have no terminal to resize. Keep the method for PTY support."""
        return

    def kill(self) -> None:
        """Terminate the shell and retain ownership if stopping it fails.

        Serialized with start; success means this session's process has exited. A caller can retry
        after a termination error instead of losing the only reference to a live process.
        """
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            if proc.poll() is None:
                raise RuntimeError("host shell process did not exit")
            self._proc = None
