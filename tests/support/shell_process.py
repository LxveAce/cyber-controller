"""A local program's pipes, with no program behind them."""

import os
import queue
import subprocess
import threading
from types import SimpleNamespace

from src.core import host_shell


class ShellProcess:
    """What subprocess.Popen gives the host shell. *typed* is what reached the input."""

    brief = None  # The code each new process ends with at once.

    def __init__(self, *_command, **_options):
        self.typed = b""
        self.code = None
        self.stubborn = False
        self.broken = None
        self._output = queue.Queue()
        self._over = threading.Event()
        self.stdin = SimpleNamespace(write=self._write, flush=self._flush)
        self.stdout = SimpleNamespace(read=lambda _size: self._output.get())
        if self.brief is not None:
            self.leaves(self.brief)

    @property
    def lines(self):
        return self.typed.decode().split(os.linesep)[:-1]

    def _write(self, data):
        if self.code is not None or self.broken == "write":
            raise BrokenPipeError("the other end closed")
        self.typed += bytes(data)
        return len(data)

    def _flush(self):
        if self.broken == "flush":
            raise OSError("the flush failed")

    def says(self, text):
        self._output.put(text.encode())

    def leaves(self, code=0):
        """The program ends by itself."""
        self.leaves_its_output_held(code)
        self.closes_its_output()

    def leaves_its_output_held(self, code=0):
        """The program ends, and one that it started still holds the output open."""
        self.code = code
        self._over.set()

    def closes_its_output(self):
        """The output ends and the program goes on."""
        self._output.put(b"")

    def poll(self):
        return self.code

    def terminate(self):
        if not self.stubborn and self.code is None:
            self.leaves(1)

    kill = terminate

    def wait(self, timeout=None):
        if timeout is None:
            self._over.wait()
        if self.code is None:
            raise subprocess.TimeoutExpired("stand-in", timeout)
        return self.code


def stand_in(monkeypatch):
    """No shell is started from here on. Gives the list each start adds its process to."""
    started = []

    def popen(*command, **options):
        started.append(ShellProcess(*command, **options))
        return started[-1]

    monkeypatch.setattr(host_shell, "subprocess", SimpleNamespace(
        Popen=popen, PIPE=subprocess.PIPE, STDOUT=subprocess.STDOUT,
        TimeoutExpired=subprocess.TimeoutExpired))
    return started
