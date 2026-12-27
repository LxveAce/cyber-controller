"""The one road from a reader's thread to everything that listens for what a board said.

A reader publishes a record and goes back to its port. What a board says of itself reaches its
handlers on the reader's own thread, in the order they registered, under the lock of the
reader's session. Every other record waits in a mailbox that has a thread of its own and is
bounded twice, in records and in bytes, so a slow listener loses counted records and never
holds a reader or grows without end.
"""
from __future__ import annotations

import dataclasses
import logging
import sys
import threading
import time
import traceback
import typing
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from src.protocols.events import ApSeen, BoardSaid, Event, Sighting

__all__ = ["AtClose", "Closing", "EventFeed", "HandlerState", "Heard", "Link", "Listening"]

log = logging.getLogger(__name__)


class Link(Enum):
    """How a board is reached: on its own cable, or through another board."""

    WIRED = "wired"
    NODE = "node"


class AtClose(Enum):
    """What becomes of the records in a mailbox when its listening or their session closes."""

    DRAIN = "drain"
    DROP = "drop"


@dataclass(frozen=True, slots=True, kw_only=True)
class Heard:
    """Where and when a record was heard. It holds no line."""

    #: The number of the attachment that heard it.
    session: int
    #: The count of that session's published records, from 1.
    seq: int
    port: str
    firmware: str
    link: Link
    #: The reader's monotonic stamp.
    at: float
    #: Unix seconds.
    wall: float


@dataclass(frozen=True, slots=True)
class HandlerState:
    """What one listening has counted, at one moment."""

    name: str
    #: The size of its mailbox. 0 for a handler on the reader's thread.
    queue: int
    at_close: AtClose | None
    raw: bool
    #: Records in the mailbox.
    waiting: int
    #: The bytes counted for what waits there: each record with its fields and its ``Heard``,
    #: and each line kept. A record that waits in two mailboxes is counted in both, so this
    #: is never less than the memory held and is often more.
    waiting_bytes: int
    #: Records a mailbox let go for want of room, in records or in bytes: the oldest, and a
    #: record too heavy for an empty mailbox.
    dropped: int
    #: Lines a mailbox had no room for. Each record was handed over without its line.
    raw_dropped: int
    #: Records that came for a session that had closed.
    late: int
    #: Records a close found waiting and never handed over.
    lost: int
    #: Calls handed to the handler, including those that have not returned.
    calls: int
    #: Calls that raised.
    failed: int
    #: Calls that have started and not ended.
    in_flight: int
    #: The longest single call.
    slowest_ms: float


#: A record, where it was heard, its line when the mailbox keeps it, and the bytes counted
#: for the three.
_Item = tuple[Event, Heard, str | None, int]


def _weight(thing: object) -> int:
    """The bytes *thing* takes with all it holds: a record or a ``Heard`` with each field, a
    tuple with each item. What is held from two places is counted twice."""
    if isinstance(thing, str):
        # Asked of str, so a class under it cannot answer less.
        return str.__sizeof__(thing)
    size = sys.getsizeof(thing)
    if isinstance(thing, tuple):
        return size + sum(map(_weight, thing))
    if isinstance(thing, (Event, Heard)):
        return size + sum(_weight(getattr(thing, each.name))
                          for each in dataclasses.fields(thing))
    return size


def _raised_at(error: BaseException) -> str:
    """The file, line and function a caught *error* was raised in. Source lines are not looked
    up, and the folder is left out since it may hold a person's name."""
    last = traceback.StackSummary.extract(traceback.walk_tb(error.__traceback__),
                                          lookup_lines=False)[-1]
    file = last.filename.replace("\\", "/").rpartition("/")[2]
    return f"{file}:{last.lineno} in {last.name}"


@dataclass(frozen=True, slots=True)
class _Selection:
    ports: frozenset[str] | None
    exclude_firmware: frozenset[str]
    exclude_rogue: bool

    def __post_init__(self) -> None:
        # A subscriber's own membership test could stall every publisher.
        def names(values: object) -> bool:
            return type(values) is frozenset and all(type(value) is str for value in values)

        if self.ports is not None and not names(self.ports):
            raise TypeError("ports must be a frozenset of strings or None")
        if not names(self.exclude_firmware):
            raise TypeError("exclude_firmware must be a frozenset of strings")
        if type(self.exclude_rogue) is not bool:
            raise TypeError("exclude_rogue must be a boolean")

    def takes(self, event: Event, heard: Heard) -> bool:
        # Hash only plain strings, even when a reader supplies a string subclass.
        if (self.ports is not None and isinstance(heard.port, str)
                and str.__str__(heard.port) not in self.ports):
            return False
        if (self.exclude_firmware and isinstance(heard.firmware, str)
                and str.__str__(heard.firmware) in self.exclude_firmware):
            return False
        return not (self.exclude_rogue and isinstance(event, ApSeen) and event.rogue is True)


