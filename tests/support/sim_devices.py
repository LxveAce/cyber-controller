"""A serial connection in front of a simulated board, for tests.

It takes the place of ``SerialConnection`` in the device manager. What the app writes reaches
the board as bytes, terminator included, and what the board prints comes back as lines.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from tests.support.sim_gate import Firmware, Printed


class SimConnection:
    """One open port with a simulated board on it. What the board prints is delivered at once,
    on the thread that wrote, in the order the board printed it.

    Opening the port does not restart the board, so what it printed before is not seen. A test
    that wants the app to see a boot calls :meth:`power_on` after the port is open. The board
    may be used from more than one thread: the app writes, and a test types at it.
    """

    def __init__(self, port: str, board: Firmware, *, line_ending: str = "\n",
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.port = port
        self.board = board
        self.baud = 115200
        self.encoding = "utf-8"
        self.line_ending = line_ending
        self.is_connected = False
        #: Every line that reached the board, terminator included.
        self.written: list[str] = []
        self._clock = clock
        self._board_lock = threading.Lock()
        self._line_callbacks: list[Callable[[str], None]] = []
        self._state_callbacks: list[Callable[[object], None]] = []

    def on_line(self, cb: Callable[[str], None]) -> None:
        self._line_callbacks.append(cb)

    def remove_line_callback(self, cb: Callable[[str], None]) -> None:
        if cb in self._line_callbacks:
            self._line_callbacks.remove(cb)

    def on_state_change(self, cb: Callable[[object], None]) -> None:
        self._state_callbacks.append(cb)

    def connect(self) -> None:
        self.is_connected = True

    def disconnect(self) -> None:
        self.is_connected = False

    def power_on(self) -> None:
        """Power the board, or press its reset button, with the port open."""
        self._deliver(self._ask(self.board.power_on))

    def typed(self, data: bytes) -> None:
        """Bytes that reach the board from somewhere else: another program, a second cable."""
        self._deliver(self._ask(lambda now: self.board.write(data, now)))

    def write(self, text: str) -> None:
        """One command line, checked and terminated as ``SerialConnection.write`` does it."""
        if not self.is_connected:
            raise RuntimeError(f"Not connected to {self.port}")
        line = text.rstrip("\r\n")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in line):
            raise ValueError("Refusing to send command with embedded control character(s)")
        data = (line + self.line_ending).encode(self.encoding)

        def step(now: float) -> list[Printed]:
            self.written.append(line + self.line_ending)
            return self.board.write(data, now)

        self._deliver(self._ask(step))

    def _ask(self, step: Callable[[float], list[Printed]]) -> list[Printed]:
        """One step of the board. What it prints is delivered after the board is released, so
        a listener that writes back does not find it held."""
        with self._board_lock:
            return step(self._clock())

    def _deliver(self, printed: list[Printed]) -> None:
        for item in printed:
            for cb in list(self._line_callbacks):
                cb(item.line)
