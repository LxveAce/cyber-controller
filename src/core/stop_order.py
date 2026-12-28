"""Whether a stop came after a request was asked for.

Every stop takes one place in the app's order before anything is sent for it, and every request
that may start something keeps the place it arrived at. A request older than a stop for its board
is never written after that stop, however long its body took to arrive or it waited for the port,
and one asked for after the stop goes.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass


class StopOrder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._place = 0
        #: The place of the last STOP ALL, and of the last stop for one board, by port.
        self._everywhere = 0
        self._on: dict[str, int] = {}
        #: The place of the last line that went to a port, and of the last stop line, by port.
        self._line_at: dict[str, int] = {}
        self._stop_at: dict[str, int] = {}

    def ask(self, ports: Collection[str] | None = None) -> None:
        """A person asks for a stop on *ports*, or on every board. Call it once for one stop,
        before a second stop is told that the first is on its way."""
        with self._lock:
            self._place += 1
            if ports is None:
                self._everywhere = self._place
            else:
                self._on.update(dict.fromkeys(ports, self._place))

    def admit(self) -> Admission:
        """The place of a request asked for now. It waits for no lock."""
        return Admission(self, self._place)

    def writing(self, port: str, stop: bool) -> None:
        """A line is about to be written to *port*. Call it under the port's write lock and
        before the line asks whether a stop overtook it: a stop that the line did not see then
        sees the line."""
        with self._lock:
            self._place += 1
            (self._stop_at if stop else self._line_at)[port] = self._place

    def _covers(self, port: str, since: int) -> bool:
        """Whether the stop under way on *port* since *since* does for one asked for now: its
        line is still to go, or nothing went after it."""
        with self._lock:
            stopped = self._stop_at.get(port, 0)
            return stopped <= since or self._line_at.get(port, 0) < stopped


@dataclass(frozen=True)
class Admission:
    order: StopOrder
    place: int

    def __call__(self) -> bool:
        """Whether STOP ALL came since."""
        return self.order._everywhere > self.place

    def on(self, port: str) -> bool:
        """Whether a stop for the board on *port* alone came since."""
        return self.order._on.get(port, 0) > self.place

    def refusal(self, port: str, what: str) -> str:
        """Why *what* is not started on *port*, for a person, or ``""``."""
        from src.core import safety

        if self():
            return safety.STOPPED_FIRST.format(what)
        return safety.STOPPED_BOARD.format(port, what) if self.on(port) else ""

    def before_write(self, port: str, then: Callable | None = None) -> Callable:
        """What a command for *port* is asked right before its write: it raises
        ``SendRefused`` when a stop overtook the command, and else gives what *then* gives."""
        from src.core.device_manager import SendRefused

        def ask():
            if why := self.refusal(port, "command"):
                raise SendRefused(why)
            return then() if then is not None else None
        return ask


class StopsUnderWay:
    """The stops of one kind being sent now. A second one for the same board is not sent while
    the first does for it."""

    def __init__(self, order: StopOrder) -> None:
        self._order = order
        self._lock = threading.Lock()
        self._since: dict[str, Admission] = {}

    @contextmanager
    def claim(self, ports: Collection[str]) -> Iterator[set[str]]:
        """The *ports* whose stop has to be sent. They are held as being stopped until the
        block ends, however it ends."""
        mine = {}
        with self._lock:
            for port in ports:
                first = self._since.get(port)
                if first is None or not self._order._covers(port, first.place):
                    mine[port] = self._since[port] = self._order.admit()
        try:
            yield set(mine)
        finally:
            with self._lock:
                for port, since in mine.items():
                    if self._since.get(port) is since:
                        del self._since[port]