class _Reader:
    """One handler with its mailbox and its counts. Every field is read and written with the
    feed's lock held."""

    __slots__ = ("name", "handler", "types", "selection", "queue", "at_close", "raw", "items", "held",
                 "wake", "closed", "ended", "closing", "running", "calls", "dropped", "raw_dropped",
                 "late", "lost", "failed", "slowest_ms")

    def __init__(self, handler: Callable[..., object], types: tuple[type[Event], ...], name: str,
                 queue: int, at_close: AtClose | None, raw: bool, lock: threading.Lock,
                 selection: _Selection) -> None:
        self.name = name
        self.handler = handler
        self.types = types
        self.selection = selection
        self.queue = queue
        self.at_close = at_close
        self.raw = raw
        self.items: deque[_Item] = deque()
        #: The bytes counted for what is in ``items``.
        self.held = 0
        #: Tells the mailbox's thread that a record waits or that the mailbox has closed.
        self.wake = threading.Condition(lock)
        self.closed = False
        #: The mailbox's thread has left its loop. A handler with no mailbox has none to leave.
        self.ended = queue == 0
        self.closing: Closing | None = None
        #: Each call that has started and not ended: its thread, and its record's session.
        self.running: list[tuple[int, int]] = []
        self.calls = 0
        self.dropped = self.raw_dropped = self.late = self.lost = self.failed = 0
        self.slowest_ms = 0.0

    def begin(self, session: int) -> None:
        self.running.append((threading.get_ident(), session))
        self.calls += 1

    def takes(self, event: Event) -> bool:
        return not self.types or isinstance(event, self.types)

    def put(self, event: Event, heard: Heard, raw: str, weight: int) -> None:
        """Take a record that weighs *weight* bytes with its ``Heard``. A reader's thread
        makes the put, so it never waits for room."""
        most = EventFeed.MAILBOX_BYTES
        if weight > most:
            # No room could be made for it, so nothing that waits is let go for it.
            self.dropped += 1
            return
        while self.items and (len(self.items) >= self.queue or self.held + weight > most):
            self.held -= self.items.popleft()[3]
            self.dropped += 1
        line = None
        if self.raw:
            size = _weight(raw)
            if self.held + weight + size <= most:
                line = raw
                weight += size
            else:
                # Part of a line would pass for the whole of another, so none of it is kept.
                # No record is let go for a line.
                self.raw_dropped += 1
        self.held += weight
        self.items.append((event, heard, line, weight))
        self.wake.notify()

    def let_go(self) -> None:
        """Count what waits as lost, and hand none of it over."""
        self.lost += len(self.items)
        self.items.clear()
        self.held = 0

    def resolved(self) -> bool:
        return self.closed and self.ended and not self.running

    def state(self) -> HandlerState:
        counts = {"calls": self.calls, "dropped": self.dropped, "raw_dropped": self.raw_dropped,
                  "late": self.late, "lost": self.lost, "failed": self.failed}
        return HandlerState(name=self.name, queue=self.queue, at_close=self.at_close,
                            raw=self.raw, waiting=len(self.items), waiting_bytes=self.held,
                            in_flight=len(self.running), slowest_ms=self.slowest_ms, **counts)


