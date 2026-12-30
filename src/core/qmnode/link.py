"""Links to Quartermaster nodes: one for each serial port a person opens as a node's.

A link asks the board who it is, keeps it in contact, hands its records to the registry and its
sightings to the feed, and tells whoever sent a command how the board answered it.

Every line a link writes goes through :meth:`DeviceManager.send_text`, the question that names
the port among them, so a port at a Dead Man's Switch prompt is sent nothing. Only the board's
own checksummed identity names a port a node's, and only its first acknowledgment on this
connection makes the link ready: what it reported before that is counted and not passed on.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from src.core.action_resolver import FailedWrite, failed_write
from src.core.device_manager import BeforeWrite, Origin, SendRefused
from src.core.port_arbitration import (
    PortArbiter,
    PortBusy,
    PortLease,
    PortUnavailable,
    serial_released,
)
from src.core.qmnode import wire
from src.core.serial_handler import PortInUse, SerialConnection
from src.core.stop_order import Admission
from src.protocols import resolve_protocol_name
from src.protocols.quartermaster_node import HELLO, NAME, command_line, is_hello

log = logging.getLogger(__name__)

#: The speed of a node's own USB port and of its first UART.
BAUD = 921600
#: How long a board has to say who it is.
HELLO_WAIT_S = 1.5
#: A board not written to for this long is greeted, so it knows the app is still there.
IDLE_HELLO_S = 10.0
#: A link that read no marked line for this long is closed.
SILENT_S = 35.0
#: How long a caller waits for a board's answer unless it says otherwise.
ANSWER_S = 3.0
#: A command not answered in this time is given up as unanswered.
UNANSWERED_S = 10.0
TICK_S = 1.0
#: The connection owner a link holds its port under when its opener names none.
OWNER = "scanners"
#: What a hub passes on to a board it reaches by radio.
RELAYED_COMMANDS = ("HELLO", "PLAN", "IDENT", "LED", "REBOOT")

NOT_AVAILABLE = "Scanner node links are not available."
NO_ROUTE = "No open link reaches that board."
NOT_RELAYED = "A board reached through a hub takes only HELLO, PLAN, IDENT, LED and REBOOT."
NOT_A_LINE = "That command cannot be put on the board's line."
NOT_ANSWERED = "The board did not answer."
LINK_CLOSED = "The link was closed before the board answered."
MAY_NOT_HAVE_GONE = "The line may not have reached the board."
NOT_WRITTEN = "The line was not written."

_HELLO_LINE = command_line(HELLO)
# A hub passes on for the boards it admitted, 17 at most. The rest of the room is for a hub
# whose list changed while the link was open.
_MOST_RELAYED = 32
_NATIVE_USB = ("303A", "1001")
_USB_BRIDGES = (("10C4", "EA60"), ("1A86", "55D4"), ("1A86", "7523"), ("1A86", "55D3"))


class Ticket:
    """One command sent to a board, and how the board answered it.

    ``state`` is ``waiting`` until the answer is known. Then it is ``ok`` or ``err`` with the
    board's own word in ``detail``, ``unsent`` when nothing was written, or ``unanswered`` when
    no acknowledgment came. A board reached through a hub (``via``) is answered for twice: the
    hub says whether it passed the command on (``passed_on``), and only the board's own answer,
    or the hub's refusal, settles the ticket.

    The command's arguments are not kept: one of them can be a key.
    """

    def __init__(self, node_id: str, command: str, *, port: str = "", via: str = "",
                 sent_at: float | None = None, asked: float = 0.0) -> None:
        self.node_id = node_id
        self.command = command
        self.port = port
        self.via = via
        self.sent_at = sent_at
        self.state = "waiting"
        self.detail = ""
        self.passed_on: bool | None = None
        self.answered_at: float | None = None
        self._asked = asked
        self._settled = threading.Event()

    @property
    def done(self) -> bool:
        return self._settled.is_set()

    @property
    def ok(self) -> bool:
        return self.state == "ok"

    def wait(self, timeout: float = ANSWER_S) -> str:
        """Wait up to *timeout* seconds for the answer, and give the state as it then stands."""
        self._settled.wait(timeout)
        return self.state

    def to_json(self) -> dict:
        return {"node_id": self.node_id, "command": self.command, "port": self.port,
                "via": self.via, "state": self.state, "detail": self.detail,
                "passed_on": self.passed_on, "sent_at": self.sent_at,
                "answered_at": self.answered_at}

    def _settle(self, state: str, detail: str, at: float | None = None) -> Ticket:
        if not self.done:
            self.state, self.detail, self.answered_at = state, detail, at
            self._settled.set()
        return self

    def _never_written(self, why: str) -> Ticket:
        """The line did not go. A wait that was cancelled before that called it unanswered."""
        self.state, self.detail, self.answered_at = "unsent", why, None
        self._settled.set()
        return self


@dataclass
class _Link:
    port: str
    owner: str
    conn: Any
    opened_at: float
    #: Monotonic: when a marked line was last read, and when a line was last written.
    heard: float
    said: float
    lease: PortLease
    bound: Any = None
    io: threading.Lock = field(default_factory=threading.Lock)
    node_id: str = ""
    state: str = "opening"
    running: bool = False
    last_heard_at: float | None = None
    hello_due: bool = False
    #: Why the watcher is to close this link, set where the port cannot be closed: a port's
    #: reader thread cannot close its own port.
    closing: str = ""
    counter: Callable | None = None
    records: int = 0
    damaged: int = 0
    held_back: int = 0
    seq_lost: int = 0
    restarts: int = 0
    #: The next number expected from each sender: "" is the port's own board.
    expected: dict[str, int] = field(default_factory=dict)
    relayed: set[str] = field(default_factory=set)
    waiting: list[Ticket] = field(default_factory=list)
    contact: threading.Event = field(default_factory=threading.Event)


def _refusal(reason: str) -> dict:
    return {"ok": False, "reason": reason}


def _owed(ticket: Ticket) -> bool:
    """Whether an answer for *ticket* can still come: its own, or its hub's, which can come
    after the board's and must not be taken for the next command's."""
    return not ticket.done or bool(ticket.via and ticket.passed_on is None)


def _usb_kind(device: Any) -> str:
    ids = (getattr(device, "vid", "").upper(), getattr(device, "pid", "").upper())
    if ids == _NATIVE_USB:
        return "native"
    return "bridge" if ids in _USB_BRIDGES else ""


class QmLinks:
    """Every open link, by port. There is one in the app."""

    def __init__(self, device_manager, ingestor, hub, audit, registry, feed, *,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 hello_wait_s: float = HELLO_WAIT_S, tick_s: float | None = TICK_S) -> None:
        """*registry* and *feed* are the node registry and the node feed, or a function that
        gives one: it is called when a person first opens a port, because the registry reads
        the saved nodes when it is made and building the app reads no setting.

        *tick_s* None starts no watcher thread: the caller runs :meth:`pump` itself."""
        self._manager = device_manager
        self._arbiter = getattr(device_manager, "port_arbiter", None) or PortArbiter()
        self._ingestor = ingestor
        self._hub = hub
        self._audit = audit
        self._registry = registry
        self._feed = feed
        self._clock = clock
        self._wall = wall
        self._hello_wait_s = hello_wait_s
        self._tick_s = tick_s
        self._lock = threading.RLock()
        self._links: dict[str, _Link] = {}
        self._closings: deque[dict] = deque(maxlen=10)
        self._opening: dict[str, threading.Thread] = {}
        self._opened = threading.Condition(self._lock)
        self._closed = False
        self._listeners: dict[object, Callable] = {}
        self._observing = False
        #: What stops the watcher thread that runs now, or None when none runs.
        self._watching: threading.Event | None = None
        self.listener_errors = 0

    def candidates(self) -> list[dict]:
        """The ports that may hold a node, a board's own USB port first: by their USB identity,
        which proves nothing, or by a name the port already has. A port named another firmware
        is left out. ``in_use`` is a port something else in the app holds open, a GPS receiver's
        for one: :meth:`open_port` leaves it alone."""
        if self._manager is None:
            return []
        with self._lock:
            linked = set(self._links)
        found = []
        for device in self._manager.list_devices():
            named = resolve_protocol_name(device.firmware)
            usb = _usb_kind(device)
            if named not in (None, NAME) or not (usb or named == NAME):
                continue
            conn = self._manager.get_connection(device.port)
            found.append({
                "port": device.port, "usb": usb, "named": named == NAME,
                "linked": device.port in linked,
                "in_use": device.port not in linked and bool(conn is not None
                                                             and conn.is_connected),
            })
        return sorted(found, key=lambda row: (row["usb"] != "native", row["port"]))

    def open_port(self, port: str, owner: str) -> dict:
        """Open *port* as a node's and ask the board who it is. *owner* is the tag the port is
        held under, as for ``DeviceManager.open_connection``.

        Gives ``{"ok": True}`` with the link as :meth:`links` shows it, also for a port that is
        linked already, or ``{"ok": False, "reason": words}`` when
        something else holds it open, when it is named another firmware, when the manager
        refused the question (a gate), or when no node answered within :data:`HELLO_WAIT_S`.
        """
        with self._lock:
            if callable(self._registry):
                self._registry = self._registry()
            if callable(self._feed):
                self._feed = self._feed()
        if self._manager is None or self._ingestor is None or self._registry is None:
            return _refusal(NOT_AVAILABLE)
        with self._lock:
            if self._closed:
                return _refusal(NOT_AVAILABLE)
            if port in self._opening:
                return _refusal(f"{port} is already being opened.")
            link = self._links.get(port)
            if link is not None:
                if link.closing:
                    return _refusal(f"{port} has not been released.")
                return {"ok": True, **self._shown(link)}
            try:
                lease = self._arbiter.reserve(port, require_unbound=True)
            except (PortBusy, PortUnavailable, ValueError) as error:
                return _refusal(str(error))
            self._opening[port] = threading.current_thread()
        try:
            answer = self._open(port, owner or OWNER, lease)
        finally:
            with self._opened:
                del self._opening[port]
                if port not in self._links:
                    lease.close()
                self._opened.notify_all()
        self.record("qm_node_link_open", port=port, opened=answer["ok"])
        return answer

    def _open(self, port: str, owner: str, lease: PortLease) -> dict:
        device = self._manager.get_device(port)
        if device is None:
            return _refusal(f"No device is registered on {port}.")
        named = resolve_protocol_name(device.firmware)
        if named not in (None, NAME):
            return _refusal(f"{port} is named another firmware, so it is not asked as a scanner "
                            "node. Clear that name in Devices first.")
        held = self._manager.get_connection(port)
        if held is not None and held.is_connected:
            return _refusal(f"{port} is already open in another part of the app. Disconnect it "
                            "there first.")
        try:
            with lease.access():
                conn = self._manager.open_connection(port, BAUD, owner)
        except PortInUse:
            return _refusal(PortInUse.message)
        except Exception:  # noqa: BLE001 -- the serial layer refused the open
            return _refusal(f"{port} could not be opened.")
        now = self._clock()
        link = _Link(port, owner, conn, self._wall(), heard=now, said=now, lease=lease)
        with self._lock:
            self._links[port] = link
        try:
            return self._greet(link, named)
        except BaseException:
            self._close(link, "Opening the scanner link failed.")
            raise

    def _greet(self, link: _Link, named: str | None) -> dict:
        port, conn = link.port, link.conn

        def release(reason: str) -> dict:
            if not self._close(link, reason):
                return _refusal(f"{reason} Release of {port} is still pending.")
            return _refusal(reason)

        if not conn.is_connected:
            return release(f"{port} could not be opened.")
        if hasattr(self._manager, "bind"):
            link.bound = self._manager.bind(port)
            if link.bound is None or link.bound.conn is not conn:
                return release(f"The connection on {port} changed.")

        def count(line: str) -> None:
            kind, origin = wire.line_kind(line)
            with self._lock:
                if self._links.get(port) is link:
                    self._registry.count_line(port, kind, origin)

        link.counter = count
        conn.on_line(count)
        if named is None:
            refused = self._ask_who(link)
            if refused:
                return release(refused)
            if not self._manager.set_firmware(port, NAME):
                return release(f"{port} answered as a scanner node, but could not be named one.")

        with self._lock:
            link.state = "connecting"
            if not self._observing:
                self._ingestor.add_event_observer(self._on_event)
                self._observing = True
            self._watch()
        self._publish("opened", link)
        # The first acknowledgment has to come through the parser the port has now.
        went, words = self._write(link, _HELLO_LINE, Origin.PERSON)
        if not went:
            return release(words)
        link.contact.wait(self._hello_wait_s)
        if link.closing:
            # A twin, which only the watcher or this thread can close, or a link already closed.
            self._close(link, link.closing)
            return _refusal(link.closing)
        with self._lock:
            return {"ok": True, **self._shown(link)}

    def _ask_who(self, link: _Link) -> str:
        """Ask the board on *port* who it is. Gives "" when it answered with a node's identity,
        whole and checksummed, or why the port is no node's."""
        port, conn = link.port, link.conn
        answered = threading.Event()
        unsupported = False

        def listen(line: str) -> None:
            nonlocal unsupported
            if wire.unsupported_identity(line):
                unsupported = True
                answered.set()
            elif is_hello(line):
                answered.set()

        conn.on_line(listen)
        try:
            self._send_line(link, _HELLO_LINE, Origin.PERSON)
            if answered.wait(self._hello_wait_s):
                if unsupported:
                    return (f"{port} is a scanner node with firmware this app cannot read. "
                            "Update its firmware.")
                return ""
            return f"No scanner node answered on {port}."
        except SendRefused as refusal:
            return str(refusal)
        except Exception as failure:  # noqa: BLE001 -- the serial layer's: its receipt says what went
            if failed_write(failure) is FailedWrite.MAY_HAVE_GONE:
                return f"{port} could not be asked: {MAY_NOT_HAVE_GONE.lower()}"
            return f"{port} could not be asked. {NOT_WRITTEN}"
        finally:
            conn.remove_line_callback(listen)

    def close_port(self, port: str) -> dict:
        """Close the link on *port* and release the port."""
        with self._opened:
            opening = self._opening.get(port)
            if opening is threading.current_thread():
                return _refusal(f"{port} is still being opened.")
            self._opened.wait_for(lambda: port not in self._opening)
            link = self._links.get(port)
        if link is None:
            return _refusal(f"No link is open on {port}.")
        if not self._close(link, "closed"):
            return _refusal(f"{port} has not been released. Try closing the link again.")
        self.record("qm_node_link_close", port=port)
        return {"ok": True, "port": port}

    def _close(self, link: _Link, reason: str) -> bool:
        with self._lock:
            if self._links.get(link.port) is not link:
                return link.state == "closed"
            unanswered, link.waiting = link.waiting, []
            link.state, link.closing = "closing", link.closing or reason
        link.contact.set()
        for ticket in unanswered:
            ticket._settle("unanswered", LINK_CLOSED)
        with link.io:
            with self._lock:
                if self._links.get(link.port) is not link:
                    return True
            try:
                current = self._manager.get_connection(link.port)
                if current is link.conn:
                    if self._manager.close_connection(link.port, link.owner) is False:
                        return False
                elif not serial_released(link.conn):
                    return False
                if self._manager.get_connection(link.port) is not None:
                    return False
                if isinstance(link.conn, SerialConnection) and not serial_released(link.conn):
                    return False
            except Exception:  # noqa: BLE001 -- keep ownership until a retry confirms release
                log.warning("Scanner port release could not be confirmed")
                return False
            if link.counter is not None:
                link.conn.remove_line_callback(link.counter)
            with self._lock:
                self._registry.disconnect(link.port)
                reason = link.closing
                self._closings.append(dict(port=link.port, node_id=link.node_id, at=self._wall(),
                                           reason="Closed here." if reason == "closed" else reason))
                del self._links[link.port]
                link.state = "closed"
                link.lease.close()
        self._publish("closed", link, reason)
        return True

    def closings(self) -> list[dict]:
        with self._lock:
            return [row.copy() for row in self._closings]

    def links(self) -> list[dict]:
        """Every open link: ``port``, ``owner``, ``node_id`` ("" until the board said it),
        ``state`` (opening, connecting, ready or closing), ``running``, ``opened_at`` and
        ``last_heard_at`` (UTC seconds), ``records``, ``damaged``, ``held_back`` (sightings
        before the first acknowledgment), ``seq_lost``, ``restarts``, ``relayed`` (the boards a
        hub on this port reaches) and ``waiting`` (commands not yet answered)."""
        with self._lock:
            return [self._shown(link) for link in self._links.values()]

    @staticmethod
    def _shown(link: _Link) -> dict:
        return {
            "port": link.port, "owner": link.owner, "node_id": link.node_id,
            "state": link.state, "running": link.running, "opened_at": link.opened_at,
            "last_heard_at": link.last_heard_at, "records": link.records,
            "damaged": link.damaged, "held_back": link.held_back, "seq_lost": link.seq_lost,
            "restarts": link.restarts, "relayed": sorted(link.relayed),
            "waiting": sum(not ticket.done for ticket in link.waiting),
        }

    def reach(self, node_id: str) -> dict | None:
        """How a command would get to *node_id* now, or None when no open link reaches it:
        ``port``, ``via`` (the hub's id, "" for a board on its own port), ``state`` of the link,
        and ``running``, which is None for a board behind a hub: its hub reports only itself."""
        with self._lock:
            route = self._route(node_id)
            if route is None:
                return None
            link, relayed = route
            return {"port": link.port, "via": link.node_id if relayed else "",
                    "state": link.state, "running": None if relayed else link.running}

    def _route(self, node_id: str) -> tuple[_Link, bool] | None:
        if not node_id:
            return None
        for link in self._links.values():
            if not link.closing and link.node_id == node_id:
                return link, False
        for link in self._links.values():
            if not link.closing and node_id in link.relayed:
                return link, True
        return None

    def on_record(self, callback: Callable) -> Callable[[], None]:
        """Call ``callback(port, source, record, received_at)`` for every whole record of a
        linked port, once the registry has taken it. *source* is the registry's ``SourceRef``
        for the board that made the record, or None before the port's board said who it is. It
        runs on the port's reader thread, so it must not block or write to a board. Gives the
        function that ends it."""
        token = object()
        with self._lock:
            self._listeners[token] = callback

        def forget() -> None:
            with self._lock:
                self._listeners.pop(token, None)

        return forget

    def record(self, action: str, **details: Any) -> None:
        """Put *action* in the activity log. Only a person's own act is recorded, from the
        request that asked for it. No argument of a command belongs in *details*."""
        if self._audit is None:
            return
        try:
            self._audit(action, **details)
        except Exception:  # noqa: BLE001 -- a log that cannot be written stops no command
            log.warning("A scanner link act could not be recorded")

    def send(self, node_id: str, command: str, *args: Any, origin: Origin,
             before_write: BeforeWrite | None = None, stopped: Admission | None = None) -> Ticket:
        """Send *command* to the board *node_id* and give the ticket its answer settles.

        A board on its own port gets the line as it is. A board its hub reaches by radio gets it
        through the hub's ``TO``, and takes only :data:`RELAYED_COMMANDS`. A board answers by a
        command's name alone, so answers are matched to tickets in the order of sending.
        *before_write* is asked right before the write and may refuse it (``DeviceManager.send``).
        *stopped* is the place of the request that asked: a stop since then, for every board or
        for the port the line goes to, refuses the write.
        Nothing is recorded here, and no argument is kept: the caller that knows who asked
        records the act by its name.
        """
        name = str(command).removeprefix("#")
        with self._lock:
            route = self._route(node_id)
        if route is None:
            return Ticket(node_id, name)._settle("unsent", NO_ROUTE)
        link, relayed = route
        if stopped is not None:
            before_write = stopped.before_write(link.port, before_write)
        ticket = Ticket(node_id, name, port=link.port, via=link.node_id if relayed else "",
                        sent_at=self._wall(), asked=self._clock())
        if relayed and name not in RELAYED_COMMANDS:
            return ticket._settle("unsent", NOT_RELAYED)
        try:
            given = tuple(str(arg) for arg in args)
            line = command_line("TO", node_id, name, *given) if relayed else command_line(
                name, *given)
        except ValueError:
            return ticket._settle("unsent", NOT_A_LINE)
        went, words = self._write(link, line, origin, ticket, before_write)
        if not went:
            with self._lock:
                link.waiting = [other for other in link.waiting if other is not ticket]
            return ticket._never_written(words)
        with self._lock:
            if words and not ticket.done:
                ticket.detail = words
        return ticket

    def _send_line(self, link: _Link, line: str, origin: Origin,
                   before_write: BeforeWrite | None = None) -> None:
        if self._manager.get_connection(link.port) is not link.conn:
            raise SendRefused(LINK_CLOSED)
        options = {"bound": link.bound} if link.bound is not None else {}
        if before_write is not None:
            options["before_write"] = before_write
        with link.lease.access():
            self._manager.send_text(link.port, line, origin=origin, **options)

    def _write(self, link: _Link, line: str, origin: Origin,
               ticket: Ticket | None = None,
               before_write: BeforeWrite | None = None) -> tuple[bool, str]:
        """Write *line* to the link's port. Gives whether it may have reached the board, and
        words for a person when it did not, or may not have."""
        try:
            with link.io:
                with self._lock:
                    if link.closing or self._closed or self._links.get(link.port) is not link:
                        return False, LINK_CLOSED
                    if ticket is not None:
                        # Answers may arrive before send_text returns.
                        self._give_up(link)
                        link.waiting.append(ticket)
                self._send_line(link, line, origin, before_write)
        except SendRefused as refusal:
            return False, str(refusal)
        except Exception as failure:  # noqa: BLE001 -- the serial layer's: its receipt says what went
            if failed_write(failure) is not FailedWrite.MAY_HAVE_GONE:
                return False, NOT_WRITTEN
            link.said = self._clock()
            return True, MAY_NOT_HAVE_GONE
        link.said = self._clock()
        return True, ""

    def _give_up(self, link: _Link) -> None:
        """Settle the commands of *link* that went unanswered too long. Called with the lock."""
        now = self._clock()
        young = []
        for ticket in link.waiting:
            if now - ticket._asked >= UNANSWERED_S:
                ticket._settle("unanswered", NOT_ANSWERED)
            elif _owed(ticket):
                young.append(ticket)
        link.waiting = young

    def _answered(self, link: _Link, sender: str, ack: wire.Ack, at: float) -> None:
        """Give *ack* to the oldest command it can answer. Called with the lock."""
        for ticket in link.waiting:
            if not sender and ack.command == "TO" and ticket.via and ticket.passed_on is None:
                ticket.passed_on = ack.ok
                if not ack.ok:
                    ticket._settle("err", ack.detail, at)
                break
            if (not ticket.done and ticket.command == ack.command
                    and sender == (ticket.node_id if ticket.via else "")):
                ticket._settle("ok" if ack.ok else "err", ack.detail, at)
                break
        link.waiting = [ticket for ticket in link.waiting if _owed(ticket)]

    def _on_event(self, event: Any, port: str) -> None:
        frame = wire.parse(event.raw)
        if frame is None:
            return
        at = self._wall()
        with self._lock:
            link = self._links.get(port)
            if link is None or link.closing or link.state == "opening":
                return
            # A marked line shows the board is there, damaged or not.
            link.heard, link.last_heard_at = self._clock(), at
        try:
            record = wire.decode(frame)
        except ValueError:
            with self._lock:
                link.damaged += 1
            self._registry.apply(port, frame, at)
            return

        relayed = isinstance(record, wire.Relayed)
        sender, inner = (record.origin, record.record) if relayed else ("", record)
        own = not relayed
        with self._lock:
            if own and isinstance(inner, wire.Hello):
                first = next((other.port for other in self._links.values()
                              if other is not link and other.node_id == inner.node_id), "")
                if first:
                    # The registry is not told: it would move the board to this port.
                    link.closing = (f"{port} is the same board as {first}. The link on {first} "
                                    "is kept.")
                    link.contact.set()
                    return
            restarted = self._counted(link, sender, inner)
        source = self._registry.apply(port, record, at)

        sighting = isinstance(inner, (wire.WifiSeen, wire.BleSeen))
        became_ready = False
        with self._lock:
            link.records += 1
            if relayed or (isinstance(inner, wire.Member) and inner.link != "lost"):
                member = sender or inner.node_id
                if member in link.relayed or len(link.relayed) < _MOST_RELAYED:
                    link.relayed.add(member)
            elif isinstance(inner, wire.Member):
                link.relayed.discard(inner.node_id)
            if restarted and own:
                # The board knows nothing of this link any more: it is greeted again, and what
                # it reports waits for its acknowledgment as on a new connection.
                link.restarts += 1
                link.state, link.running, link.hello_due = "connecting", False, True
            if own and isinstance(inner, (wire.Hello, wire.Status)):
                link.running = inner.state == "run"
                if isinstance(inner, wire.Hello):
                    link.node_id = inner.node_id
                    # An identity with no acknowledgment before it is the board's own, at its
                    # start or while idle: the greeting it has not answered is sent again.
                    link.hello_due = link.state != "ready"
            if isinstance(inner, wire.Ack):
                self._answered(link, sender, inner, at)
                if own and link.state != "ready":
                    link.state, link.hello_due, became_ready = "ready", False, True
            ready = link.state == "ready"
            if ready and link.node_id:
                # Not at the acknowledgment alone: the identity after it can show a twin.
                link.contact.set()
            if sighting and not ready:
                link.held_back += 1
            listeners = tuple(self._listeners.values())

        if restarted:
            self._publish("restarted", link, node_id=sender or link.node_id)
        if became_ready:
            self._publish("ready", link)
        if sighting and ready and source is not None and self._feed is not None:
            self._feed.on_record(source, frame, at)
        for listener in listeners:
            try:
                listener(port, source, record, at)
            except Exception:  # noqa: BLE001 -- one listener's fault must not stop the port's lines
                with self._lock:
                    self.listener_errors += 1

    @staticmethod
    def _counted(link: _Link, sender: str, record: Any) -> bool:
        """Count the lines lost before *record* of *sender*, and say whether the sender started
        its numbers again: it restarted. Called with the lock."""
        seq = getattr(record, "seq", None)
        if seq is None:
            return False
        expected = link.expected.get(sender)
        if expected is None and sender and len(link.expected) > _MOST_RELAYED:
            return False
        link.expected[sender] = (seq + 1) & 0xFFFFFFFF
        if expected is None:
            return False
        lost, restarted = wire.seq_gap(expected, seq)
        link.seq_lost += lost
        return restarted

    def _publish(self, event: str, link: _Link, reason: str = "", node_id: str = "") -> None:
        if self._hub is not None:
            self._hub.publish("status", {
                "service": "qm_links", "event": event, "port": link.port,
                "node_id": node_id or link.node_id, "reason": reason})

    def pump(self) -> None:
        """One pass over the open links. A link whose port closed, or that read no marked line
        for :data:`SILENT_S`, is closed. A command nobody answered is given up. A board not
        written to for :data:`IDLE_HELLO_S`, or one that restarted, is greeted: a step of the
        link a person opened, which the manager still refuses at a gate, and then the link is
        closed with the manager's words."""
        with self._lock:
            links = [link for link in self._links.values() if link.port not in self._opening]
        for link in links:
            now = self._clock()
            with self._lock:
                self._give_up(link)
            if link.closing:
                self._close(link, link.closing)
            elif self._manager.get_connection(link.port) is not link.conn or (
                    not link.conn.is_connected):
                self._close(link, f"{link.port} was closed or unplugged.")
            elif now - link.heard >= SILENT_S:
                self._close(link, f"{link.port} sent nothing for {SILENT_S:.0f} seconds.")
            elif link.hello_due or now - link.said >= IDLE_HELLO_S:
                link.hello_due = False
                went, words = self._write(link, _HELLO_LINE, Origin.STEP)
                if not went:
                    self._close(link, words)

    def _watch(self) -> None:
        """Start the watcher unless one runs. Called with the lock."""
        if self._tick_s is None or self._watching is not None:
            return
        self._watching = stop = threading.Event()
        threading.Thread(target=self._run, args=(stop,), name="qm-links", daemon=True).start()

    def _run(self, stop: threading.Event) -> None:
        """Run :meth:`pump` every tick until *stop* is set or the last link has closed."""
        while not stop.wait(self._tick_s):
            try:
                self.pump()
            except Exception:  # noqa: BLE001 -- the next pass still has to run
                log.warning("A pass over the scanner links failed")
            with self._lock:
                if self._watching is stop and not self._links:
                    self._watching = None
                    return

    def cancel_all(self) -> None:
        """Stop waiting for every answer. The links stay open."""
        with self._lock:
            waiting = [ticket for link in self._links.values() for ticket in link.waiting]
            for link in self._links.values():
                link.waiting = []
        for ticket in waiting:
            ticket._settle("unanswered", "The wait was cancelled.")

    def close(self) -> None:
        """Close every link and stop reading the boards' records."""
        with self._opened:
            self._closed = True
            self._opened.wait_for(lambda: not self._opening)
            if self._watching is not None:
                self._watching.set()
                self._watching = None
            links = list(self._links.values())
        pending = [link.port for link in links if not self._close(link, "closed")]
        with self._lock:
            if self._observing:
                self._ingestor.remove_event_observer(self._on_event)
                self._observing = False
        if pending:
            raise RuntimeError("Scanner ports still held: " + ", ".join(pending))


def build(ctx) -> QmLinks:
    return QmLinks(ctx.device_manager, ctx.ingestor, ctx.hub, ctx.audit,
                   lambda: ctx.service("node_registry"), lambda: ctx.service("node_feed"))
