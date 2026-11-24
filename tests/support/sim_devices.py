"""Simulated serial ports with simulated boards on them, for tests and headless journeys.

A :class:`SimConnection` takes the place of ``SerialConnection`` in the device manager. What the
app writes reaches the board as bytes, terminator included, and what the board prints comes
back as lines. :func:`plug` puts a set of them where the app looks for serial ports.
"""
from __future__ import annotations

import heapq
import itertools
import threading
import time
from typing import Any, Callable

from src.core.serial_handler import ConnectionState
from tests.support.sim_gate import Firmware, Printed

TICK_SECONDS = 0.01     # how often the delivery thread asks the board what it printed by itself


class SimConnection:
    """One port with a simulated board on it.

    With no *speed*, what the board prints is delivered at once on the thread that caused it,
    whatever time the board gave the line. That is for tests of what the app does with the
    lines. A board that prints by itself is moved along with :meth:`advance`.

    With a *speed*, a thread of the connection delivers each line when its time has come, the
    way the serial reader does, and the board's clock runs *speed* times as fast as the real
    one. 1 is real time. A test passes a large number so that the waits take no time.

    Opening the port does not restart the board, and what the board prints while the port is
    closed is lost. A test that wants the app to see a boot calls :meth:`power_on` after the
    port is open. The board may be used from more than one thread: the app writes, and a test
    types at it.
    """

    def __init__(self, port: str, board: Firmware, *, line_ending: str = "\n",
                 clock: Callable[[], float] = time.monotonic, speed: float | None = None) -> None:
        self.port = port
        self.board = board
        self.baud = 115200
        self.encoding = "utf-8"
        self.line_ending = line_ending
        self.is_connected = False
        #: Every line that reached the board, terminator included.
        self.written: list[str] = []
        #: What a listener raised on the delivery thread. A test checks that it is empty.
        self.listener_errors: list[BaseException] = []
        self._clock = clock
        self._speed = speed
        self._started = clock()
        self._ahead = 0.0
        self._board_lock = threading.Lock()
        self._line_callbacks: list[Callable[[str], None]] = []
        self._state_callbacks: list[Callable[[Any], None]] = []
        self._waiting: list[tuple[float, int, str]] = []     # lines whose time has not come
        self._order = itertools.count()
        self._wake = threading.Condition()
        self._thread: threading.Thread | None = None
        self._closed = False

    # ── what the device manager uses ──────────────────────────────────

    def on_line(self, cb: Callable[[str], None]) -> None:
        self._line_callbacks.append(cb)

    def remove_line_callback(self, cb: Callable[[str], None]) -> None:
        if cb in self._line_callbacks:
            self._line_callbacks.remove(cb)

    def on_state_change(self, cb: Callable[[Any], None]) -> None:
        self._state_callbacks.append(cb)

    def connect(self) -> None:
        with self._wake:
            # What the board printed while the port was closed is gone. What it has still to
            # print will be heard.
            now = self._now()
            self._waiting = [item for item in self._waiting if item[0] > now]
            heapq.heapify(self._waiting)
        self.is_connected = True
        if self._speed is not None and self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name=f"sim-{self.port}", daemon=True)
            self._thread.start()
        self._tell(ConnectionState.CONNECTED)

    def disconnect(self) -> None:
        self.is_connected = False
        self._tell(ConnectionState.DISCONNECTED)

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

        self._print(self._ask(step))

    def set_dtr(self, value: bool) -> None:
        """The DTR line, as the device manager sets it. No simulated board reads it."""
        self.dtr = value

    # ── what a test or a journey does to the board ────────────────────

    def power_on(self) -> None:
        """Power the board, or press its reset button. What it had still to print is never
        printed."""
        with self._wake:
            self._waiting.clear()
        self._print(self._ask(self.board.power_on))

    def typed(self, data: bytes) -> None:
        """Bytes that reach the board from somewhere else: another program, a second cable."""
        self._print(self._ask(lambda now: self.board.write(data, now)))

    def advance(self, seconds: float) -> None:
        """Let *seconds* of the board's time pass at once."""
        with self._wake:
            self._ahead += seconds
            self._wake.notify_all()
        if self._speed is None:
            self._print(self._ask(self.board.due))

    def close(self) -> None:
        """Stop the delivery thread. For the end of a test."""
        with self._wake:
            self._closed = True
            self._wake.notify_all()
        if self._thread is not None:
            self._thread.join(2)

    # ── inside ────────────────────────────────────────────────────────

    def _now(self) -> float:
        """The board's time. It starts at the clock's time and runs *speed* times as fast."""
        return self._started + (self._clock() - self._started) * (self._speed or 1.0) + self._ahead

    def _ask(self, step: Callable[[float], list[Printed]]) -> list[Printed]:
        """One step of the board. What it prints is handed on after the board is released, so
        a listener that writes back does not find it held."""
        with self._board_lock:
            return step(self._now())

    def _print(self, printed: list[Printed]) -> None:
        if self._speed is None:
            for item in printed:
                self._hand(item.line)
            return
        with self._wake:
            for item in printed:
                heapq.heappush(self._waiting, (item.at, next(self._order), item.line))
            self._wake.notify_all()

    def _run(self) -> None:
        while True:
            printed = self._ask(self.board.due)
            with self._wake:
                if self._closed:
                    return
                for item in printed:
                    heapq.heappush(self._waiting, (item.at, next(self._order), item.line))
                now = self._now()
                ready = []
                while self._waiting and self._waiting[0][0] <= now:
                    ready.append(heapq.heappop(self._waiting)[2])
                if not ready:
                    self._wake.wait(TICK_SECONDS)
            for line in ready:
                self._hand(line)

    def _hand(self, line: str) -> None:
        """Deliver one line as the serial reader does: an empty line is dropped, and a listener
        that raises does not stop the others."""
        if not line or not self.is_connected:
            return
        for cb in list(self._line_callbacks):
            try:
                cb(line)
            except Exception as error:  # noqa: BLE001 - kept for the test to look at
                self.listener_errors.append(error)

    def _tell(self, state: ConnectionState) -> None:
        for cb in list(self._state_callbacks):
            cb(state)