class Closing:
    """What a close left behind. ``lost`` is settled when the close returns. The rest follows
    the calls that were still running then, until each has ended."""

    __slots__ = ("_readers", "_lost", "_quiet")

    def __init__(self, readers: tuple[_Reader, ...], lost: int,
                 quiet: threading.Condition) -> None:
        self._readers = readers
        self._lost = lost
        self._quiet = quiet

    @property
    def lost(self) -> int:
        """Records that waited and were never handed to a handler."""
        return self._lost

    @property
    def in_flight(self) -> int:
        """Calls that had started before the close and have not ended."""
        with self._quiet:
            return sum(len(self._calls(reader)) for reader in self._readers)

    @property
    def resolved(self) -> bool:
        """Every such call has ended, and every mailbox's thread with it."""
        with self._quiet:
            return self._done()

    @property
    def names(self) -> tuple[str, ...]:
        """The listenings that have not resolved. Where a session closed, those with a call
        still running for it."""
        with self._quiet:
            return tuple(reader.name for reader in self._readers
                         if not self._settled(reader, None))

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until it has resolved. False when *timeout* seconds pass first. Where a
        session closed, a thread that waits from inside one of that session's calls is not
        kept waiting for its own, which could not end meanwhile."""
        me = threading.get_ident()
        with self._quiet:
            return self._quiet.wait_for(lambda: self._done(me), timeout)

    def _done(self, me: int | None = None) -> bool:
        return all(self._settled(reader, me) for reader in self._readers)

    def _calls(self, reader: _Reader) -> list[tuple[int, int]]:
        """The calls of *reader* this close follows."""
        return reader.running

    def _settled(self, reader: _Reader, me: int | None) -> bool:
        return reader.resolved()


class _SessionClosing(Closing):
    """What the close of a session left behind: the calls readers' threads were inside for
    its records. No more start once it has closed, and no listening closes with it."""

    __slots__ = ("_session",)

    def __init__(self, readers: tuple[_Reader, ...], quiet: threading.Condition,
                 session: int) -> None:
        super().__init__(readers, 0, quiet)
        self._session = session

    def _calls(self, reader: _Reader) -> list[tuple[int, int]]:
        return [call for call in reader.running if call[1] == self._session]

    def _settled(self, reader: _Reader, me: int | None) -> bool:
        return all(thread == me for thread, _ in self._calls(reader))


class Listening:
    """One handler's registration with a feed."""

    __slots__ = ("_feed", "_reader")

    def __init__(self, feed: EventFeed, reader: _Reader) -> None:
        self._feed = feed
        self._reader = reader

    @property
    def name(self) -> str:
        return self._reader.name

    def state(self) -> HandlerState:
        """This listening's own counts, whether it is open or closed."""
        return self._feed._state_of(self._reader)

    def close(self, deadline_s: float = 5.0) -> Closing:
        """Stop deliveries to the handler.

        A mailbox that drops counts what waits as lost and returns at once. One that drains
        goes on handing records over until it is empty or *deadline_s* seconds have passed,
        and what is left then is lost. A call that is still running is neither: the
        ``Closing`` stays unresolved until it ends. A second close gives the same ``Closing``.

        Raises:
            RuntimeError: The handler closed its own listening from inside its call.
        """
        return self._feed._close(self._reader, deadline_s)


