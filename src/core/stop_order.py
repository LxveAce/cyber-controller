"""Whether a stop came after a request was asked for.

Every stop takes one place in the app's order before anything is sent for it, and every request
that may start something keeps the place it arrived at. A request older than a stop for its board
is never written after that stop, however long its body took to arrive or it waited for the port,
and one asked for after the stop goes.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.core.device_manager import ConnectionBinding

#: The kinds of stop that are not written twice for presses made at the same time.
STOP_ALL, DISARM = "stop all", "disarm"


class StopOrder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._place = 0
        #: The place of the last STOP ALL, and of the last stop for one board, by port.
        self._everywhere = 0
        self._on: dict[str, int] = {}
        #: The place of the last line attempted on a port, by port. The place, connection and
        #: naming (``DeviceManager.generation``) of the last whole stop written, by port and kind.
        self._line_at: dict[str, int] = {}
        self._reached: dict[tuple[str, str], tuple[int, ConnectionBinding | None, int]] = {}

    def ask(self, ports: Collection[str] | None = None) -> None:
        """A person asks for a stop on *ports*, or on every board. Call it once for one stop."""
        with self._lock:
            self._place += 1
            if ports is None:
                self._everywhere = self._place
            else:
                self._on.update(dict.fromkeys(ports, self._place))

    def admit(self) -> Admission:
        """The place of a request asked for now. It waits for no lock."""
        return Admission(self, self._place)

    def writing(self, port: str) -> None:
        """A line that is no stop is handed to the connection of *port*. Call it under the port's
        write lock, once nothing can refuse the line any more: a refused one changed nothing."""
        with self._lock:
            self._place += 1
            self._line_at[port] = self._place

    def reached(self, port: str, kind: str, on: ConnectionBinding | None, named: int) -> None:
        """The last line of a stop of *kind* was written to *port* on the connection *on*, and
        the board could read it. *named* is the board's generation read before that write: a name
        given while the line goes out is not the one it was written under. Call it under the
        port's write lock."""
        with self._lock:
            self._place += 1
            self._reached[port, kind] = self._place, on, named

    def covered(self, port: str, kind: str, on: ConnectionBinding | None,
                since: int | None, named: int) -> bool:
        """Whether a stop of *kind* pressed at the place *since* has nothing left to do on the
        connection *on*: another of its kind was written there after the press, to the board as
        it is *named* now, and no line was attempted on the port after that. Another firmware
        may stop by another line. Ask it under the port's write lock, right before the stop
        would be written. A disarm leaves running what STOP ALL ends, so the kinds never answer
        for each other."""
        if not kind or on is None or since is None:
            return False
        with self._lock:
            place, where, name = self._reached.get((port, kind), (0, None, 0))
            return (where == on and name == named and place > since
                    and self._line_at.get(port, 0) < place)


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