def port_info(port: str):
    """What a port scan reports for a simulated port: a common USB serial bridge."""
    from serial.tools.list_ports_common import ListPortInfo

    info = ListPortInfo(port)
    info.description = f"Simulated USB serial ({port})"
    info.vid, info.pid = 0x10C4, 0xEA60
    info.manufacturer = "Simulated"
    info.hwid = "USB VID:PID=10C4:EA60"
    return info


def plug(boards: dict[str, Firmware], put: Callable[[Any, str, Any], None] = setattr,
         **options) -> dict[str, SimConnection]:
    """Put simulated boards where the app looks for serial ports. Returns their connections by
    port name.

    The port scan lists them and nothing else, the device manager opens the simulated
    connection for each, and no real serial port can be opened by any path. *put* sets an
    attribute: a test passes ``monkeypatch.setattr`` so that it is undone. *options* go to
    each :class:`SimConnection`.
    """
    import serial
    import serial.tools.list_ports

    from src.core import device_manager

    connections = {port: SimConnection(port, board, **options) for port, board in boards.items()}

    def open_port(port: str, baud: int = 115200, line_ending: str = "\n", **_ignored):
        conn = connections.get(port)
        if conn is None:
            raise serial.SerialException(f"could not open port {port!r}: not a simulated port")
        conn.baud, conn.line_ending = baud, line_ending
        return conn

    def no_real_port(*_args, **_kwargs):
        raise serial.SerialException("no real serial port is opened while boards are simulated")

    put(serial.tools.list_ports, "comports",
        lambda *_args, **_kwargs: [port_info(port) for port in connections])
    put(device_manager, "SerialConnection", open_port)
    put(serial, "Serial", no_real_port)
    return connections