class EventFeed:
    """The sessions that publish and the handlers that listen."""

    #: The most bytes that wait in one mailbox: its records, each with its ``Heard``, and the
    #: lines it keeps. A mailbox of 4,096 records stays inside it when every one is the
    #: heaviest sighting its class allows, so sightings meet the bound on records first.
    #: Lines, and the records that carry what a whole line did, meet this one, and a board
    #: that floods them cannot grow a slow listener past it.
    #:
    #: The count is an upper bound on memory and is not exact. A record that waits in
    #: several mailboxes is one object and is counted in each. Beside what waits, a mailbox
    #: holds the one record its handler has been handed, which was inside this bound while
    #: it waited.
    MAILBOX_BYTES: typing.ClassVar[int] = 8 * 1024 * 1024

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: Told when a mailbox empties, a call ends or a close settles.
        self._quiet = threading.Condition(self._lock)
        #: The lock of each open session, by its number. A session's records are published
        #: under it, one at a time.
        self._open: dict[int, threading.RLock] = {}
        self._highest: int | None = None
        #: Each listening that is open or whose close has not resolved, in registration order.
        self._readers: tuple[_Reader, ...] = ()
        self._stopped = False
        self._shut: Closing | None = None

    def open(self, session: int) -> None:
        """Let a session publish.

        Raises:
            ValueError: The number is not above every number opened before.
            RuntimeError: The feed has shut down.
        """
        if type(session) is not int:
            raise TypeError("a session is a whole number")
        with self._lock:
            if self._stopped:
                raise RuntimeError("the feed has shut down")
            if self._highest is not None and session <= self._highest:
                # A number used twice would let a late record pass for the new session's.
                raise ValueError("a session's number is above every number opened before")
            self._highest = session
            self._open[session] = threading.RLock()

    def close(self, session: int) -> Closing:
        """End a session at once, and wait for nothing.

        From here no new record is admitted for it. One published for it reaches nobody and
        is counted late, and one whose publish is under way goes on to no further handler
        and into no mailbox. ``publish`` looks for the session under the lock this takes, so
        nothing is admitted in between, and whoever closes a session where it gives up the
        session's source needs no check of its own before it publishes.

        A record admitted before, which waits in a mailbox, follows that mailbox's policy:
        one that drains still hands it to its handler, and one that drops counts it late.
        A call that a reader's thread is inside for the session goes on. The ``Closing``
        follows those calls and nothing else, and ``wait`` on it returns once no handler on
        a reader's thread is running for the session. A caller that holds a lock such a
        handler may ask for waits after it has released that lock. No mailbox is waited
        for, and nothing is counted lost. A session that is not open is left alone, and
        closing one again gives a ``Closing`` that follows the same calls.
        """
        with self._lock:
            self._open.pop(session, None)
            inline = tuple(reader for reader in self._readers if not reader.queue)
            return _SessionClosing(inline, self._quiet, session)

    def on(self, handler: Callable[..., object], *types: type[Event], name: str, queue: int = 0,
           at_close: AtClose | None = None, raw: bool = False,
           ports: frozenset[str] | None = None, exclude_firmware: frozenset[str] = frozenset(),
           exclude_rogue: bool = False) -> Listening:
        """Register one handler.

        With ``queue=0`` the handler runs on the reader's thread, and may name only classes
        under ``BoardSaid``. With a queue it has a mailbox of that many records and a thread
        of its own, takes the classes it names or every record when it names none, and says
        with *at_close* what becomes of the records that wait at a close. It is called with
        the record and its ``Heard``, and with the line as well when *raw* is true.

        *ports* selects exact port names, including later sessions on those ports. None
        takes every port. *exclude_firmware* skips named firmware and *exclude_rogue* skips
        access points marked rogue. Selections are immutable data. A record outside them
        never enters this listening's mailbox or counts against it, even when late.

        A mailbox holds at most *queue* records and at most ``MAILBOX_BYTES`` of records
        and lines together. For a record there is no room for, the oldest go until there
        is, and ``dropped`` counts each. A record too heavy for an empty mailbox is not
        taken, and ``dropped`` counts it. A line is kept only for a handler that asked. A
        line there is no room for is not kept and lets no record go: its record is handed
        over with None for the line, and ``raw_dropped`` counts it. A handler on the
        reader's thread is called with the whole line, whatever its length.

        Raises:
            ValueError: The registration breaks one of those rules.
            RuntimeError: The feed has shut down.
        """
        if not callable(handler):
            raise TypeError("a handler is called with a record and its Heard")
        if not isinstance(name, str) or not name:
            raise ValueError("a listening has a name")
        if type(queue) is not int or queue < 0:
            raise ValueError(f"{name}: queue is a whole number from 0")
        if at_close is not None and not isinstance(at_close, AtClose):
            raise ValueError(f"{name}: at_close is AtClose.DRAIN or AtClose.DROP")
        if queue == 0:
            # The hierarchy decides, with no list of classes kept here: a sighting on a
            # reader's thread would let a slow listener hold the port.
            if not types or not all(isinstance(kind, type) and issubclass(kind, BoardSaid)
                                    and not issubclass(kind, Sighting) for kind in types):
                raise ValueError(f"{name} has no mailbox, so it names classes under BoardSaid "
                                 "and nothing else. A mailbox takes the rest")
            if at_close is not None:
                raise ValueError(f"{name} names at_close and has no mailbox to close")
        else:
            if not all(isinstance(kind, type) and issubclass(kind, Event) for kind in types):
                raise ValueError(f"{name} names something that is not under Event")
            if at_close is None:
                raise ValueError(f"{name} has a mailbox and names no at_close for it")
        selection = _Selection(ports, exclude_firmware, exclude_rogue)
        reader = _Reader(handler, types, name, queue, at_close, bool(raw), self._lock, selection)
        with self._lock:
            if self._stopped:
                raise RuntimeError("the feed has shut down")
            if queue:
                threading.Thread(target=self._work, args=(reader,), name=f"feed {name}",
                                 daemon=True).start()
            self._readers = (*self._readers, reader)
        return Listening(self, reader)

    def publish(self, event: Event, heard: Heard, raw: str) -> None:
        """Deliver one record from its session.

        What a board says of itself goes to its handlers on this thread, in the order they
        registered. The record is then put in each mailbox that takes it, which never waits:
        a mailbox with no room lets its oldest records go and counts them. A record for a
        session that is not open goes to nobody, and each handler it was for counts it late.
        A handler that raises is counted as failed and logged by name, and stops no other.

        Raises:
            TypeError: The record, its ``Heard`` or the line is of another kind. Nothing is
                delivered.
        """
        if not isinstance(event, Event) or not isinstance(heard, Heard):
            raise TypeError("publish takes a record and its Heard")
        if not isinstance(raw, str):
            raise TypeError("publish takes the line as text")
        said = isinstance(event, BoardSaid) and not isinstance(event, Sighting)
        with self._lock:
            if self._stopped:
                return
            session = self._open.get(heard.session)
            readers = tuple(reader for reader in self._readers
                            if (reader.queue or said) and reader.selection.takes(event, heard))
            if session is None:
                for reader in readers:
                    if not reader.closed and reader.takes(event):
                        reader.late += 1
                return
        with session:
            for reader in readers:
                if reader.queue:
                    continue
                with self._lock:
                    if not self._reaches(reader, event, heard):
                        continue
                    reader.begin(heard.session)
                self._deliver(reader, [event, heard, raw])
            # Which classes a mailbox takes never changes, so this needs no lock.
            if not any(reader.queue and reader.takes(event) for reader in readers):
                return
            # Weighed once for every mailbox, and not under the lock they share.
            weight = _weight((event, heard))
            with self._lock:
                for reader in readers:
                    if reader.queue and self._reaches(reader, event, heard):
                        reader.put(event, heard, raw, weight)

    def handlers(self) -> tuple[HandlerState, ...]:
        """The state of each listening that is open or whose close has not resolved, in the
        order they registered."""
        with self._lock:
            return tuple(reader.state() for reader in self._readers)

    def in_handler(self) -> bool:
        """Whether the calling thread is inside a call of one of this feed's handlers, on a
        reader's thread or on a mailbox's. Whoever is about to wait for those calls asks
        first, since from inside one of them the wait would be for itself."""
        with self._lock:
            return self._inside(self._readers)

    def idle(self, timeout: float | None = None) -> bool:
        """Wait until no mailbox holds a record and no handler is inside a call. False when
        *timeout* seconds pass first.

        Raises:
            RuntimeError: A handler asked from inside its own call, which never ends the wait.
        """
        with self._lock:
            self._not_inside(self._readers, "wait for the feed to fall idle")
            return self._quiet.wait_for(self._is_idle, timeout)

    def shutdown(self, deadline_s: float = 5.0) -> Closing:
        """Stop every put, then close every listening at once under one deadline.

        The ``Closing`` it returns sums what the listenings lost and the calls still running.
        Afterwards ``on`` and ``open`` raise, ``publish`` does nothing, and a second shutdown
        gives the same ``Closing``.

        Raises:
            RuntimeError: A handler shut the feed down from inside its own call.
        """
        patience = max(0.0, deadline_s)
        with self._lock:
            if not self._stopped:
                readers = self._readers
                self._not_inside(readers, "shut the feed down")
                self._stopped = True
                lost = self._end(readers, patience)
                self._shut = Closing(readers, lost, self._quiet)
                self._quiet.notify_all()
            else:
                # Shut down already. Where another thread is still at it, what was lost is not
                # settled until it has done.
                self._quiet.wait_for(lambda: self._shut is not None)
            return self._shut

    def _state_of(self, reader: _Reader) -> HandlerState:
        with self._lock:
            return reader.state()

    def _close(self, reader: _Reader, deadline_s: float) -> Closing:
        patience = max(0.0, deadline_s)
        with self._lock:
            self._not_inside((reader,), "close its own listening")
            if not reader.closed:
                self._end((reader,), patience)
            else:
                # Closed already. Where another thread is still closing it, what was lost is
                # not settled until it has done.
                self._quiet.wait_for(lambda: reader.closing is not None)
            return reader.closing

    def _not_inside(self, readers: tuple[_Reader, ...], act: str) -> None:
        if self._inside(readers):
            raise RuntimeError(f"a handler cannot {act} from inside its own call")

    @staticmethod
    def _inside(readers: tuple[_Reader, ...]) -> bool:
        """Whether the calling thread is inside a call of one of *readers*. The lock is
        held. A listening stays listed until its last call has ended, so the feed's own
        list misses no call."""
        me = threading.get_ident()
        return any(me == thread for reader in readers for thread, _ in reader.running)

    def _is_idle(self) -> bool:
        return not any(reader.items or reader.running for reader in self._readers)

    def _reaches(self, reader: _Reader, event: Event, heard: Heard) -> bool:
        """Whether the record goes to *reader* now. The session is looked at again for each
        handler: a handler before it may have closed it, and so may another thread, which
        does not wait for this one. The lock is held."""
        if reader.closed or not reader.takes(event):
            return False
        if heard.session not in self._open:
            reader.late += 1
            return False
        return True

    def _changed(self, reader: _Reader) -> None:
        """Wake whoever waits on the feed, and stop listing a listening whose close has
        resolved. The lock is held."""
        if reader.resolved():
            self._readers = tuple(kept for kept in self._readers if kept is not reader)
        self._quiet.notify_all()

    def _end(self, readers: tuple[_Reader, ...], patience: float) -> int:
        """Close each of *readers* that is open, all under one deadline of *patience* seconds,
        and give the count of what was lost. The lock is held, and let go while a mailbox is
        waited for."""
        closing = [reader for reader in readers if not reader.closed]
        for reader in closing:
            reader.closed = True
            if reader.at_close is not AtClose.DRAIN:
                reader.let_go()
            reader.wake.notify()

        def settled() -> bool:
            # A mailbox that drains is waited for until its thread has left. One that drops is
            # waited for only until its thread has seen the close, which a thread held inside
            # a call cannot.
            return all(reader.ended or (reader.at_close is AtClose.DROP and reader.running)
                       for reader in closing)

        self._quiet.wait_for(settled, patience)
        for reader in closing:
            reader.let_go()
            reader.closing = Closing((reader,), reader.lost, self._quiet)
            self._changed(reader)
        return sum(reader.lost for reader in closing)

    def _work(self, reader: _Reader) -> None:
        """The life of a mailbox's thread: hand over what waits, one record at a time, until
        the mailbox is closed and empty."""
        try:
            while True:
                with self._lock:
                    call = self._next(reader)
                    if call is None:
                        return
                    reader.begin(call[1].session)
                self._deliver(reader, call)
        finally:
            with self._lock:
                reader.ended = True
                self._changed(reader)

    def _next(self, reader: _Reader) -> list | None:
        """Wait for the record this mailbox's thread hands over next, and give it with its
        ``Heard`` and its line as ``_deliver`` takes them. None once the mailbox is closed
        and empty. The lock is held, and let go while it waits."""
        while True:
            while not reader.items:
                if reader.closed:
                    return None
                reader.wake.wait()
            item = reader.items.popleft()
            reader.held -= item[3]
            if reader.at_close is AtClose.DROP and item[1].session not in self._open:
                reader.late += 1
                self._quiet.notify_all()
                # The wait for the next record holds nothing of this one, its line least of all.
                del item
                continue
            return list(item[:3])

    def _deliver(self, reader: _Reader, call: list) -> None:
        """Call the handler once, with no lock held, and count how the call went. *call* is
        the record, its ``Heard`` and its line, and is empty afterwards. The caller has
        listed the call in ``running``."""
        failed = False
        mine = (threading.get_ident(), call[1].session)
        began = time.perf_counter()
        try:
            if reader.raw:
                reader.handler(*call)
            else:
                reader.handler(*call[:2])
        except Exception as error:
            failed = True
            # A handler's own message may quote the record or the line, so the log gets the
            # kind of fault and where it rose, and neither the message nor the traceback.
            log.error("feed handler %s raised %s at %s", reader.name, type(error).__name__,
                      _raised_at(error))
        finally:
            # A mailbox's thread would else hold the last line it handed over for as long as
            # nothing more came. It is let go before the call counts as ended.
            del call[:]
            took_ms = (time.perf_counter() - began) * 1000.0
            with self._lock:
                reader.running.remove(mine)
                if failed:
                    reader.failed += 1
                reader.slowest_ms = max(reader.slowest_ms, took_ms)
                self._changed(reader)
