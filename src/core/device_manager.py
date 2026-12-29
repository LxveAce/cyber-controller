"""Registry and shared connections for serial devices."""

from __future__ import annotations

import copy
import inspect
import itertools
import logging
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from enum import Enum
from types import GetSetDescriptorType
from typing import Any, Callable, Iterator

import serial.tools.list_ports
from serial.tools.list_ports_common import ListPortInfo

from src.core import serial_handler
from src.core.deadman_auth import (
    ERASE_ASKED,
    MOST_WRONG,
    REFUSED,
    UNLOCKED,
    EraseAsked,
    GateNotShowing,
    GateWatch,
    RelayGateMemory,
)
from src.core.drivers import driver_for
from src.core.port_arbitration import PortArbiter, desktop_ports
from src.core.serial_handler import (
    CANNOT_CARRY,
    NotSent,
    NotSentReason,
    SerialConnection,
    WriteDisposition,
    WriteReceipt,
)
from src.core.stop_order import StopOrder
from src.models.device import BoardType, Device

log = logging.getLogger(__name__)

DeviceCallback = Callable[[Device], None]
# Check immediately before delivery and return the callback for a completed write.
BeforeWrite = Callable[[], Callable[[], None]]

#: How long after a port opens, or after its gate lifts, a Dead Man's Switch prompt is given to
#: show before the port is reported or probed. A board prints the prompt as it boots.
GATE_SETTLE_SECONDS = 1.5

#: The key that stops what runs at a board's command line. Every text path refuses it, because a
#: byte below 0x20 could carry a command of its own. In a run, a line made only of it is that
#: many presses (:func:`presses_in`).
CTRL_C = "\x03"
#: The most presses one write carries. A Flipper's ``subghz tx_from_file`` of a RAW file looks
#: for a press three times before it ends, and only presses already waiting are found: three in
#: one write end it, where one ends one of its repeats.
MOST_PRESSES = 3


def presses_in(line: str) -> int:
    """How many presses of Ctrl+C *line* is in a run: its length when it is made only of
    :data:`CTRL_C`, else 0, for a line of text."""
    return 0 if line.strip(CTRL_C) else len(line)


def as_shown(line: str) -> str:
    """*line* of a run as the activity log shows it: ``Ctrl+C`` for each press, joined by a
    space, and any other line as it is."""
    return " ".join(["Ctrl+C"] * presses) if (presses := presses_in(line)) else line


#: What identify says of a port with a Flipper's USB identity whose command line did not answer.
FLIPPER_SILENT = (
    "This port has a Flipper Zero's USB identity, but its command line did not answer. It may "
    "be in USB-UART bridge mode, or in use by qFlipper.")

#: What identify says when such a port did not answer and its DTR line went from high to low:
#: what may have happened, and how the person gets the board back.
FLIPPER_SILENT_AFTER_AN_ANSWER = (
    "This Flipper Zero answered earlier on this connection, but its command line did not answer "
    "now. It may be busy with a command, in USB-UART bridge mode, or in use by another program. "
    "The app treats it as an unknown board again and has set its DTR line low, so a command it "
    "was running may have ended. It takes lines from the app again once it answers Identify, or "
    "once you mark it as a Flipper Zero.")
FLIPPER_SILENT_DTR_STILL_HIGH = (
    FLIPPER_SILENT + " The app asked the port to set its DTR line low, but the port reports its "
    "last accepted DTR setting as high. A command may still be running.")

#: What identify says when a newer identify of the port started before it ended.
IDENTIFY_OVERTAKEN = "Another identify of this port started after this one and took its place."

#: What identify adds to its note when its answer ended the proof the connection held.
PROOF_ENDED = ("The app no longer holds proof that {port} runs {firmware}. Press Identify again "
               "while nothing else prints on it.")

#: What a person is told of what went to a Flipper whose DTR line was low (see ``send_text``).
#: Firmware from 1.3 on reads nothing from the port while DTR is low. Older firmware reads and
#: runs it all the same, and only its answers wait for DTR.
FLIPPER_LINE_LOW = (
    "The Flipper's command line was not open on {port} when this was sent, because the port's "
    "DTR line was low. A Flipper on firmware 1.3 or later has not run it, and whether it runs it "
    "once the command line opens is not known. A Flipper on older firmware may have run it "
    "without answering. Press Identify while the Flipper is idle, or mark the board as a "
    "Flipper Zero, to open the command line. Before you send this again, check on the Flipper "
    "whether it already ran.")


class Origin(Enum):
    """Who decided that a line should be written to a board. Every send names one.

    A board with a Dead Man's Switch gate counts wrong passwords and erases itself after too
    many, and at its prompt almost any line is a wrong password. A gate that printed its prompt
    before the port opened is silent, so the app cannot tell it from an idle board. That is why
    the app writes on its own initiative only to a board it has identified on this connection.
    """

    #: A person's own act: a typed command, a button, a broadcast they started.
    PERSON = "person"
    #: A step of a run a person started: a macro's, a mission's, a survey's. It goes where a
    #: person's own line goes, but for a board whose gate lifted with nothing typed, until a
    #: person sends it a line themselves.
    STEP = "step"
    #: A person's line to several boards at once: a broadcast, an intent, STOP ALL. It goes
    #: where a person's own line goes, but it is no line they sent that one board (see STEP).
    BROADCAST = "broadcast"
    #: The app's own initiative: a routing rule that fires, a timer, a device event.
    AUTOMATIC = "automatic"
    #: The probe straight after a connect, for a person who turned that setting on.
    IDENTIFY_ON_CONNECT = "identify-on-connect"


#: What a person is told of a gate in doubt, first: why the app cannot tell whether the board
#: is at it, and why it sends the board nothing.
IN_DOUBT = (
    "{port} printed the Dead Man's Switch prompt while it was running {names}, which prints what "
    "other devices send. A device nearby may have sent that prompt as a name, or {port} may be at "
    "its gate. The app cannot tell, so it sends {port} nothing: at a real gate every line counts "
    "as a wrong password, and the gate erases the board after {most} wrong ones.")
#: And last: what takes the gate away (``GateWatch``), and what a person can do until then.
TAKEN_AWAY = ("The app takes the gate away by itself when {port} prints a line that is not one "
              "of the gate's own. Until then, unplug {port} to stop it.")
RELAY_GATE = (
    "{port} printed a Dead Man's Switch gate line. A nearby device can write lines on an "
    "LxveNode's port, so the app cannot be sure what the board behind it said. The app keeps "
    "this guard. If the board itself shows it is unlocked, disconnect the node and connect it "
    "again to clear this guard. An automatic link drop keeps the guard only while this app runs "
    "and the node returns on the same port name. After an app restart or on another port name, "
    "check the board itself before sending. "
    "An older gate that accepts only a bare password may count this app's unlock line as "
    "wrong; unlock it at the board. The far board may still be transmitting. Use the board "
    "itself to stop it.")
RELAY_ERASE = (
    "{port} printed a question asking for the password to erase. A nearby device can write "
    "that line on an LxveNode's port, so the app cannot be sure the board behind it asked. "
    "The app sends no further unlock on this connection, because the password could "
    "erase the board. Check the board itself. "
    "Disconnect and reconnect the node to clear this guard after the board is safe. A returned "
    "guard is kept only while this app runs and the node returns on the same port name; after "
    "an app restart or on another port name, check the board itself before sending. The far "
    "board may still be transmitting; use the board itself to stop it.")
RELAY_STOP_HELD = (
    "STOP ALL was not sent to the board behind {port}. It may still be transmitting. Use the "
    "board itself to stop it. The app keeps a returned guard only while this app runs and the "
    "node returns on the same port name. After an app restart or on another port name, check "
    "the board itself before sending. Disconnect and connect the node after checking it.")

RELAY_NOT_SHOWING = (
    "The app cannot tell whether the board behind {port} is waiting at its Dead Man's Switch "
    "prompt. This unlock was not sent.")

#: What the account of a board says when its stop was held back at a gate in doubt.
STOP_HELD = (
    IN_DOUBT + " So the stop was NOT sent to {port}, and it may still be transmitting. "
    + TAKEN_AWAY)


def stop_held(port: str, doubt: tuple[str, ...]) -> str:
    """What a person is told of a stop that was held back at the gate of *port*, in doubt for
    *doubt*."""
    return STOP_HELD.format(port=port, names=" and ".join(doubt), most=MOST_WRONG)


@dataclass
class Stop:
    """One board's lines from STOP ALL, or a disarm: what makes a board stop. A run makes one
    and hands it to each of its sends. Like every write, they go to no board at its Dead Man's
    Switch gate, in doubt (``GateWatch.doubt``) or sure: a real gate erases the board after as
    few as one wrong line. What differs is what the run says of a board it held back."""

    #: ``stop_order.STOP_ALL`` or ``stop_order.DISARM``. A stop that does not say stands in for
    #: neither.
    kind: str = ""
    #: What the gate's doubt named when a line of the run was held back at it, else empty.
    held: tuple[str, ...] = ()
    #: The place the press took in the manager's ``stop_order``. Without one the stop always goes.
    since: int | None = None
    #: Whether the line in hand is the run's last.
    last: bool = True
    #: Whether nothing was written because a stop written after the press covers it.
    covered: bool = False


class PortState(Enum):
    """What is established about the board on an open port."""

    #: Open. Nothing is proven. Silence, errors and ordinary-looking text prove nothing.
    UNKNOWN = "unknown"
    #: A Dead Man's Switch prompt or refusal was seen. It wins over the other two.
    GATED = "gated"
    #: A probe on this connection drew an answer only that firmware gives.
    IDENTIFIED = "identified"


class SendRefused(Exception):
    """Nothing was written to the device. The message says why in plain words."""


@dataclass(frozen=True, slots=True)
class Presses:
    """Ctrl+C pressed *count* times in one write, with nothing after the presses.

    Raises:
        ValueError: *count* is not an ``int`` from 1 to :data:`MOST_PRESSES`. A ``bool`` is not a
            count. This is raised where the value is made, before any port is looked at.
    """

    count: int

    def __post_init__(self) -> None:
        if type(self.count) is not int or not 1 <= self.count <= MOST_PRESSES:
            raise ValueError(
                f"Ctrl+C is pressed 1 to {MOST_PRESSES} times in one write, not {self.count!r}.")


class Refusal(Enum):
    """Who said no to a write of which no byte left the computer."""

    #: The board is at its Dead Man's Switch gate, or may be. The result's ``doubt`` holds what
    #: the gate's doubt named.
    GATE = "gate"
    #: The manager's own rules, the state of the port, the message itself or the caller's own
    #: check: no connection, not the connection the run was started on, not identified, no
    #: channel for this message, a character the line cannot carry, a run that was stopped
    #: first.
    DECLINED = "declined"
    #: The connection: its port took none of the write, or it refused the write before the port
    #: for its own reason (``Refused.reason``), such as a connection that is not open, a link
    #: whose frame is too short for it or whose key can seal no more.
    FAILED = "failed"
    #: The app failed before the write began: a check the caller asked for right before it, or
    #: the app's own work to get there, raised.
    APP_FAILED = "app_failed"


class WriteResult:
    """What came of one write to a board: :class:`Refused`, :class:`Delivered` or
    :class:`Uncertain`. Exactly one of ``refused``, ``delivered`` and ``uncertain`` is true, and
    ``disposition`` says which in the words the serial layer and the browser already use.

    A result is not a yes or a no. Testing one as a boolean raises ``TypeError``, so a line that
    reads ``if not manager.send(...)`` fails the first time it runs.
    """

    __slots__ = ()

    def __new__(cls, *args: Any, **kwargs: Any) -> WriteResult:
        if cls is WriteResult:
            raise TypeError("A WriteResult is made as Refused, Delivered or Uncertain.")
        return super().__new__(cls)

    @property
    def disposition(self) -> WriteDisposition:
        return self._DISPOSITION

    @property
    def refused(self) -> bool:
        """No byte left the computer."""
        return self.disposition is WriteDisposition.DEFINITELY_NOT_WRITTEN

    @property
    def delivered(self) -> bool:
        """The computer wrote every byte to the port. Nothing is claimed about the board."""
        return self.disposition is WriteDisposition.HOST_WRITE_COMPLETE

    @property
    def uncertain(self) -> bool:
        """Some or all of it may have left."""
        return self.disposition is WriteDisposition.DELIVERY_UNCERTAIN

    def __bool__(self) -> bool:
        raise TypeError("A WriteResult is not a yes or a no. Read refused, delivered or "
                        "uncertain.")


@dataclass(frozen=True)
class Refused(WriteResult):
    """No byte of the write left the computer.

    Raises:
        ValueError: A doubt on a refusal that is not a gate's, or a reason on a refusal that is
            not the connection's own.
    """

    _DISPOSITION = WriteDisposition.DEFINITELY_NOT_WRITTEN

    refusal: Refusal
    #: Plain words for a person: why nothing was sent. Always the app's own: the words of a
    #: refusal of the app's, or the manager's for any other failure. Never the message, a
    #: failure's own text, or a name the board's output gave, which travels in ``doubt``.
    words: str
    #: What the gate's doubt named (``GateWatch.doubt``), for a run that reports a board it held
    #: back. Empty for a gate the app is sure of.
    doubt: tuple[str, ...] = ()
    #: The failure behind it, for the log. Not shown.
    cause: BaseException | None = None
    #: Why the connection refused it before the port, when it did: ``CANNOT_CARRY`` is declined,
    #: every other reason failed.
    reason: NotSentReason | None = None

    def __post_init__(self) -> None:
        if self.doubt and self.refusal is not Refusal.GATE:
            raise ValueError("Only a gate's refusal carries a doubt.")
        if self.reason is None:
            return
        if type(self.reason) is not NotSentReason:
            raise TypeError("A refusal's reason is a NotSentReason.")
        if self.refusal is not _REFUSAL_FOR.get(self.reason, Refusal.FAILED):
            raise ValueError("A connection's reason goes only with its own kind of refusal.")


#: The refusal a connection's reason makes, where it is not ``FAILED``.
_REFUSAL_FOR = {NotSentReason.CANNOT_CARRY: Refusal.DECLINED}


@dataclass(frozen=True)
class Delivered(WriteResult):
    """The computer wrote every byte to the port. Nothing is claimed about the board."""

    _DISPOSITION = WriteDisposition.HOST_WRITE_COMPLETE

    #: False only for a board whose command line opens while the port's DTR line is high, when
    #: the line was low as the write went (see :data:`FLIPPER_LINE_LOW`).
    line_open: bool


@dataclass(frozen=True)
class Uncertain(WriteResult):
    """Some or all of the write may have left the computer."""

    _DISPOSITION = WriteDisposition.DELIVERY_UNCERTAIN

    #: Plain words for a person: that the line may have gone. Always the manager's own, never
    #: the message or a failure's own text.
    words: str
    #: The failure behind it, for the log. Not shown.
    cause: BaseException | None = None


#: How a person gets a board's prompt back without spending a try, and what that risks.
RESET_BOARD = (
    "Press the board's reset button: its prompt comes back and no try is used. If it has an "
    "arming switch, leave that armed, or the board erases itself as it starts.")
#: Why nothing was sent to a board whose Dead Man's Switch gate is in doubt (``GateWatch.doubt``).
GATE_IN_DOUBT = IN_DOUBT + " " + TAKEN_AWAY
#: A gate that is up with no prompt the app read on the link as it is: what the app knows of it,
#: and what a person can do. The board may be waiting there, or not.
_MASK_UNCERTAIN = (
    "A line from {port} could not be read safely. The app cannot tell whether this board is "
    "at its Dead Man's Switch prompt.", "Disconnect and connect again to start fresh.")
_LINK_CHANGED = (
    "{port} has not shown a new Dead Man's Switch prompt since the link changed.",
    "Wait for the board's next output. Disconnect and connect again if it stays silent.")
GATE_MASK_UNCERTAIN = " Nothing was sent. ".join(_MASK_UNCERTAIN)
GATE_LINK_CHANGED = " Nothing was sent. ".join(_LINK_CHANGED)


class PortGated(SendRefused):
    """The board is waiting at its Dead Man's Switch gate. Only an unlock may be written, and
    not even that while the gate asks to confirm an erase, which the words say first. *doubt*
    is the gate's doubt, which they say then. ``own_words`` are the same words with no name in
    them that the board's output gave: they say "something" where the words name the doubt."""

    def __init__(self, port: str, *, erase_asked: bool = False,
                 doubt: tuple[str, ...] = (), relay: bool = False, uncertain: bool = False,
                 awaiting_prompt: bool = False) -> None:
        own_words = None
        if uncertain:
            words = GATE_MASK_UNCERTAIN.format(port=port)
        elif awaiting_prompt:
            words = GATE_LINK_CHANGED.format(port=port)
        elif relay:
            words = (RELAY_ERASE if erase_asked else RELAY_GATE).format(port=port)
            words += " This command was not sent."
        elif erase_asked:
            words = (f"{port} is asking for its password to confirm an erase. Nothing was sent. "
                     "Restart the board to get its unlock prompt back.")
        elif doubt:
            words = GATE_IN_DOUBT.format(port=port, names=" and ".join(doubt), most=MOST_WRONG)
            own_words = GATE_IN_DOUBT.format(port=port, names="something", most=MOST_WRONG)
        else:
            words = (f"{port} is waiting at its Dead Man's Switch prompt. Nothing was sent. "
                     "Unlock the board first.")
        super().__init__(words)
        self.doubt = doubt
        self.own_words = own_words or words


def gate_is_sure(watch: GateWatch) -> bool:
    """Whether the app is sure that the board of the gate *watch* holds is at it: it read a
    line of the gate on the link as it is, and knows of nothing but the board that could have
    printed it. A gate that is up without that is a possible one: the board may be waiting
    there, or not. Every write is refused at both alike."""
    return watch.sure and not watch.mask_uncertain and not watch.awaiting_link_prompt


def gate_refusal(watch: GateWatch) -> PortGated:
    """The refusal of a line at the gate *watch* holds, in the words of what the app knows of
    that gate. Named by the port whose gate it is: a node link's is its gateway's."""
    return PortGated(watch.port, erase_asked=watch.erase_asked, doubt=watch.doubt,
                     relay=watch.relay, uncertain=watch.mask_uncertain,
                     awaiting_prompt=watch.awaiting_link_prompt)


def gate_why(watch: GateWatch) -> str:
    """Why the app is not sure of the gate *watch* holds, and what a person can do, for the
    gate's card. For a board that asks to confirm an erase the words say that. Empty for a
    prompt the app is sure of."""
    if watch.relay:
        return (RELAY_ERASE if watch.erase_asked else RELAY_GATE).format(port=watch.port)
    for possible, words in ((watch.mask_uncertain, _MASK_UNCERTAIN),
                            (watch.awaiting_link_prompt, _LINK_CHANGED)):
        if possible:
            return " ".join(words).format(port=watch.port)
    if watch.doubt:
        return str(PortGated(watch.port, erase_asked=watch.erase_asked, doubt=watch.doubt))
    return ""


#: What a line for several boards is told of those at a gate, by what the app knows of each
#: gate: what it knows, then what a person can do, said for gates all of one kind and for gates
#: of several.
_GATES_KNOWN = {
    "prompt": ("{ports} is waiting at its Dead Man's Switch prompt.",
               "Unlock it or leave it out.", "Unlock {ports} or leave it out."),
    "erase": ("{ports} is asking for its password to confirm an erase.",
              "Restart the board to get its unlock prompt back, or leave it out.",
              "Restart {ports} to get its unlock prompt back, or leave it out."),
    "relay": ("{ports} printed a Dead Man's Switch gate line. A nearby device could have "
              "written it on a node's port, so the app cannot be sure whether the far board is "
              "waiting there.",
              "Check the board itself or leave that port out.",
              "Check the board behind {ports} itself or leave that port out."),
    "possible": ("{ports} may be at its Dead Man's Switch gate. The app has not seen a prompt "
                 "there that it can be sure of, so it cannot tell.",
                 "Leave it out, or check the board itself.",
                 "Leave {ports} out, or check the board itself."),
}


def gates_refusal(gates: Sequence[tuple[str, Mapping[str, Any] | None]], rest: str) -> str:
    """Why a line for several boards went to none of them: some are at a gate. *gates* pairs
    each such port with what the app says of its gate (``sure``, ``relay`` and ``erase_asked``
    are read), or with ``None`` for a gate that went while it was read. *rest* names what
    nothing was sent to. A possible gate is never said to be a prompt, and stops the line as a
    prompt does."""
    kinds: dict[str, list[str]] = {}
    for port, gate in gates:
        kind = ("possible" if gate is None else "relay" if gate.get("relay")
                else "possible" if not gate.get("sure") else
                "erase" if gate.get("erase_asked") else "prompt")
        kinds.setdefault(kind, []).append(port)
    found = [(kind, ", ".join(kinds[kind])) for kind in _GATES_KNOWN if kind in kinds]
    known = [_GATES_KNOWN[kind][0].format(ports=ports) for kind, ports in found]
    to_do = [_GATES_KNOWN[kind][1 if len(found) == 1 else 2].format(ports=ports)
             for kind, ports in found]
    return " ".join([*known, f"Nothing was sent to {rest}.", *to_do])


class PortRunning(SendRefused):
    """Another run of several lines holds the port (see :meth:`DeviceManager.hold`)."""

    def __init__(self, port: str) -> None:
        super().__init__(f"{port} is running another action. Nothing was sent.")


def _erase_refusal(port: str, *, relay: bool = False) -> SendRefused:
    if relay:
        return SendRefused(RELAY_ERASE.format(port=port) + " This unlock was not sent.")
    return SendRefused(
        f"{port} is asking for its password to confirm an erase. The password was not sent, "
        "because it would erase the board. Restart the board to get its unlock prompt back.")


def _not_showing_refusal(port: str, *, relay: bool = False,
                         unseen: bool = False) -> SendRefused:
    """*unseen* is for a gate the app knows from a refusal alone: the board waits there."""
    if relay:
        return SendRefused(RELAY_NOT_SHOWING.format(port=port))
    if unseen:
        return SendRefused(f"{port} refused a line as a wrong password, but the app has not seen "
                           f"its prompt, so the password was not sent. {RESET_BOARD}")
    return SendRefused(f"{port} is not waiting at a Dead Man's Switch prompt.")


class UnlockNotKnown(Enum):
    """How an unlock broke after its line may have reached the Dead Man's Switch gate, which
    counts a wrong password it read toward erasing its board."""

    #: The write of its line began and then failed.
    WRITE_BROKE = "write-broke"
    #: The whole line was written, and the app failed before it read the gate's answer.
    ANSWER_NOT_READ = "answer-not-read"
    #: The whole line was written, and the connection ended before the board answered it. The
    #: board may have taken the password, or not.
    NO_ANSWER = "no-answer"


class UnlockMayHaveCounted(Exception):
    """An unlock broke after its line may have reached the gate (*how*), so the app cannot tell
    whether the gate counted it. Its cause is the failure."""

    def __init__(self, how: UnlockNotKnown) -> None:
        super().__init__(how.value)
        self.how = how


#: Why the app wrote nothing on its own to a board whose gate the watch lifted with nothing
#: typed (``GateWatch.lifted_untyped``).
NOTHING_ON_ITS_OWN = (
    "{port} printed ordinary output after its Dead Man's Switch prompt, with nothing typed. In "
    "case it is at its gate after all, the app sends it nothing on its own on this connection. "
    "Nothing was sent.")

#: Why a step of a run went nowhere on such a connection before a person sent a line there.
STEPS_WAIT = (
    "{port} printed ordinary output after its Dead Man's Switch prompt, with nothing typed. In "
    "case it is at its gate after all, the steps of a macro, a mission or a survey are not sent "
    "to it until you send it a line yourself. Nothing was sent.")


class NotIdentified(SendRefused):
    """The app would have written to a board on its own initiative before identifying it."""

    def __init__(self, port: str) -> None:
        super().__init__(
            f"{port} has not been identified on this connection, so nothing was sent to it "
            "automatically. Press Identify for that board first.")


#: Why nothing was sent to a device that has no channel for a message of this kind.
NO_CHANNEL = "The device on {port} has no {channel} channel."

#: What :func:`_receipt_on` gives for a failure that carries no receipt at all.
_NO_RECEIPT = object()


def _receipt_on(failure: BaseException) -> object:
    """Read only the receipt on *failure* itself, where the serial layer puts one.

    An inherited value says nothing about this write. A class that hides the instance
    dictionary or supplies a receipt descriptor makes the receipt unreadable (``None``).
    Neither lookup runs failure code.
    """
    return _own(failure, "receipt")


def _not_sent_on(failure: BaseException) -> NotSent | None:
    """The account a connection put on *failure* itself of a write it refused before the port,
    read as :func:`_receipt_on` reads a receipt. Anything else in its place says nothing."""
    said = _own(failure, "not_sent")
    if type(said) is NotSent and type(said.reason) is NotSentReason and type(said.words) is str:
        return said
    return None


def _own(failure: BaseException, name: str) -> object:
    if type(inspect.getattr_static(failure, "__dict__", None)) is not GetSetDescriptorType:
        return None
    own = BaseException.__dict__["__dict__"].__get__(failure, BaseException).get(
        name, _NO_RECEIPT)
    if own is not _NO_RECEIPT:
        return own
    inherited = inspect.getattr_static(failure, name, _NO_RECEIPT)
    if (inherited is not _NO_RECEIPT
            and inspect.getattr_static(type(inherited), "__get__", None) is not None):
        return None
    return _NO_RECEIPT


#: What a person is told of a write the port was handed and failed before it took any of it.
PORT_TOOK_NONE = "The port failed before it took any of this. Nothing was sent."
#: ... of a failure in the app before the write began, which no byte can have followed.
NOT_BEGUN = "The app failed before this was written. Nothing was sent."
#: ... of a write that failed in a way that does not say whether any of it left.
MAY_HAVE_GONE = ("The write failed after it began. Some or all of it may have reached the "
                 "board.")


def _what_failed(failure: BaseException, receipt: object, *,
                 entered: bool = False) -> Refused | Uncertain:
    """What the write that raised *failure* came to, from *receipt*, which :func:`_receipt_on`
    read on it. A connection's own account of a refusal before the port (:func:`_not_sent_on`)
    decides when the failure carries no receipt or one that says the port took none: a receipt
    that says anything else is newer than any such account, since an adapter can raise one
    failure again from a later write. Then the receipt decides, and the failure's kind only
    when it carries neither.

    The serial layer gives a receipt to every failure raised once the port was handed the
    write. A failure with neither, from a write not known to have *entered* the connection, was
    raised before it when it is a refusal of this layer or a ``ValueError``, which is how a line
    with a character it cannot carry has always been refused. Once the write entered the
    connection, only its account or its receipt says that nothing went. Any other failure may
    have put the line on the board. Never raises."""
    said = _not_sent_on(failure)
    took_none = (type(receipt) is WriteReceipt
                 and receipt.disposition is WriteDisposition.DEFINITELY_NOT_WRITTEN)
    if said is not None and (receipt is _NO_RECEIPT or took_none):
        return Refused(_REFUSAL_FOR.get(said.reason, Refusal.FAILED), said.words, cause=failure,
                       reason=said.reason)
    if receipt is _NO_RECEIPT:
        if entered:
            return Uncertain(MAY_HAVE_GONE, failure)
        if isinstance(failure, PortGated):
            return Refused(Refusal.GATE, failure.own_words, failure.doubt, failure)
        if isinstance(failure, SendRefused):
            return Refused(Refusal.DECLINED, str(failure), cause=failure)
        if isinstance(failure, ValueError):
            return Refused(Refusal.DECLINED, CANNOT_CARRY, cause=failure)
    elif took_none:
        return Refused(Refusal.FAILED, PORT_TOOK_NONE, cause=failure)
    return Uncertain(MAY_HAVE_GONE, failure)


def _port_took_none(failure: BaseException) -> bool:
    """Whether the connection says that none of the write that raised *failure* reached the
    port: the serial layer's receipt says the port took none, or the connection refused it
    before the port for a reason of its own other than the line. Anything else in its place, or
    a receipt that cannot be read, proves nothing."""
    went = _what_failed(failure, _receipt_on(failure))
    return went.refused and went.refusal is Refusal.FAILED


def identify_on_connect_enabled() -> bool:
    """The Safety setting "Identify boards as soon as they connect". Off unless it is a literal
    true: a missing or damaged value never turns the probe on."""
    from src.config.settings import load_settings

    safety = load_settings().get("safety")
    return isinstance(safety, dict) and safety.get("identify_on_connect") is True


def connect_on_arrival_enabled() -> bool:
    from src.config.settings import load_settings

    safety = load_settings().get("safety")
    return isinstance(safety, dict) and safety.get("connect_on_arrival") is True


def _gate_said(watch: GateWatch) -> tuple:
    """What moves when the board of *watch*'s gate answers an unlock: it refuses with a line,
    asks before an erase, or prints on. The same prompt printed again moves nothing."""
    return (watch.gatings, watch.lifted_at, watch.notice, watch.attempts_left,
            watch.erase_asked)


@dataclass
class _Wire:
    """One serial connection this manager opened: its gate watch, the lock every write to it is
    made under, and whether a probe has proven what is on the other end."""

    conn: Any
    watch: GateWatch
    opened_at: float
    lock: Any
    #: The watch's gating count when a probe identified the board. A gate that shows afterwards
    #: voids it, so an unlocked board is unknown again until it is probed again.
    proven_at: int | None = None
    #: Counts the times the serial link dropped or returned on this connection object.
    epoch: int = 0
    #: ``time.monotonic()`` of the last such change.
    changed_at: float = 0.0
    #: The watch's gating count when a person's own line last went to the board. Equal to it
    #: once a person wrote there after the gate's last lift (see ``Origin.STEP``).
    person_at: int | None = None
    #: The ``epoch`` of the link on which a Flipper's command line answered a probe's word. The
    #: next probe to ask a Flipper forgets it as it asks.
    answered_on: int | None = None
    #: Taken to decide and set the DTR line and the line end. No write and no run holds it.
    line_lock: Any = field(default_factory=threading.Lock)
    #: The probe whose question to a Flipper holds the DTR line, from the write that raised it to
    #: its end.
    asker: _Probe | None = None
    #: The unlock line last written whole to this board, until the board answers it: the port
    #: it was asked for, its place among the unlock lines, and what the gate had said then.
    unanswered: tuple[str, int, tuple] | None = None
    #: Tells this connection from every other: its own counts start again when a port is opened
    #: again.
    number: int = field(default_factory=itertools.count(1).__next__)
    #: Unlock lines started on this connection. A gate can refuse one without a count of its own.
    unlocks: int = 0

    @property
    def standing(self) -> str:
        """The gate as a review found it (see :meth:`DeviceManager.gate_standing`)."""
        return repr((self.number, self.epoch, self.unlocks, *self.watch.standing))

    @property
    def state(self) -> PortState:
        if self.watch.gated:
            return PortState.GATED
        if self.proven_at is not None and self.proven_at == self.watch.gatings:
            return PortState.IDENTIFIED
        return PortState.UNKNOWN


# Raise DTR only for a user-selected Flipper or while its probe is pending or confirmed on this
# link. A later unanswered probe invalidates that confirmation. The Flipper USB-UART bridge
# passes DTR through, which can hold GPIO0 low on an ESP32.
def _dtr_for(dev: Device, wire: _Wire) -> bool:
    """Whether *wire*'s DTR line is held high when no question to a Flipper holds it (see
    ``_Wire.asker``): for a firmware that wants it, when a person chose that firmware or a
    Flipper's command line answered the last question it was asked on this link."""
    from src.protocols import holds_dtr_for

    return holds_dtr_for(dev.firmware) and (
        dev.firmware_forced or wire.answered_on == wire.epoch)


def _line_driver_result(conn: Any, requested: bool) -> str:
    """The host's last reported high setting is evidence only about the adapter."""
    try:
        high_taken = conn.dtr_taken
    except Exception:
        return "unreadable"
    if not isinstance(high_taken, bool):
        return "unreadable"
    if requested:
        return "accepted" if high_taken else "rejected"
    return "rejected" if high_taken else "unreadable"


def _names_a_node(firmware: str) -> bool | None:
    """How a port's gate is read by the *firmware* its record names: a node's (True), another
    firmware's (False), or no firmware named (None)."""
    from src.protocols import resolve_protocol_name

    return None if not firmware.strip() else resolve_protocol_name(firmware) == "lxvenode"


def _not_taken(wire: _Wire | None, conn: Any, firmware: str) -> bool:
    """Whether a name no person chose for *conn*'s port is not taken: *firmware* is another
    firmware than a node's, and the port showed itself a node on this connection, where a nearby
    device can write the answer that would name it."""
    return (wire is not None and wire.conn is conn and wire.watch.showed_node
            and _names_a_node(firmware) is False)


def can_choose_firmware(firmware: str) -> bool:
    """A web choice needs a line based protocol with a STOP ALL command."""
    from src.core.broadcast import BroadcastVerb, broadcast_capability
    from src.protocols import driver_type_for

    _, stop_row = broadcast_capability(firmware, BroadcastVerb.STOP_ALL)
    return driver_type_for(firmware) == "text-cli" and stop_row is not None


@dataclass(eq=False)
class _Probe:
    #: A newer identify of the same port started before this one ended.
    overtaken: bool = False


@dataclass(frozen=True)
class ConnectionBinding:
    """The connection a run of several sends was started on (see :meth:`DeviceManager.bind`)."""

    conn: Any
    wire: Any
    epoch: int


def usb_identity(device: Device) -> tuple[str, str, str]:
    return device.vid.upper(), device.pid.upper(), device.serial_number


@dataclass(frozen=True)
class BoardTarget:
    """The identity kept across a monitor close, staging and each new tool."""

    manager: DeviceManager
    port: str
    generation: int
    usb: tuple[str, str, str]
    bound: ConnectionBinding
    firmware: str | None = None

    def __call__(self) -> bool:
        try:
            current = next((d for d in self.manager.scan_ports() if d.port == self.port), None)
        except OSError:
            return False
        return (current is not None and usb_identity(current) == self.usb
                and self.manager.selection_is_current(self.port, self.generation))


@dataclass(frozen=True)
class FirmwareSelection:
    firmware: str
    forced: bool
    generation: int
    identified: bool


def _guess_board_type(info: ListPortInfo) -> BoardType:
    """Heuristic board-type guess from USB VID/PID and description."""
    vid = info.vid or 0
    desc = (info.description or "").lower()
    # Espressif VID
    if vid == 0x303A:
        if "s3" in desc:
            return BoardType.ESP32_S3
        if "s2" in desc:
            return BoardType.ESP32_S2
        if "c3" in desc:
            return BoardType.ESP32_C3
        return BoardType.ESP32
    # Silicon Labs CP210x (classic ESP32 / ESP8266 devkits)
    if vid == 0x10C4:
        return BoardType.ESP32
    # FTDI and CH340 are common on ESP32 boards.
    if vid in (0x0403, 0x1A86):
        return BoardType.ESP32
    # Flipper Zero, on ST's VID. Its firmware makes its USB serial number "flip_" and its name.
    # That is the one string of its own a scan gets on every system: Windows describes the port
    # in its own words, and some firmwares leave "Flipper" out of the product name.
    serial_number = (info.serial_number or "").lower()
    if vid == 0x0483 and ("flipper" in desc or serial_number.startswith("flip_")):
        return BoardType.FLIPPER_ZERO
    return BoardType.UNKNOWN


def _same_board(gone: Device, device: Device) -> bool:
    """Whether *device*, on a port that is there again, is known to be *gone*, the board that
    was on it: the same USB vendor, product and serial number. A port name alone is no board,
    and a board with no serial number cannot be told from another of its kind."""
    return bool(gone.serial_number) and (
        (gone.vid, gone.pid, gone.serial_number) == (device.vid, device.pid, device.serial_number))


class DeviceManager:
    """Manage serial devices and their shared connections. Devices can be registered
    manually. :class:`HotPlugMonitor` polls USB ports every *poll_interval* seconds and
    reports arrivals and removals.
    """

    def __init__(self, *, identify_on_connect: Callable[[], bool] | None = None,
                 probe_word: Callable[[], str] | None = None,
                 arbiter: PortArbiter = desktop_ports) -> None:
        self.port_arbiter = arbiter
        # Asked each time the connect probe wants to write to an unknown board.
        self._identify_on_connect = identify_on_connect or identify_on_connect_enabled
        # Makes the word a Flipper is asked with; the system's randomness unless a test hands
        # one in.
        self._probe_word = probe_word
        self._devices: dict[str, Device] = {}  # keyed by port
        # port -> the record of a board whose port the system no longer lists, kept while it may
        # still be sending (remove_device, gone=True) until the port is there again.
        self._gone: dict[str, Device] = {}
        self._held_relay_gates: dict[str, tuple[Device, RelayGateMemory]] = {}
        self._connections: dict[str, SerialConnection] = {}
        self._conn_owners: dict[str, set[str]] = {}  # port -> UI owners sharing the connection
        self._lock = threading.Lock()
        # Serialize opens per port. Otherwise two callers can create connections and leak the
        # first one. Other ports can open independently.
        self._build_locks: dict[str, threading.Lock] = {}
        self._firmware_locks: dict[str, threading.RLock] = {}
        self._firmware_generation: dict[str, int] = {}
        # Ports whose STOP ALL has more lines to come (see stop_with_more_lines()).
        self._more_stop_lines: set[str] = set()
        self._choice_before: dict[str, tuple[Device, Any, int, str]] = {}
        self._probe_tokens: dict[str, _Probe] = {}
        # port -> the serial connection this manager opened, with its gate watch and write lock.
        # A link injected through attach_connection is not a serial port and has no entry of its
        # own: a node link writes onto its gateway's port and answers to that port's entry.
        self._wires: dict[str, _Wire] = {}
        # The write lock for a connection with no serial port of its own behind it.
        self._unwired_lock = threading.RLock()
        # Ports a run of several lines holds (see hold()), and the word that a run let one go.
        self._held: set[str] = set()
        self._released = threading.Condition(self._lock)
        self._hold_owner: dict[str, int] = {}
        #: Which requests a person's stop overtakes.
        self.stop_order = StopOrder()
        # What a run holding a port is told when STOP ALL comes for that port, by port.
        self._hold_on_stop: dict[str, Callable[[], None]] = {}
        # How many STOP ALL requests are in progress for a port, by port.
        self._stopping: dict[str, int] = {}
        self._owed_stops: dict[str, dict] = {}
        self._owed_id = 0
        self._owed_sender: Callable[[dict], dict] | None = None
        self._owed_changed: Callable[[dict], None] | None = None
        self._stop_request = threading.local()
        self._owed_owner = threading.local()
        # port -> the place of its last unlock whose end decided what is kept, and how that one
        # broke after its line may have reached the gate, or None once the board answered it,
        # showed where it stands or a person put it aside (see unlocks_not_known). Kept while
        # the app runs, connected or not. The place is the count of unlock lines written to
        # any port, taken where each line is written.
        self._unlock_ends: dict[str, tuple[int, UnlockNotKnown | None]] = {}
        self._unlock_lines = 0

        self._callback_lock = threading.Lock()
        self._on_connected: list[DeviceCallback] = []
        self._on_arrived: list[DeviceCallback] = []
        self._on_disconnected: list[DeviceCallback] = []
        self._manual_disconnects: set[str] = set()
        self._arrival_notes: dict[str, str] = {}
        # The hub needs (port, conn) for both serial ports and injected links so scans reach the
        # shared pool regardless of who opened the connection.
        self._on_conn_opened: list = []
        # Firmware and forced-state changes update the Broadcast panel without polling.
        self._on_changed: list[DeviceCallback] = []
        # Fired with (port, command) after send_text wrote a command.
        self._on_command_sent: list = []
        self._on_command_writing: list = []
        # Asked by each port's gate watch through _prints_from_air. None: nothing is known.
        self._air_rule: Callable[[str], tuple[str, ...] | None] | None = None

        self._hotplug: HotPlugMonitor | None = None

    def on_device_connected(self, cb: DeviceCallback) -> None:
        with self._callback_lock:
            self._on_connected.append(cb)

    def on_device_arrived(self, cb: DeviceCallback) -> None:
        with self._callback_lock:
            self._on_arrived.append(cb)

    def remove_device_arrived_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_arrived, cb)

    def arrival_status(self, port: str) -> str:
        with self._lock:
            if port in self._manual_disconnects:
                return "Disconnected by hand. Connect manually or reconnect the device."
            if port in self._held:
                return "Port is held by another job. Connect manually when it finishes."
            if port in self._connections and self._connections[port].is_connected:
                return "Already connected."
            return ""

    def set_arrival_note(self, port: str, note: str) -> None:
        with self._lock:
            if note:
                self._arrival_notes[port] = note
            else:
                self._arrival_notes.pop(port, None)

    def arrival_note(self, port: str) -> str:
        with self._lock:
            return self._arrival_notes.get(port, "")

    def remove_device_connected_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_connected, cb)

    def on_device_disconnected(self, cb: DeviceCallback) -> None:
        with self._callback_lock:
            self._on_disconnected.append(cb)

    def remove_device_disconnected_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_disconnected, cb)

    def on_connection_opened(self, cb) -> None:
        """Call ``cb(port, conn)`` for a newly opened or attached connection so the hub
        can attach its TargetIngestor to every live port.
        """
        with self._callback_lock:
            self._on_conn_opened.append(cb)

    def remove_connection_opened_callback(self, cb) -> None:
        self._remove_callback(self._on_conn_opened, cb)

    def on_device_changed(self, cb: DeviceCallback) -> None:
        """Call ``cb(device)`` when :meth:`set_firmware` changes the firmware or forced
        flag so Broadcast can refresh without polling.
        """
        with self._callback_lock:
            self._on_changed.append(cb)

    def remove_device_changed_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_changed, cb)

    def on_command_sent(self, cb) -> None:
        """Register ``cb(port, command)`` fired after :meth:`send_text` wrote a command. The
        cross-comm hub uses this to keep each port's scan state in step with what was sent."""
        with self._callback_lock:
            self._on_command_sent.append(cb)

    def remove_command_sent_callback(self, cb) -> None:
        self._remove_callback(self._on_command_sent, cb)

    def on_command_writing(self, cb) -> None:
        """Register ``cb(port, command)`` called just before :meth:`send_text` writes a command,
        so before the board can answer it. A listener may return a function. It is called if
        the command was not written after all. The cross-comm hub uses this to tell a port's
        parser what the host sends."""
        with self._callback_lock:
            self._on_command_writing.append(cb)

    def remove_command_writing_callback(self, cb) -> None:
        self._remove_callback(self._on_command_writing, cb)

    def set_air_rule(self, rule: Callable[[str], tuple[str, ...] | None]) -> None:
        """Hand in ``rule(port)``, which each port's gate watch asks when the gate shows: the
        names of what the board on the port showed running that prints what other devices send,
        an empty tuple when it is known that nothing such runs, None when that is not known. The
        cross-comm hub hands in its ingestor's ``prints_from_air``. The last one handed in is
        asked."""
        with self._callback_lock:
            self._air_rule = rule

    def remove_air_rule(self, rule) -> None:
        """Take *rule* back if it is the one asked. Nothing is known then."""
        with self._callback_lock:
            if self._air_rule is rule:
                self._air_rule = None

    def _remove_callback(self, callbacks: list, cb) -> None:
        """Remove one exact registration without disturbing another consumer."""
        with self._callback_lock:
            for index, current in enumerate(callbacks):
                if current is cb:
                    del callbacks[index]
                    break

    def _callback_snapshot(self, callbacks: list) -> tuple:
        with self._callback_lock:
            return tuple(callbacks)

    def add_device(self, device: Device) -> None:
        """Add or update a device in the registry. A record put over another record of the port
        takes what that one saw run and whether it said armed, as if its connection ended."""
        with self.firmware_choice(device.port):
            with self._lock:
                old = self._devices.get(device.port)
                if old is not device:
                    self._probe_tokens.pop(device.port, None)
                    self._choice_before.pop(device.port, None)
                    self._firmware_generation[device.port] = (
                        self._firmware_generation.get(device.port, 0) + 1)
                    if old is not None:
                        old.connection_ended()
                        device.given_back(old, True)
                self._devices[device.port] = device
                self._give_back(device)
                held = self._held_relay_gates.get(device.port)
                if held is not None:
                    previous, memory = held
                    if (previous is device or _same_board(previous, device)
                            or not previous.serial_number or not device.serial_number):
                        self._held_relay_gates[device.port] = device, memory
                    else:
                        self._held_relay_gates.pop(device.port, None)
                wire = self._wires.get(device.port)
                if wire is not None:
                    wire.watch.use_record(self._relay_on_port(device.port))
        log.info("Device added: %s", device.display_name)

    def _relay_on_port(self, port: str) -> bool | None:
        """Read node, named plain, or unnamed without waiting on the reader thread."""
        device = self._devices.get(port)
        return None if device is None else _names_a_node(device.firmware)

    def _give_back(self, device: Device) -> None:
        """Give *device*, the record of the board on a port that is there again, what was kept
        of the board on it before the port went away. Call with the registry lock held."""
        gone = self._gone.pop(device.port, None)
        if gone is not None:
            device.given_back(gone, _same_board(gone, device))

    def remove_device(self, port: str, *, gone: bool = False,
                      expected: Device | None = None) -> Device | None:
        """Remove a device by port, closing its connection if open. *gone* says that the system
        no longer lists the port (the hot-plug monitor): the board may still be sending, on a
        battery, so what the app saw it run when its connection ended, and whether it said armed
        then, are kept for the port until it is there again (:meth:`list_gone`). A person
        removing a board takes that with it."""
        self._end_owed_stop(port, "The board left before STOP ALL was sent. Nothing was sent.")
        with self.firmware_choice(port):
            with self._lock:
                if expected is not None and self._devices.get(port) is not expected:
                    return None
                if gone:
                    self._manual_disconnects.discard(port)
                    self._arrival_notes.pop(port, None)
                self._probe_tokens.pop(port, None)
                self._choice_before.pop(port, None)
                self._firmware_generation[port] = self._firmware_generation.get(port, 0) + 1
                device = self._devices.pop(port, None)
                conn = self._connections.pop(port, None)
                wire = self._wires.pop(port, None)
                self._conn_owners.pop(port, None)  # a physical removal drops all owners
                self._gone.pop(port, None)
                if gone and device is not None:
                    memory = wire.watch.remember_relay_gate() if wire is not None else None
                    if memory is not None:
                        self._held_relay_gates[port] = device, memory
                    # Its connection may not have said it ended yet, and now it never will.
                    device.connected = False
                    device.connection_ended()
                    if (device.running_when_ended or device.armed_when_ended
                            or port in self._held_relay_gates):
                        self._gone[port] = device
                elif not gone:
                    self._held_relay_gates.pop(port, None)
        if conn:
            self._retire(wire)
            conn.disconnect()
        if device:
            log.info("Device removed: %s", device.display_name)
        return device

    def get_device(self, port: str) -> Device | None:
        with self._lock:
            return self._devices.get(port)

    def clear_app_work(self, port: str) -> dict | None:
        """Clear the app's send record when the person dismisses it."""
        with self._lock:
            device = self._devices.get(port)
            if device is None or device.app_work is None:
                return None
            work = device.app_work
            device.app_work = None
            return {"port": port, "first_sent_at": work.first_sent_time,
                    "last_command": work.last_command}

    def list_devices(self) -> list[Device]:
        """Return a snapshot of all registered devices."""
        with self._lock:
            return list(self._devices.values())

    def remove_warning(self, port: str) -> tuple[tuple[str, ...], bool] | None:
        """Let go, at a person's word, of the warning kept for *port* while no board on it is
        connected: the record kept while the port is gone, or what a registered record holds
        of what ran when a connection ended and whether it said armed then. Gives what ran and
        whether it said armed, or None when nothing is kept or the board is connected: then
        nothing changes."""
        with self._lock:
            kept = self._gone.pop(port, None) or self._devices.get(port)
            if kept is None or kept.connected or not (kept.running_when_ended
                                                       or kept.armed_when_ended):
                return None
            warning = kept.running_when_ended, kept.armed_when_ended
            kept.running_when_ended, kept.armed_when_ended, kept.may_be_another = (), False, False
            return warning

    def list_gone(self) -> list[Device]:
        """The records kept of boards whose port the system no longer lists, while they may
        still be sending (:meth:`remove_device`)."""
        with self._lock:
            return list(self._gone.values())

    def list_connected(self) -> list[Device]:
        with self._lock:
            return [d for d in self._devices.values() if d.connected]

    def set_firmware(self, port: str, firmware: str, *, forced: bool = False,
                     require_live: bool = False, require_direct: bool = False,
                     transition: dict[str, str] | None = None) -> bool:
        """Set ``Device.firmware`` and ``firmware_forced`` together and notify
        :meth:`on_device_changed` so every view stays in sync. Autodetection must
        preserve a manual choice (``forced=True``).

        Return False if the port is missing or *require_live* finds no open connection.
        As in Identify, reject an automatic non-node name if this connection showed a
        node. Refuse a person's choice between the lines of a STOP ALL, and put
        ``refused: stop`` in *transition*. Otherwise return True. On a live connection
        update DTR and the line ending immediately, even during a port hold (see :meth:`_set_line`).
        """
        with self.firmware_choice(port):
            with self._lock:
                dev = self._devices.get(port)
                conn = self._connections.get(port)
                if dev is None or (require_live and (conn is None or not conn.is_connected)):
                    return False
                if require_direct and getattr(conn, "gateway_port", None):
                    return False
                wire = self._wire_for(port)
                if forced and wire is not None and wire.watch.gated:
                    return False
                if forced and self._refused_by_a_stop(port, transition):
                    return False
                if not forced and firmware != dev.firmware and _not_taken(wire, conn, firmware):
                    return False
                if transition is not None:
                    transition.update({"from": dev.firmware, "to": firmware})
                changed = self._choose_firmware(port, dev, firmware, forced)
            if changed:
                self._set_line(port)
                if transition is not None and wire is not None and conn is wire.conn:
                    requested = _dtr_for(dev, wire)
                    transition.update({"line_request": "high" if requested else "low",
                                       "line_driver": _line_driver_result(conn, requested),
                                       "line_board": "unverified"})
        if changed:
            self._fire_changed(dev)
        return True

    def clear_firmware_choice(self, port: str, *,
                              transition: dict[str, str] | None = None) -> str | None:
        """Give this connection its pre-choice name back, or refuse when no choice is in force
        or between the lines of a STOP ALL, as :meth:`set_firmware` does."""
        with self.firmware_choice(port):
            with self._lock:
                dev = self._devices.get(port)
                conn = self._connections.get(port)
                wire = self._wire_for(port)
                if (dev is None or conn is None or not conn.is_connected or not dev.firmware_forced
                        or (wire is not None and wire.watch.gated)):
                    return None
                if self._refused_by_a_stop(port, transition):
                    return None
                before = self._choice_before.get(port)
                epoch = wire.epoch if wire is not None else 0
                restored = (before[3] if (before is not None and before[0] is dev
                                          and before[1] is conn and before[2] == epoch) else "")
                if transition is not None:
                    transition.update({"from": dev.firmware, "to": restored})
                changed = self._choose_firmware(port, dev, restored, False)
            if changed:
                self._set_line(port)
                if transition is not None and wire is not None and conn is wire.conn:
                    requested = _dtr_for(dev, wire)
                    transition.update({"line_request": "high" if requested else "low",
                                       "line_driver": _line_driver_result(conn, requested),
                                       "line_board": "unverified"})
        if changed:
            self._fire_changed(dev)
        return restored

    @contextmanager
    def stop_with_more_lines(self, port: str) -> Iterator[Callable[[], None]]:
        """The writing of one STOP ALL to *port*, whose writer calls what this gives when more
        lines follow the first. From then to the end of the block a person's naming of the
        board is refused: a name can restart the board, and the lines left would go to one that
        is starting, or not at all. Call it inside the :meth:`firmware_choice` that writes the
        first line, so that no name comes between."""
        def more_to_come() -> None:
            with self._lock:
                self._more_stop_lines.add(port)
        try:
            yield more_to_come
        finally:
            with self._lock:
                self._more_stop_lines.discard(port)

    def _refused_by_a_stop(self, port: str, transition: dict[str, str] | None) -> bool:
        """Call with the firmware choice and the lock held."""
        if port not in self._more_stop_lines:
            return False
        if transition is not None:
            transition["refused"] = "stop"
        return True

    @contextmanager
    def firmware_choice(self, port: str) -> Iterator[None]:
        """Keep one firmware selection stable while admitting a STOP ALL line on *port*."""
        with self._lock:
            lock = self._firmware_locks.setdefault(port, threading.RLock())
        with lock:
            yield

    def _choose_firmware(self, port: str, dev: Device, firmware: str, forced: bool, *,
                         proved_by_identify: bool = False) -> bool:
        """Set *dev*'s firmware and whether a person chose it, and say whether either changed.
        A probe in flight on *port* is then out of date. Call with the lock held, and then
        :meth:`_set_line` when it changed."""
        name_changed = dev.firmware != firmware
        changed = name_changed or dev.firmware_forced != forced
        conn = self._connections.get(port)
        wire = self._wire_for(port)
        own_wire = wire if wire is not None and wire.conn is conn else None
        link_proven = conn is not None and own_wire is None and isinstance(
            getattr(conn, "authenticated_at", None), float)
        drop_proof = name_changed and not proved_by_identify and (
            (own_wire is not None and (own_wire.proven_at is not None
                                       or own_wire.answered_on is not None)) or link_proven)
        self._probe_tokens.pop(port, None)
        self._firmware_generation[port] = self._firmware_generation.get(port, 0) + 1
        if forced and not dev.firmware_forced:
            conn = self._connections.get(port)
            self._choice_before[port] = (dev, conn, wire.epoch if wire is not None else 0,
                                         dev.firmware)
        elif not forced:
            self._choice_before.pop(port, None)
        if drop_proof:
            if own_wire is not None:
                own_wire.proven_at = own_wire.answered_on = None
            if link_proven:
                forget = getattr(conn, "forget_authentication", None)
                if callable(forget):
                    forget()
                else:
                    conn.authenticated_at = None
        elif proved_by_identify and changed and own_wire is not None:
            own_wire.answered_on = None
        dev.firmware = firmware
        dev.firmware_forced = forced
        wire = self._wires.get(port)
        if wire is not None:
            wire.watch.use_record(_names_a_node(firmware))
        return changed or drop_proof

    def stop_selection(self, port: str) -> FirmwareSelection | None:
        with self.firmware_choice(port):
            with self._lock:
                dev = self._devices.get(port)
                if dev is None:
                    return None
                conn = self._connections.get(port)
                identified = conn is not None and self._state(
                    conn, self._wire_for(port)) is PortState.IDENTIFIED
                return FirmwareSelection(dev.firmware, dev.firmware_forced,
                                         self._firmware_generation.get(port, 0), identified)

    def generation(self, port: str) -> int:
        """The generation of the board on *port* (see :meth:`stop_selection`), read under the
        registry's lock alone: a check made under a port's write lock can ask it."""
        with self._lock:
            return self._firmware_generation.get(port, 0)

    def selection_is_current(self, port: str, generation: int) -> bool:
        with self.firmware_choice(port):
            with self._lock:
                return self._firmware_generation.get(port, 0) == generation

    def _set_line(self, port: str) -> None:
        """Set the DTR line and the line end of *port*'s serial connection to what its device
        wants now (see :func:`_dtr_for`), under the connection's line lock alone. No write and no
        run holds that lock, so this waits for no run, and at most for one write that is going
        out on the port when it sets the line. While a probe asks a Flipper the line and the
        line end are that probe's, and its end sets them, unless a newer identify or a firmware
        set since has overtaken it: then they are set here at once, and it holds them no more.
        Nothing when the port has no serial connection open."""
        from src.protocols import line_ending_for

        with self._lock:
            wire = self._wires.get(port)
            dev = self._devices.get(port)
            conn = self._connections.get(port)
        if wire is None or wire.conn is not conn:
            return
        with wire.line_lock:
            # Read once the lock is held, so the last of two settings wins.
            with self._lock:
                asking = wire.asker is not None and wire.asker is self._probe_tokens.get(port)
            if not asking:
                wire.asker = None
                wire.conn.set_dtr(_dtr_for(dev, wire))
                wire.conn.line_ending = line_ending_for(dev.firmware)

    def set_detected_chip(self, port: str, chip: str) -> Device:
        """Cache the chip id read by esptool and return the Device, registering one if
        needed. Notify :meth:`on_device_changed`. Flash and Devices prefer this id
        because a shared USB bridge can hide the ESP32 type. Pass ``chip=""`` to clear
        it.
        """
        chip = chip or ""
        scanned = None
        if self.get_device(port) is None:
            # USB enumeration can block. A concurrent registration wins when we lock again.
            try:
                scanned = next((d for d in self.scan_ports() if d.port == port), None)
            except OSError:
                # A board resetting after the chip read may be absent until the next poll.
                pass
        with self._lock:
            dev = self._devices.get(port)
            if dev is None:
                dev = scanned or Device(port=port)
                self._devices[port] = dev
                self._give_back(dev)
            elif scanned is not None and usb_identity(dev) != usb_identity(scanned):
                return dev
            changed = dev.detected_chip != chip
            dev.detected_chip = chip
        if changed:
            self._fire_changed(dev)
        return dev

    @staticmethod
    def _warn_baud_mismatch(port: str, existing: SerialConnection, requested_baud: int) -> None:
        """Log a baud mismatch because a shared connection keeps its speed. Unreadable
        GPS data can otherwise look like no fix and leave drive records untagged.
        """
        existing_baud = getattr(existing, "baud", None)
        if existing_baud is not None and requested_baud and existing_baud != requested_baud:
            log.warning(
                "Port %s is already open at %d baud; requested %d ignored (shared connection). Close the "
                "other user of this port first if this device needs a different baud.",
                port, existing_baud, requested_baud,
            )

    def open_connection(self, port: str, baud: int = 115200, owner: str | None = None) -> SerialConnection:
        """Open or reuse the SerialConnection on *port*. Give each panel an *owner* tag
        so only the last release via :meth:`close_connection` closes the port.
        Unplugging or shutdown forces it closed. Raise KeyError for an unregistered port
        or an unplug during connection.
        """
        with self._lock:
            if port not in self._devices:
                raise KeyError(f"No registered device on port {port}")
            existing = self._connections.get(port)
            if existing is not None and existing.is_connected:
                self._warn_baud_mismatch(port, existing, baud)
                if owner:
                    self._conn_owners.setdefault(port, set()).add(owner)
                self._devices[port].connected = True
                return existing
            build_lock = self._build_locks.setdefault(port, threading.Lock())

        from src.protocols import holds_dtr_for

        with build_lock:
            # Another opener may have registered the connection while we waited.
            with self._lock:
                if port not in self._devices:
                    raise KeyError(f"No registered device on port {port}")
                existing = self._connections.get(port)
                if existing is not None and existing.is_connected:
                    self._warn_baud_mismatch(port, existing, baud)
                    if owner:
                        self._conn_owners.setdefault(port, set()).add(owner)
                    self._devices[port].connected = True
                    return existing
                stale = existing  # a dead/errored conn for this port, if any
                stale_wire = self._wires.pop(port, None) if stale is not None else None
                if stale is not None:
                    self._connections.pop(port, None)
                if stale_wire is not None:
                    memory = stale_wire.watch.remember_relay_gate()
                    if memory is not None:
                        self._held_relay_gates[port] = self._devices[port], memory
                fw = self._devices[port].firmware or ""
                forced = self._devices[port].firmware_forced
                # Only a person's choice holds the line from the open. A Flipper a probe named
                # answers again on this connection first: its port can be its USB-UART bridge
                # by now, which hands DTR on to a pin that pulls the boot pin of an ESP32.
                dtr = forced and holds_dtr_for(fw)

            # connect() can join a thread or run a callback that needs the state lock. Hold only
            # the per-port build lock here. Close the stale handle first because COM ports are
            # exclusive.
            if stale is not None:
                self._retire(stale_wire)
                try:
                    stale.disconnect()
                except Exception:
                    pass
            try:
                from src.protocols import line_ending_for
                terminator = line_ending_for(fw) if fw else "\n"
            except Exception:
                terminator = "\n"
            conn = SerialConnection(port, baud=baud, line_ending=terminator, dtr=dtr)
            # Listening before the port opens, so the very first line can be the gate prompt.
            # A reply can arrive on the thread that is writing, so the lock is re-entrant.
            wire_lock = threading.RLock()
            watch = GateWatch(
                port, barrier=wire_lock, air=self._prints_from_air,
                relay_now=lambda: self._relay_on_port(port))
            with self._lock:
                held = self._held_relay_gates.get(port)
                if held is not None and held[0] is self._devices.get(port):
                    watch.restore_relay_gate(held[1])
                record = self._relay_on_port(port)
                watch.use_record(record)
                if record is False:
                    self._held_relay_gates.pop(port, None)
            conn.on_line(watch.feed)

            def _reconcile(_state, _conn=conn, _port=port):
                # A reboot can break the link without changing the port name. HotPlug won't see
                # that, so the connection itself must update Device.connected. Ignore callbacks
                # after removal.
                with self._lock:
                    current = self._connections.get(_port) is _conn
                    if current:
                        # A lifecycle event fences an earlier probe even if the live state
                        # has already advanced back to connected before this callback runs.
                        self._probe_tokens.pop(_port, None)
                    wire = self._wires.get(_port)
                    if wire is not None and wire.conn is not _conn:
                        wire = None
                if wire is not None:
                    # A reused connection object can represent a new link incarnation. What was
                    # proven about the board, and every unlock, probe and run admitted so far,
                    # belonged to the link that just changed. The change is recorded under the
                    # write lock, so it is never seen between a write's check and the write.
                    with wire.lock:
                        wire.proven_at = None
                        wire.epoch += 1
                        wire.changed_at = time.monotonic()
                        self._ended_unanswered(wire, link_changed=True)
                with self._lock:
                    d = self._devices.get(_port)
                    if d is not None and self._connections.get(_port) is _conn:
                        d.connected = _conn.is_connected
                        if not d.connected:
                            d.connection_ended()

            conn.on_state_change(_reconcile)
            self.port_arbiter.admit_serial(port, conn, connect=conn.connect)

            to_close: SerialConnection | None = None
            removed = moved = False
            with self._lock:
                dev = self._devices.get(port)
                if dev is None:
                    # The device disappeared during connect(). Don't leak the new handle.
                    to_close = conn
                    removed = True
                else:
                    self._probe_tokens.pop(port, None)
                    self._connections[port] = conn
                    self._wires[port] = _Wire(conn, watch, time.monotonic(), wire_lock)
                    watch.use_record(self._relay_on_port(port))
                    dev.connected = True
                    if owner:
                        self._conn_owners.setdefault(port, set()).add(owner)
                    # A firmware set while the port opened found no connection to move.
                    moved = ((dev.firmware or ""), dev.firmware_forced) != (fw, forced)
            if to_close is not None:
                to_close.disconnect()  # outside the lock (disconnect joins the reader thread)
            if removed:
                raise KeyError(f"Device on port {port} was removed during connect")
            if moved:
                self._set_line(port)
            # Notify the hub once per new connection, outside the state lock.
            self._fire_conn_opened(port, conn)
            return conn

    def _prints_from_air(self, port: str) -> tuple[str, ...]:
        """What the board on *port* showed running that prints what other devices send, by name,
        as the rule handed in by :meth:`set_air_rule` answers, or ``()``. Not known is ``()``
        too, on purpose: a prompt that is the first line of a connection is read before the
        ingestor has attached anything, it is most likely a real gate, and the app must be sure
        of it. With no rule handed in nothing is known, and every gate is sure. The gate watch
        of *port* asks this on the reader thread, and the rule waits on no lock of the registry
        and on no line being read."""
        rule = self._air_rule
        names = None if rule is None else rule(port)
        return names or ()

    def connection_ownership(self, port: str, owner: str) -> tuple[bool, bool]:
        """Read link liveness and the owner's registration together."""
        with self._lock:
            conn = self._connections.get(port)
            return bool(conn and conn.is_connected), owner in self._conn_owners.get(port, ())

    def close_connection(self, port: str, owner: str | None = None,
                         *, clear_gate: bool = False, only: BoardTarget | None = None) -> bool:
        """Only the last tagged owner closes the connection so other panels keep their
        link. An untagged release forces it closed on shutdown or unplug.
        Return whether an owner was released, a connection closed or a handoff matched.

        A handoff compares the expected link, including absence, in the same critical
        section that detaches it. Lifecycle callbacks change epochs under the wire lock.
        """
        wire = only.bound.wire if only else None
        with (wire.lock if wire else nullcontext()), self._lock:
            if only is not None and not self._matches_target(only):
                return False
            owners = self._conn_owners.get(port)
            if owner and (not owners or owner not in owners):
                return False
            if clear_gate:
                self._manual_disconnects.add(port)
                self._arrival_notes.pop(port, None)
            if owner and owners is not None:
                owners.discard(owner)
                if owners:
                    if clear_gate:
                        self._held_relay_gates.pop(port, None)
                        wire = self._wires.get(port)
                        if wire is not None:
                            wire.watch.forget_relay_gate_on_close()
                    return True  # other owners still using it -> keep it alive
            ended = self._owed_stops.get(port)
            if ended is not None and ended["state"] == "owed":
                ended["state"] = "not_sent"
                ended["detail"] = "The connection ended before STOP ALL was sent. Nothing was sent."
            else:
                ended = None
            conn = self._connections.pop(port, None)
            wire = self._wires.pop(port, None)
            self._probe_tokens.pop(port, None)
            self._conn_owners.pop(port, None)
            dev = self._devices.get(port)
            if clear_gate:
                self._held_relay_gates.pop(port, None)
            elif wire is not None and dev is not None:
                memory = wire.watch.remember_relay_gate()
                if memory is not None:
                    self._held_relay_gates[port] = dev, memory
            if dev:
                dev.connected = False
                dev.connection_ended()
        if ended is not None:
            ended["_announced"].wait()
            self._owed_event(ended)
        if conn:
            self._retire(wire)
            conn.disconnect()
        return only is not None or conn is not None or bool(owner)

    def _matches_target(self, target: BoardTarget) -> bool:
        """Called under the registry lock and the expected wire's lock."""
        from src.protocols import resolve_protocol_name

        port, bound = target.port, target.bound
        if (self._firmware_generation.get(port, 0) != target.generation
                or self._connections.get(port) is not bound.conn
                or self._wire_for(port) is not bound.wire
                or (bound.wire is not None and bound.wire.epoch != bound.epoch)):
            return False
        device = self._devices.get(port)
        if device is not None and usb_identity(device) != target.usb:
            return False
        if target.firmware is None:
            return True
        return (device is not None and bound.conn is not None and bound.conn.is_connected
                and (device.firmware or resolve_protocol_name(device.name)) == target.firmware)

    def board_target(self, port: str, *, bound: ConnectionBinding | None = None,
                     firmware: str | None = None) -> BoardTarget | None:
        with self._lock:
            device = self._devices.get(port)
            generation = self._firmware_generation.get(port, 0)
            if bound is None:
                wire = self._wire_for(port)
                bound = ConnectionBinding(self._connections.get(port), wire,
                                          wire.epoch if wire else 0)
        if device is None:
            device = next((d for d in self.scan_ports() if d.port == port), None)
        if device is None:
            return None
        return BoardTarget(self, port, generation, usb_identity(device), bound, firmware)

    def hand_over(self, target: BoardTarget) -> bool:
        """Detach just the selected link. A new connection belongs to its opener."""
        if self.close_connection(target.port, only=target) is False:
            return False
        with self._lock:
            return (target.port not in self._connections
                    and self._firmware_generation.get(target.port, 0) == target.generation)

    def get_connection(self, port: str) -> SerialConnection | None:
        """Return the active SerialConnection for *port*, if any."""
        with self._lock:
            return self._connections.get(port)

    def held_as_it_stands(self, port: str) -> tuple[Device | None, Any]:
        """The device record of *port* and its connection as they stand, each one read, with no
        lock to wait for. For a check made on a reader thread while a gate's prompt is read."""
        return self._devices.get(port), self._connections.get(port)

    def add_connection_owner(self, port: str, owner: str) -> bool:
        """Borrow a live tagged connection until :meth:`close_connection` releases the
        same tag. This keeps a gateway open for a NodeLink even after its direct owner
        disconnects.

        Return False without registering if the port is closed or untagged. Never
        release a failed borrow on detach. An untagged connection has no reference
        count, so tracking only the borrower would close the real owner's port on
        release.
        """
        with self._lock:
            if port not in self._connections:
                return False
            owners = self._conn_owners.get(port)
            if not owners:  # leave uncounted connections to their owner
                return False
            owners.add(owner)
            return True

    def attach_connection(self, device: Device, conn: Any, *, owner: str | None = None) -> Any:
        """Register and return a caller-managed connection such as a NodeLink over a
        gateway. The caller owns its lifecycle, including ``connect()``. Mirror state
        changes on *device* so the indicator stays current.

        Ingestion, routing, broadcasts and the graph treat it like a wired
        SerialConnection. It must supply port, is_connected, connect, disconnect, write,
        on_line, remove_line_callback and on_state_change.
        """
        port = device.port

        def _reconcile(_state, _conn=conn, _port=port):
            with self._lock:
                d = self._devices.get(_port)
                if d is device and self._connections.get(_port) is _conn:
                    self._probe_tokens.pop(_port, None)
                    d.connected = bool(getattr(_conn, "is_connected", False))
                    if not d.connected:
                        d.connection_ended()

        if isinstance(conn, serial_handler.SerialConnection):
            self.port_arbiter.admit_serial(port, conn)
        on_state = getattr(conn, "on_state_change", None)
        if callable(on_state):
            on_state(_reconcile)
        with self.firmware_choice(port):
            with self._lock:
                self._probe_tokens.pop(port, None)
                replaced = self._connections.get(port) is not conn
                if replaced or self._devices.get(port) is not device:
                    self._choice_before.pop(port, None)
                    self._firmware_generation[port] = (
                        self._firmware_generation.get(port, 0) + 1)
                old_wire = self._wires.get(port)
                if old_wire is not None and old_wire.conn is not conn:
                    del self._wires[port]  # the serial connection this link takes the place of
                else:
                    old_wire = None
                self._devices[port] = device
                self._connections[port] = conn
                device.connected = bool(getattr(conn, "is_connected", False))
                if owner:
                    self._conn_owners.setdefault(port, set()).add(owner)
        if replaced:
            self._retire(old_wire)
        self._fire_connected(device)
        self._fire_conn_opened(port, conn)
        return conn

    def _retire(self, wire: _Wire | None) -> None:
        """Wait out a write in flight on a connection that was just taken out of the registry.
        Every write re-checks the registry under the same lock, so none follows this. Call
        without the registry lock: a write in flight may be waiting for it."""
        with (wire.lock if wire is not None else self._unwired_lock):
            if wire is not None:
                self._ended_unanswered(wire)
                wire.watch.forget()

    def _ended_unanswered(self, wire: _Wire, *, link_changed: bool = False) -> None:
        """The connection of *wire* ended, or its link changed (*link_changed*, which the watch
        is told here). Keep, for its port, an unlock whose whole line went and that its board
        had not answered: the gate's card goes with the connection, and what the unlock came
        to is still not known. A prompt the app is sure of, read on this link, first ends what
        was kept of an earlier one. Call with the wire's lock held and without the registry
        lock."""
        watch, sent = wire.watch, wire.unanswered
        wire.unanswered = None
        silent = sent is not None and watch.gated and sent[2] == _gate_said(watch)
        shown = bool(watch.prompt) and gate_is_sure(watch)
        if link_changed:
            watch.link_changed()
        with self._lock:
            if shown:
                self._stands_known(watch.port)
            if silent:
                port, place, _said = sent
                last = self._unlock_ends.get(port)
                # What is kept of an earlier unlock that may have counted says more, and
                # only the gate's own count ends it.
                if last is None or (last[0] < place and last[1] in (
                        None, UnlockNotKnown.NO_ANSWER)):
                    self._unlock_ends[port] = (place, UnlockNotKnown.NO_ANSWER)

    def _stands_known(self, port: str) -> None:
        """The board on *port* showed where it stands, at its prompt or past its gate, so an
        unlock the connection ended on is no longer in question. An unlock that may have
        counted stays: only the gate's own count answers it. Call with the registry lock
        held."""
        last = self._unlock_ends.get(port)
        if last is not None and last[1] is UnlockNotKnown.NO_ANSWER:
            self._unlock_ends[port] = (last[0], None)

    def dismiss_unlock(self, port: str) -> bool:
        """A person puts aside what is kept of an unlock of *port* that its connection ended
        on, having checked the board themselves. True when there was one. An unlock that may
        have counted is not put aside: it stays until the board says its count."""
        with self._lock:
            last = self._unlock_ends.get(port)
            self._stands_known(port)
            return last is not None and last[1] is UnlockNotKnown.NO_ANSWER

    def bind(self, port: str) -> ConnectionBinding | None:
        """Tie a run of several sends, such as a macro, to the connection it starts on. A send
        given the binding (``send_text(..., bound=...)``) is refused once the port has another
        connection or its serial link dropped: what a person started on one board does not carry
        on into whatever is connected in its place. ``None`` when *port* has no live connection."""
        with self._lock:
            conn = self._connections.get(port)
            wire = self._wire_for(port)
        if conn is None or not getattr(conn, "is_connected", False):
            return None
        return ConnectionBinding(conn, wire, wire.epoch if wire is not None else 0)

    @contextmanager
    def hold(self, port: str, bound: ConnectionBinding, *, wait: float = 0.0,
             on_stop: Callable[[], None] | None = None) -> Iterator[None]:
        """Hold *port* for a run of several lines on the connection *bound* was made on, from
        its first line to its last. Any other write to that connection meanwhile, a typed line,
        a routing rule, a probe, waits until the run lets go and then goes as it would have. A
        second run on *port* waits up to *wait* seconds for the first to let go, and is refused
        if it has not.

        A run that would stop for STOP ALL gives *on_stop*, and is told once while a stop is
        wanted for *port* (see :meth:`_stop_wanted`): STOP ALL tells the run holding the port as
        it begins, and a run let in while a stop is wanted is told as it is let in, before its
        first line. A STOP ALL counts as in progress until its call returns, so a run let in
        just after it let go of the port is told too. A flash, erase or restore gives none and is
        never interrupted.

        Raises:
            PortRunning: Another run held *port* for the whole of *wait*. Nothing was written.
        """
        owner = threading.get_ident()
        owed_event = None
        candidate = getattr(self._stop_request, "candidate", None)
        counted = False
        try:
            holder = None
            if candidate is not None and candidate[0] == port:
                with self._released:
                    self._stopping[port] = self._stopping.get(port, 0) + 1
                    counted = True
                    if self._hold_owner.get(port, owner) != owner:
                        holder = self._hold_on_stop.pop(port, None)
            if holder is not None:
                self._tell(port, holder)
            told_on_entry = None
            with self._released:
                candidate = getattr(self._stop_request, "candidate", None)
                # Waiting for a holder that already owes this stop would send it twice on
                # release.
                if (candidate is not None and candidate[:2] == (port, bound)
                        and getattr(self._owed_owner, "port", None) != port
                        and (pending := self._pending_stop_id(port, bound)) is not None):
                    self._stop_request.owed_id = pending
                    raise PortRunning(port)
                busy = not self._released.wait_for(
                    lambda: port not in self._held or (
                        self._hold_owner.get(port) == owner
                        and getattr(self._owed_owner, "port", None) == port), wait)
                if busy:
                    if (candidate is not None and candidate[0] == port and candidate[1] == bound
                            and self._connections.get(port) is bound.conn
                            and getattr(bound.conn, "is_connected", False)
                            and self._devices.get(port) is not None
                            and self._devices[port].firmware == candidate[2]
                            and not (bound.wire is not None and bound.wire.watch.gated)
                            and (port not in self._owed_stops or self._owed_stops[port]["state"]
                                 not in ("owed", "sending"))):
                        self._owed_id += 1
                        stop = {"port": port, "binding": bound, "firmware": candidate[2],
                                "owed_id": self._owed_id,
                                "lines": candidate[3], "audit": candidate[4],
                                "firmware_chosen": self._devices[port].firmware_forced,
                                "firmware_unproven": self._state(
                                    bound.conn, bound.wire) is not PortState.IDENTIFIED,
                                "_announced": threading.Event(),
                                "since": time.time(), "state": "owed", "detail": ""}
                        self._owed_stops[port] = stop
                        owed_event = stop.copy()
                        self._stop_request.created = True
                        self._stop_request.owed_id = stop["owed_id"]
                    elif candidate is not None and candidate[:2] == (port, bound):
                        # Another press gave up first, and its stop goes for this one too.
                        self._stop_request.owed_id = self._pending_stop_id(port, bound)
                nested = (not busy and self._hold_owner.get(port) == owner
                          and getattr(self._owed_owner, "port", None) == port)
                if not busy and not nested:
                    self._held.add(port)
                    self._hold_owner[port] = owner
                    if on_stop is not None:
                        if self._stop_wanted(port):
                            told_on_entry = on_stop
                        else:
                            self._hold_on_stop[port] = on_stop
            if busy:
                if owed_event is not None:
                    try:
                        self._owed_event(owed_event)
                    finally:
                        owed_event["_announced"].set()
                raise PortRunning(port)
            try:
                if told_on_entry is not None:
                    self._tell(port, told_on_entry)
                # The lock every write to that connection is made under. It is re-entrant, so
                # the run's own writes, on this thread, go through.
                with (bound.wire.lock if bound.wire is not None else self._unwired_lock):
                    try:
                        yield
                    finally:
                        if not nested:
                            self._hand_over(port, on_stop)
            finally:
                if not nested:
                    with self._released:
                        # Another run may hold the port by now.
                        if self._hold_owner.get(port) == owner:
                            self._let_go(port, on_stop)
                    self._record_ended_stops()
        finally:
            if counted:
                with self._released:
                    left = self._stopping[port] - 1
                    if left:
                        self._stopping[port] = left
                    else:
                        del self._stopping[port]

    def _hand_over(self, port: str, on_stop: Callable[[], None] | None) -> None:
        """Send what the run holding *port* owes and let go of the port. Its last look for an
        owed stop and the release are one step: a press that gives up waiting makes its stop
        while a holder that will send it still holds the port, or finds the port free."""
        while True:
            self._send_owed_stop(port)
            with self._released:
                owed = self._owed_stops.get(port)
                if owed is None or owed["state"] != "owed":
                    self._let_go(port, on_stop)
                    return

    def _let_go(self, port: str, on_stop: Callable[[], None] | None) -> None:
        """Release *port*. Call with the lock held."""
        self._held.discard(port)
        self._hold_owner.pop(port, None)
        if on_stop is not None and self._hold_on_stop.get(port) is on_stop:
            del self._hold_on_stop[port]
        self._released.notify_all()

    def _record_ended_stops(self) -> None:
        """Tell what became of the owed stops this thread sent. Call it once the port is free:
        a slow record then holds up no board. Each waits for its "owed" to be told first."""
        ended = getattr(self._owed_owner, "ended", [])
        while ended:
            stop = ended.pop(0)
            stop["_announced"].wait()
            self._owed_event(stop)

    def _stop_wanted(self, port: str) -> bool:
        """Whether a stop is wanted for *port*: a STOP ALL for it is in progress, or its owed
        stop is not sent yet. Call with the lock held."""
        owed = self._owed_stops.get(port)
        return (self._stopping.get(port, 0) > 0
                or (owed is not None and owed["state"] in ("owed", "sending")))

    @staticmethod
    def _tell(port: str, on_stop: Callable[[], None]) -> None:
        try:
            on_stop()
        except Exception:
            log.exception("The run holding %s could not be told to stop", port)

    def set_owed_stop_sender(self, sender: Callable[[dict], dict]) -> None:
        self._owed_sender = sender

    @contextmanager
    def preparing_owed_stop(self, port: str, binding: ConnectionBinding,
                            firmware: str, lines: tuple[str, ...],
                            audit: dict[str, str]) -> Iterator[None]:
        self._stop_request.candidate = (port, binding, firmware, lines, audit)
        self._stop_request.created = False
        self._stop_request.owed_id = None
        try:
            yield
        finally:
            self._stop_request.candidate = None

    def owed_stop_request(self) -> tuple[int | None, bool]:
        """The stop this press queued or joined, even if the holder has since let go."""
        return self._stop_request.owed_id, self._stop_request.created

    def _pending_stop_id(self, port: str, bound: ConnectionBinding) -> int | None:
        pending = self._owed_stops.get(port)
        if (pending is not None and pending["binding"] == bound
                and pending["state"] in ("owed", "sending")):
            return pending["owed_id"]
        return None

    def pending_stop_id(self, port: str, bound: ConnectionBinding) -> int | None:
        with self._lock:
            return self._pending_stop_id(port, bound)

    def waiting_stop(self, port: str) -> tuple[str, tuple[str, ...]] | None:
        """The firmware and the lines of the STOP ALL that waits for the live connection on
        *port*, as it was pressed. ``None`` once it began to go out."""
        bound = self.bind(port)
        with self._lock:
            stop = self._owed_stops.get(port)
            if stop is None or stop["state"] != "owed" or stop["binding"] != bound:
                return None
            return stop["firmware"], stop["lines"]

    def set_owed_stop_changed(self, changed: Callable[[dict], None]) -> None:
        self._owed_changed = changed

    def owed_stops(self) -> list[dict]:
        with self._lock:
            return [{key: value for key, value in stop.items()
                     if key not in ("binding", "audit", "_announced")}
                    for stop in self._owed_stops.values()]

    def withdraw_owed_stop(self, port: str, owed_id: int | None = None) -> dict | None:
        with self._lock:
            stop = self._owed_stops.get(port)
            if (stop is None or stop["state"] != "owed"
                    or (owed_id is not None and stop["owed_id"] != owed_id)):
                return None
            stop["state"] = "withdrawn"
            stop["detail"] = "Withdrawn before STOP ALL was sent."
            answer = {key: value for key, value in stop.items()
                      if key not in ("binding", "audit", "_announced")}
        stop["_announced"].wait()
        self._owed_event(stop)
        return answer

    def _end_owed_stop(self, port: str, why: str) -> None:
        with self._lock:
            stop = self._owed_stops.get(port)
            if stop is None or stop["state"] != "owed":
                return
            stop["state"] = "not_sent"
            stop["detail"] = why
        stop["_announced"].wait()
        self._owed_event(stop)

    def _owed_event(self, stop: dict) -> None:
        if self._owed_changed is not None:
            try:
                self._owed_changed({key: value for key, value in stop.items()
                                    if key not in ("binding", "_announced")})
            except Exception:
                log.exception("owed STOP ALL activity callback failed")

    def _send_owed_stop(self, port: str) -> None:
        with self._lock:
            stop = self._owed_stops.get(port)
            if stop is None or stop["state"] != "owed":
                return
            stop["state"] = "sending"
        self._owed_owner.port = port
        try:
            result = (self._owed_sender(stop) if self._owed_sender is not None else
                      {"state": "not_sent", "detail": "The stop sender was unavailable. Nothing was sent."})
        except Exception as failure:
            result = {"state": "unknown", "detail": (
                f"The app failed while sending to {port}: {type(failure).__name__}. "
                "It cannot tell whether STOP ALL reached the board.")}
        finally:
            self._owed_owner.port = None
        with self._lock:
            stop.update(result)
        if not hasattr(self._owed_owner, "ended"):
            self._owed_owner.ended = []
        self._owed_owner.ended.append(stop)

    def _wire_for(self, port: str) -> _Wire | None:
        """The entry for the serial port a write to *port* lands on: its own, or for a node link
        the gateway that carries its frames. Call with the lock held."""
        wire_port = getattr(self._connections.get(port), "gateway_port", "") or port
        wire = self._wires.get(wire_port)
        if wire is None or wire.conn is not self._connections.get(wire_port):
            return None
        return wire if wire.conn.is_connected else None

    @staticmethod
    def _state(conn: Any, wire: _Wire | None) -> PortState:
        """What is established about where a write on *conn* lands."""
        if wire is not None and wire.conn is conn:
            return wire.state
        # A link that rides another port, or one this manager did not open. Its gateway's gate
        # still stops it. Its proof is its own: a frame it authenticated since that gate last
        # lifted and since the gateway's link last changed. Only the far end holding the link's
        # key can produce one, and a gate prints none. What a probe proved about the gateway
        # says nothing about the node behind it.
        if wire is not None and wire.watch.gated:
            return PortState.GATED
        proven = getattr(conn, "authenticated_at", None)
        if isinstance(proven, float) and (
                wire is None or proven > max(wire.watch.lifted_at, wire.changed_at)):
            return PortState.IDENTIFIED
        return PortState.UNKNOWN

    def port_state(self, port: str) -> PortState | None:
        """The state of the live connection on *port*, or ``None`` when there is none."""
        with self._lock:
            conn = self._connections.get(port)
            wire = self._wire_for(port)
        if conn is None or not getattr(conn, "is_connected", False):
            return None
        return self._state(conn, wire)

    def gate(self, port: str) -> GateWatch | None:
        """The watch for *port* while its board (for a node link, its gateway) is waiting at a
        Dead Man's Switch prompt, else ``None``. It carries the prompt text and the attempt count
        the firmware reported."""
        with self._lock:
            wire = self._wire_for(port)
        return wire.watch if wire is not None and wire.watch.gated else None

    def redacted_text_for(self, port: str, conn: SerialConnection, line: str) -> str | None:
        """A decoded line masked by this live connection's retained gate fingerprints."""
        with self._lock:
            wire = self._wire_for(port)
            if self._connections.get(port) is not conn or wire is None or wire.conn is not conn:
                return None
        view = wire.watch.redact_text(line)
        with self._lock:
            if self._connections.get(port) is not conn or self._wires.get(port) is not wire:
                return None
        return view

    def listen(self, port: str, *, settle: float = GATE_SETTLE_SECONDS) -> PortState | None:
        """Give the port its settle time to show a Dead Man's Switch prompt and return its state.
        Nothing is written. Returns as soon as the prompt shows."""
        with self._lock:
            wire = self._wire_for(port)
        if wire is not None:
            wire.watch.wait_for_prompt(
                max(wire.opened_at, wire.watch.lifted_at) + settle - time.monotonic())
        return self.port_state(port)

    def wait_for_answer(self, bound: ConnectionBinding) -> None:
        """Give the board on the connection *bound* was made on the settle time to answer a
        line just written to it, unless a probe identified it. Returns as soon as a Dead Man's
        Switch prompt or refusal shows. Nothing is written.

        A gate whose prompt went by before the port opened is silent, and its answer to a line
        is read on the reader thread, after a next line could already have gone. A run of
        several lines waits here between them, so it costs such a board no more attempts than
        one typed line."""
        wire = bound.wire
        if wire is not None and self._state(bound.conn, wire) is not PortState.IDENTIFIED:
            wire.watch.wait_for_prompt(GATE_SETTLE_SECONDS)

    def gate_standing(self, port: str) -> str:
        """What an unlock of *port* was reviewed on: its connection, the gate as it stands and
        the unlocks sent to it. Any page's unlock changes it. Empty with no connection."""
        with self._lock:
            wire = self._wire_for(port)
        return wire.standing if wire is not None else ""

    def unlock_gate(self, port: str, password: str, *, timeout: float = 5.0,
                    settle: float = GATE_SETTLE_SECONDS, reviewed: str | None = None) -> str | None:
        """Answer the Dead Man's Switch prompt on *port* with *password*. This is the one write a
        gated port accepts. Returns what the device said (see :meth:`GateWatch.unlock`).

        The port keeps that this unlock may have counted (:meth:`unlocks_not_known`) when it
        broke after its write began, until the board answers an unlock of the port: taken, the
        erase question, or a refusal that says the attempts left. Each unlock counts in the order
        its line was written to the port, across connections of the port.

        An unlock whose whole line went and that the board has not answered is kept the same
        way from the moment its connection ends or its link changes, until the board shows
        where it stands: such an answer, its prompt again, or an answer only its firmware
        gives. A person can put that one aside (:meth:`dismiss_unlock`).

        *reviewed* is the :meth:`gate_standing` a person was shown. The password goes out only
        while that still holds, because the try it can cost may since have become the last.

        Raises:
            SendRefused: The port is not waiting at a prompt, or its board is asking to confirm
                an erase and the password would erase it, or the gate is not as *reviewed*.
                Nothing was written.
            UnlockMayHaveCounted: It broke after its line may have reached the gate.
        """
        with self._lock:
            wire = self._wire_for(port)
        if wire is None or not wire.watch.gated:
            raise _not_showing_refusal(
                port, relay=wire.watch.relay if wire is not None else self._relay_on_port(port))
        if wire.watch.mask_uncertain:
            raise SendRefused(GATE_MASK_UNCERTAIN.format(port=wire.watch.port))
        if wire.watch.awaiting_link_prompt:
            raise SendRefused(GATE_LINK_CHANGED.format(port=wire.watch.port))
        epoch = wire.epoch
        place, whole = 0, False

        def answer(text: str) -> None:
            nonlocal place, whole
            # Under the wire lock like every other write, and released before the wait for the
            # board's answer: the reader thread needs it to report a refusal.
            with wire.lock:
                with self._lock:
                    live = self._wire_for(port) is wire
                if not live:
                    raise SendRefused(f"The connection on {port} was closed. Nothing was sent.")
                if wire.epoch != epoch:
                    # The link dropped and came back while this waited. The password was meant
                    # for the prompt that was showing before.
                    raise SendRefused(
                        f"The connection on {port} dropped and came back. Nothing was sent.")
                if not wire.watch.gated:
                    # The gate lifted while this waited: an earlier unlock was answered late.
                    # The board has booted, and this would type the password into its firmware.
                    raise _not_showing_refusal(port, relay=wire.watch.relay)
                if wire.watch.erase_asked:
                    # The question was read while this waited for the port.
                    raise _erase_refusal(port, relay=wire.watch.relay)
                if wire.watch.mask_uncertain:
                    raise SendRefused(GATE_MASK_UNCERTAIN.format(port=wire.watch.port))
                if wire.watch.awaiting_link_prompt:
                    raise SendRefused(GATE_LINK_CHANGED.format(port=wire.watch.port))
                if reviewed is not None and wire.standing != reviewed:
                    raise SendRefused(
                        f"The gate on {port} changed after it was reviewed. Nothing was sent. "
                        "Review it again.")
                wire.unlocks += 1
                with self._lock:
                    self._unlock_lines += 1
                    place = self._unlock_lines
                said = _gate_said(wire.watch)
                wire.conn.write(text)
                whole = True
                wire.unanswered = (port, place, said)

        def ended(how: UnlockNotKnown | None) -> None:
            # What a later unlock of the port came to is never replaced by an earlier one's,
            # whichever finishes first.
            with self._lock:
                last = self._unlock_ends.get(port)
                if last is None or last[0] < place:
                    self._unlock_ends[port] = (place, how)

        try:
            told = wire.watch.unlock(password, answer, timeout, settle)
        except GateNotShowing:
            # It waited its turn behind an unlock that worked. The board has booted.
            if wire.watch.mask_uncertain:
                raise SendRefused(GATE_MASK_UNCERTAIN.format(port=wire.watch.port)) from None
            if wire.watch.awaiting_link_prompt:
                raise SendRefused(GATE_LINK_CHANGED.format(port=wire.watch.port)) from None
            raise _not_showing_refusal(
                port, relay=wire.watch.relay,
                unseen=wire.watch.gated and not wire.watch.prompt) from None
        except EraseAsked:
            raise _erase_refusal(port, relay=wire.watch.relay) from None
        except Exception as failure:
            # A write that raised a ValueError with no receipt is the serial layer's refusal of a
            # character before the port. A failure of the port's own write carries the write's
            # receipt.
            if not place or (not whole and (_port_took_none(failure) or (
                    isinstance(failure, ValueError) and not hasattr(failure, "receipt")))):
                raise
            how = UnlockNotKnown.ANSWER_NOT_READ if whole else UnlockNotKnown.WRITE_BROKE
            wire.unanswered = None
            ended(how)
            raise UnlockMayHaveCounted(how) from failure
        if told is not None:
            wire.unanswered = None
        # Only the board's own answer says where the gate stands. A refusal says it with the
        # attempts left; the prompt again alone does not.
        if told in (UNLOCKED, ERASE_ASKED) or (
                told == REFUSED and (gate := self.gate(port)) is not None
                and gate.attempts_left is not None):
            ended(None)
        return told

    def unlocks_not_known(self) -> dict[str, UnlockNotKnown]:
        """Each port whose last unlock may have reached its gate and counted, or went whole and
        was not answered before its connection ended, and how it broke, whether or not the
        port is connected or gated now. A board that shows a prompt the app is sure of, on a
        link since, ends the second: it stands at its gate."""
        with self._lock:
            for port, (_place, how) in list(self._unlock_ends.items()):
                wire = self._wire_for(port) if how is UnlockNotKnown.NO_ANSWER else None
                if wire is not None and wire.watch.prompt and gate_is_sure(wire.watch):
                    self._stands_known(port)
            return {port: how for port, (_place, how) in self._unlock_ends.items()
                    if how is not None}

    def _on_connect(self, origin: Origin) -> bool:
        """Whether *origin* is the probe on connect and the person's setting lets it write. The
        setting is read from a file, so this is called before any lock is taken: no send waits
        for that read."""
        return origin is Origin.IDENTIFY_ON_CONNECT and self._identify_on_connect()

    @staticmethod
    def _admit(port: str, state: PortState, origin: Origin, wire: _Wire | None,
               on_connect: bool, stop: bool = False) -> None:
        """Raise unless a write from *origin* may go to a port in *state*. *on_connect* is what
        :meth:`_on_connect` gave for *origin*. Nothing goes to a gate, a *stop* neither: a line
        typed there counts as a wrong password. The refusal at a gate carries the gate's doubt
        (``PortGated.doubt``). On a connection whose gate was last lifted with nothing typed,
        only a person's line, to that board or to several, and a stop go, and a step once a
        person has sent a line to that board since."""
        if state is PortState.GATED:
            # Named by the port whose gate it is: a node link's is its gateway's.
            raise gate_refusal(wire.watch)
        if (wire is not None and wire.watch.lifted_untyped
                and origin not in (Origin.PERSON, Origin.BROADCAST) and not stop):
            if origin is not Origin.STEP:
                raise SendRefused(NOTHING_ON_ITS_OWN.format(port=port))
            if wire.person_at != wire.watch.gatings:
                raise SendRefused(STEPS_WAIT.format(port=port))
        if origin is Origin.IDENTIFY_ON_CONNECT:
            # The person's setting, whatever is known of the board already.
            if on_connect:
                return
            raise SendRefused(
                f"{port} was not identified on connect: that is turned off in Settings, Safety.")
        if origin in (Origin.PERSON, Origin.STEP, Origin.BROADCAST) or (
                state is PortState.IDENTIFIED):
            return
        raise NotIdentified(port)

    def _admitted(self, port: str, conn: Any, origin: Origin, put: Callable[[], Any],
                  bound: ConnectionBinding | None = None, stop: bool = False) -> Any:
        """Run *put*, the write, if *origin* may write to *port* now. The check and the write
        happen under the port's write lock. The gate watch passes through the same lock when a
        prompt is read, so a prompt the app has read is never overtaken by a later write. Closing
        or replacing the connection passes through it too, and the connection is looked up again
        under it, so a write that waited for the port is not made to a connection that was
        closed meanwhile, or to one that took its place.

        That orders the lines the app has read against its writes. It cannot know what is still
        unread in the serial driver: a prompt in transit can still be crossed by a write.

        Raises:
            SendRefused: Not admitted, *conn* is no longer the live connection, or it is not the
                connection *bound* was made on. Nothing was written.
        """
        if not isinstance(origin, Origin):
            raise TypeError("origin must be a device_manager.Origin: who decided to send this")
        on_connect = self._on_connect(origin)
        with self._lock:
            current = self._connections.get(port)
            wire = self._wire_for(port)
        if current is None or current is not conn or not conn.is_connected:
            raise SendRefused(f"No active connection on {port}")
        with (wire.lock if wire is not None else self._unwired_lock):
            with self._lock:
                live = self._connections.get(port) is conn and self._wire_for(port) is wire
            if not live or not conn.is_connected:
                raise SendRefused(f"The connection on {port} was closed. Nothing was sent.")
            if bound is not None and not (
                    bound.conn is conn and bound.wire is wire
                    and (wire is None or wire.epoch == bound.epoch)):
                raise SendRefused(
                    f"{port} is not the connection this was started on. Nothing was sent.")
            self._admit(port, self._state(conn, wire), origin, wire, on_connect, stop)
            written = put()
            if origin is Origin.PERSON and wire is not None:
                wire.person_at = wire.watch.gatings
            return written

    def send(self, port: str, what: str | Presses | bytes, *, origin: Origin,
             bound: ConnectionBinding | None = None, only_on: object | None = None,
             stop: Stop | bool = False, unless: Callable[[], bool] | None = None,
             before_write: BeforeWrite | None = None) -> WriteResult:
        """Write *what* to the board on *port*, if *origin* may write there now.

        *what* is a command line (``str``), key presses (``Presses``) or a frame that is
        already whole (``bytes``). The device's driver turns the first two into bytes. A node
        link's payload is sealed and sent on its gateway.

        *bound* refuses a port that no longer has the connection a run was started on.
        *only_on* refuses a port whose connection is no longer this object, for a caller that
        holds the connection it listens on. *stop* marks a line of STOP ALL or a disarm: it is
        admitted like any line, never to a gate, and it passes where only a person's line
        passes after a gate lifted with nothing typed. *unless* and *before_write* are asked
        under the port's write lock, right before the write.

        Every check, the encoding and the write happen under the port's write lock. Nothing
        that can be decided before the port is touched is decided after it.

        A person's own send goes to any port that is not gated. The app's own sends go only to
        a port it has identified on this connection. Listeners registered with
        :meth:`on_command_writing` are told of a line just before its write, and those
        registered with :meth:`on_command_sent` once it went. A write that fails changes no
        state: what the first kind did is taken back. A listener or a confirmation that fails
        once the bytes went is logged by its type, and the result still says delivered.

        Never raises for a refusal or a failed write: the result says it.

        Raises:
            TypeError: *origin* is not an ``Origin``, or *what* is none of the three kinds.
        """
        if not isinstance(origin, Origin):
            raise TypeError("origin must be a device_manager.Origin: who decided to send this")
        if not isinstance(what, (str, Presses, bytes)):
            raise TypeError(
                f"A board is sent a line, Presses or a frame of bytes, not {type(what).__name__}.")
        from src.protocols import holds_dtr_for

        conn = self.get_connection(port) if only_on is None else only_on
        dev = self.get_device(port)
        with self._lock:
            wire = self._wires.get(port)
        own = wire is not None and wire.conn is conn
        line_open, began = True, False

        def put() -> bool:
            nonlocal line_open, began
            # A frame is no line typed at the command line, so the DTR line says nothing of it.
            needs_high = own and not isinstance(what, bytes) and holds_dtr_for(dev.firmware)
            on = self.bind(port) if isinstance(stop, Stop) else None
            with self._lock:
                # A name needs this lock, and a disarm keeps none off: one that landed between
                # the read and the decision would leave the press out for the old name's stop.
                named = self._firmware_generation.get(port, 0)
                covered = on is not None and self.stop_order.covered(
                    port, stop.kind, on, stop.since, named)
            if covered:
                stop.covered = True
                raise SendRefused(f"{port} was stopped after this was asked for. Nothing was sent.")
            if unless is not None and unless():
                raise SendRefused(
                    f"The run was stopped before its line to {port}. Nothing was sent.")
            take_back = []
            if isinstance(what, str):
                for cb in self._callback_snapshot(self._on_command_writing):
                    try:
                        take_back.append(cb(port, what))
                    except Exception:
                        log.exception("on_command_writing callback error")
            written = False
            try:
                confirm_write = before_write() if before_write is not None else None
                if not stop:
                    self.stop_order.writing(port)
                began = True
                # Recorded before the confirmation runs: a line that went is never taken back.
                written = self._put(conn, dev, what)
                # A confirmation may send on this port itself, which moves what is read here.
                line_open = not needs_high or conn.dtr_at_write
                if written and line_open and on is not None and stop.last:
                    self.stop_order.reached(port, stop.kind, on, named)
                if written and confirm_write is not None:
                    try:
                        confirm_write()
                    except Exception as failure:
                        log.error("The confirmation of a write to %s failed (%s)", port,
                                  type(failure).__name__)
            finally:
                if not written:
                    for undo in take_back:
                        if callable(undo):
                            # A take-back that fails must not stand in for the write's own
                            # failure, and its words can hold the line.
                            try:
                                undo()
                            except Exception as failure:
                                log.error("take-back of a line to %s failed (%s)", port,
                                          type(failure).__name__)
            return written

        try:
            written = self._admitted(port, conn, origin, put, bound, stop)
        except Exception as failure:
            if began:
                return _what_failed(failure, _receipt_on(failure), entered=True)
            # Nothing was handed to the connection, whatever the failure carries or says.
            if isinstance(failure, SendRefused):
                return _what_failed(failure, _NO_RECEIPT)
            return Refused(Refusal.APP_FAILED, NOT_BEGUN, cause=failure)
        if not written:
            channel = "byte" if isinstance(what, bytes) else "text command"
            return _what_failed(SendRefused(NO_CHANNEL.format(port=port, channel=channel)),
                                _NO_RECEIPT)
        if stop:
            with self._lock:
                device = self._devices.get(port)
                if device is not None and device.app_work is not None:
                    device.app_work = replace(device.app_work, stop_sent_time=time.time())
        if isinstance(what, str):
            for cb in self._callback_snapshot(self._on_command_sent):
                try:
                    cb(port, what)
                except Exception as failure:
                    # The command is already on the wire. A listener bug must not report it
                    # unsent and invite a retry of something that may not be safe to repeat.
                    # Its words can hold the line.
                    log.error("on_command_sent callback error (%s)", type(failure).__name__)
        return Delivered(line_open)

    @staticmethod
    def _put(conn: Any, dev: Device | None, what: str | Presses | bytes) -> bool:
        """Write *what* to *conn*, the connection of the device *dev*, once it was admitted: a
        line or presses through the device's driver, a frame as it is. Gives whether the device
        has a channel for it."""
        if isinstance(what, str):
            return bool(driver_for(dev).deliver_text(conn, dev, what))
        if isinstance(what, Presses):
            return bool(driver_for(dev).deliver_interrupt(conn, dev, what.count))
        writer = getattr(conn, "write_bytes", None)
        if not callable(writer):
            return False
        writer(what)
        return True

    def _send_as_before(self, port: str, what: str | Presses | bytes, *, stop: Stop | None,
                        before_write: BeforeWrite | None = None, **given: Any) -> bool:
        """Send *what* through :meth:`send` as :meth:`send_text`, :meth:`send_interrupt` and
        :meth:`send_bytes` always have. Gives whether the board's command line was open, once
        it was delivered. Otherwise raises the result's cause, the exception their callers have
        always caught, with its receipt still on it, and after a delivered write the failure of
        its confirmation, which they have always raised too. A line held back at a gate keeps
        the gate's doubt in *stop*."""
        failed: list[Exception] = []
        asked = before_write

        def keeping_failure() -> Callable[[], None] | None:
            confirm_write = asked()
            if confirm_write is None:
                return None

            def confirm() -> None:
                try:
                    confirm_write()
                except Exception as failure:
                    failed.append(failure)
                    raise
            return confirm

        result = self.send(port, what, stop=stop or False,
                           before_write=keeping_failure if asked is not None else None, **given)
        if stop is not None and result.refused and result.refusal is Refusal.GATE:
            stop.held = result.doubt
        if not result.delivered:
            raise result.cause
        if failed:
            raise failed[0]
        return result.line_open

    def send_text(self, port: str, command: str, *, origin: Origin,
                  bound: ConnectionBinding | None = None, stop: Stop | None = None,
                  unless: Callable[[], bool] | None = None,
                  before_write: BeforeWrite | None = None) -> bool:
        """Write one command line to the device on *port* through :meth:`send`. Every caller
        says who decided to send (see :class:`Origin`). The firmware's own line terminator is
        stamped at send time.

        A run of several sends passes the binding it got from :meth:`bind` as *bound*, and is
        then refused once the port has another connection. A line of STOP ALL or a disarm is
        sent with its run's *stop*, which keeps the doubt of a gate that held it back.

        A run that can be told to stop passes *unless*, which says whether it was. It is asked
        under the port's write lock, right before the write, so a line of a run stopped before a
        STOP ALL line was written to the port never follows that line.

        Gives whether the board's command line was open for the line (see :class:`Delivered`).

        Raises:
            PortGated: The board is waiting at its Dead Man's Switch prompt.
            NotIdentified: An automatic send to a board that has not been identified.
            SendRefused: No live connection, not the connection of *bound*, the device has no
                text command channel, or *unless* said the run was stopped.
            ValueError: *command* carries a control character (see ``SerialConnection.write``).
        """
        return self._send_as_before(port, command, origin=origin, bound=bound, stop=stop,
                                    unless=unless, before_write=before_write)

    def send_interrupt(self, port: str, presses: int, *, origin: Origin,
                       bound: ConnectionBinding | None = None, stop: Stop | None = None,
                       before_write: BeforeWrite | None = None) -> bool:
        """Press Ctrl+C *presses* times on the board on *port*: that many bytes 0x03 in one
        write, and nothing after them. A line end after a press is read as the next key, and a
        command that read it goes on.

        Admitted as a line of :meth:`send_text` is, with the same refusals in the same words,
        and the presses of STOP ALL as its lines are, with their run's *stop*. No
        listener of :meth:`on_command_writing` or :meth:`on_command_sent` is told: a key is no
        command a parser keeps a note of. The DTR line is left as it stands. Gives whether the
        board's command line was open for the presses (see :class:`Delivered`).

        Raises:
            ValueError: *presses* is not an ``int`` from 1 to :data:`MOST_PRESSES`: a ``bool``
                is not a count. Nothing was written, and the port was not looked at.
            PortGated, NotIdentified, SendRefused: As for a line.
        """
        return self._send_as_before(port, Presses(presses), origin=origin, bound=bound,
                                    stop=stop, before_write=before_write)

    def send_bytes(self, port: str, conn: Any, payload: bytes, *, origin: Origin,
                   unless: Callable[[], bool] | None = None) -> None:
        """Write raw bytes to the stream device on *conn*, the live connection of *port*, through
        :meth:`send`. For a framed binary link such as Meshtastic.

        Raises:
            SendRefused: Not admitted, *conn* was replaced, it has no byte channel, or *unless*
                refused the write under the port's lock.
        """
        if conn is None:
            # Without a connection to send on, send would take the port's live one.
            raise SendRefused(NO_CHANNEL.format(port=port, channel="byte"))
        self._send_as_before(port, payload, origin=origin, only_on=conn, stop=None, unless=unless)

    def identify(self, port: str, *, origin: Origin, timeout: float = 0.8,
                 settle: float = GATE_SETTLE_SECONDS):
        """Ask the board on *port* what it runs. This is the only thing that makes a port
        identified, and it writes to the board: ``help``, and ``status`` once the board has
        answered, one framed request for a stream device, or one word for a Flipper.

        The result (a ``HandshakeResult``) keeps three facts apart. ``alive``: something came
        back. ``identified``: a line only that firmware prints came back, on this connection, in
        answer to this probe. ``gated``: the board showed its Dead Man's Switch gate, which
        overrides both. A firmware picked by hand or remembered from an earlier connection is not
        proof. Returns ``None`` when the port has no live connection: nothing was written. When
        the connection or the firmware selection changed while the probe waited, the result comes
        back marked ``stale``: it changes nothing and proves nothing, and its ``sent`` still says
        what the probe had written by then. A probe writes nothing once a newer identify of the
        port has started or its firmware was set, and where a newer identify took its place the
        result's ``note`` is :data:`IDENTIFY_OVERTAKEN`. An identify that is refused takes no
        other's place.

        On a port that showed itself a node on this connection (``GateWatch.showed_node``), an
        answer that names another firmware is not taken: a nearby device can write it. The
        result shows what the board printed and is not identified, and the record keeps its name.

        The port first gets its settle time to show a prompt, and each probe line is admitted on
        its own, so a refusal that answers ``help`` stops ``status``.

        A port that is a Flipper Zero's by its USB identity, with no firmware a person chose, is
        asked as a Flipper, also when a probe named it one on an earlier connection, unless its
        firmware has no text command line: a stream device's frame goes with the line as it
        stands, and its answer says nothing of a Flipper. A Flipper's command line starts only
        once DTR is high and takes a line only on CR, but its USB-UART bridge has the same
        identity and hands DTR on to a pin. So DTR goes high with the probe's one
        line: a fresh random word that is no command, sent with CR. The probe waits *timeout*
        for the command line's own sentence for a line that is no command, whole, with that
        word in it. That alone makes the port a Flipper's, and the line stays high on this
        connection until a later question goes unanswered: a name a board prints from the air
        cannot hold a word made a moment ago here. Otherwise DTR is asked low again before this
        returns, also when the port answered an earlier question: the same silence is what an
        ESP32 behind the bridge looks like. The port is then unknown again, and the result's
        ``note`` names a high-to-low set the port took, a low set it refused, or plain silence.
        The word goes to the board and into no log, record or error.
        RTS is never raised. A port a person marked a Flipper is asked the same word, its line
        high on their word, since no line a board prints by itself names a Flipper. A probe holds
        the line from the write that raises it to its end. The end of an older probe leaves the
        line to a newer one that raised it, and lowers it under one that has not written yet.
        The line falls at the probe's end behind no write or run that took the port.

        The probe on connect asks only while the person's setting is on, and never a board that
        answered as a Flipper on this connection.

        Raises:
            PortGated: The board is waiting at its prompt. Nothing was written.
            SendRefused: *origin* may not probe this port now. Nothing was written.
        """
        if not isinstance(origin, Origin):
            raise TypeError("origin must be a device_manager.Origin: who decided to send this")
        from src.core.handshake import NOT_WRITTEN, probe_commands_for, probe_device
        from src.protocols import PROTOCOL_DISPLAY_NAMES, line_ending_for
        from src.protocols.flipper import answers, new_word

        self.listen(port, settle=settle)
        on_connect = self._on_connect(origin)
        with self._lock:
            dev = self._devices.get(port)
            conn = self._connections.get(port)
            if dev is None or conn is None or not conn.is_connected:
                return None
            wire = self._wire_for(port)
            own = wire if wire is not None and wire.conn is conn else None
            # Refused before it takes the port's turn: a refused identify writes nothing, and
            # an identify waiting for its turn goes on.
            self._admit(port, self._state(conn, wire), origin, wire, on_connect)
            if (origin is Origin.IDENTIFY_ON_CONNECT and own is not None
                    and own.answered_on == own.epoch):
                # Nothing to learn, and a Flipper busy with a command would not answer and so
                # lose its line.
                raise SendRefused(
                    f"{port} answered as a Flipper Zero on this connection, so it was not asked "
                    "again on connect. Nothing was sent.")
            gatings = wire.watch.gatings if wire is not None else 0
            # The probe belongs to the link it starts on. If that drops and returns, its
            # remaining lines are not written and its answer is not used.
            started_on = ConnectionBinding(conn, wire, wire.epoch if wire is not None else 0)
            # The helper mutates firmware/protocol/health/banner. Keep even nested metadata
            # detached while it waits, so a stale probe cannot write into a replacement.
            candidate = copy.deepcopy(dev)
            selection = (dev.firmware, dev.firmware_forced)
            older = self._probe_tokens.get(port)
            if older is not None:
                older.overtaken = True
            token = _Probe()
            self._probe_tokens[port] = token
            flipper_identity = dev.board_type is BoardType.FLIPPER_ZERO
            # Only on a serial port this manager opened: a link that rides another port has no
            # DTR line of its own. And only where the probe writes a text line: that one line is
            # then the word, and nothing else the probe writes raises the line.
            ask_flipper = own is not None and bool(probe_commands_for(dev)) and (
                (flipper_identity and not dev.firmware_forced)
                or (dev.firmware == "flipper" and dev.firmware_forced))

        expect = None
        if ask_flipper:
            word = (self._probe_word or new_word)()
            expect = ("flipper", word, answers(word))
        # Whether the port took a high line before the question, not just what was asked for.
        was_high = False

        def admitted(put: Callable[[], Any]) -> Any:
            def write() -> Any:
                nonlocal was_high
                # A probe that a newer identify or a firmware set overtook writes nothing. For a
                # Flipper the probe holds the line from the write that raises it. What an
                # earlier answer proved holds no more: only this question's answer counts now.
                # A Flipper's command line prints nothing for 33 ms after DTR goes high, so all
                # it prints comes after the probe has counted what came before.
                with own.line_lock if ask_flipper else nullcontext():
                    with self._lock:
                        if self._probe_tokens.get(port) is not token:
                            raise SendRefused(IDENTIFY_OVERTAKEN)
                    if ask_flipper:
                        was_high = getattr(conn, "dtr_taken", False)
                        own.asker = token
                        own.answered_on = own.proven_at = None
                        conn.set_dtr(True)
                        conn.line_ending = line_ending_for("flipper")
                return put()

            try:
                return self._admitted(port, conn, origin, write, started_on)
            except SendRefused:
                return NOT_WRITTEN

        changed = moved = proven = ended = False
        try:
            result = probe_device(conn, candidate, admitted=admitted, timeout=timeout,
                                  expect=expect)
            with self.firmware_choice(port):
                with self._lock:
                    if (self._probe_tokens.get(port) is not token
                            or self._devices.get(port) is not dev
                            or self._connections.get(port) is not conn
                            or not conn.is_connected
                            or (wire is not None and wire.epoch != started_on.epoch)
                            or (dev.firmware, dev.firmware_forced) != selection):
                        # Superseded: neither publish it nor notify consumers. What it wrote is
                        # still a fact the caller may have to tell a person.
                        dropped = result.dropped()
                        return (replace(dropped, note=IDENTIFY_OVERTAKEN) if token.overtaken
                                else dropped)
                    wire = self._wire_for(port)
                    if self._state(conn, wire) is PortState.GATED:
                        # The gate answered the probe. Nothing the board said counts as a banner.
                        return result.at_gate()
                    if result.identified and _not_taken(wire, conn, result.firmware):
                        # What the board printed is shown. Its health follows, and nothing that
                        # a taken answer would name or prove.
                        changed = dev.health != candidate.health
                        dev.health = candidate.health
                        return result.not_taken(port)
                    fields = ["health", "fw_banner"] + (["protocol"] if result.identified else [])
                    changed = any(getattr(dev, name) != getattr(candidate, name) for name in fields)
                    for name in fields:
                        setattr(dev, name, getattr(candidate, name))
                    if result.identified:
                        moved = self._choose_firmware(
                            port, dev, candidate.firmware, dev.firmware_forced,
                            proved_by_identify=True)
                        if wire is not None and wire.conn is conn and wire.watch.gatings == gatings:
                            wire.proven_at = gatings
                            proven = True
                            self._stands_known(port)
                            if ask_flipper:
                                wire.answered_on = wire.epoch
                    elif result.proof_ended:
                        # Proof is what the last answer showed. The firmware and a person's
                        # choice stay as they are.
                        ended = (wire is not None and wire.conn is conn
                                 and wire.state is PortState.IDENTIFIED)
                        if ended:
                            wire.proven_at = None
                            shown = PROTOCOL_DISPLAY_NAMES.get(dev.firmware, dev.firmware)
                            words = PROOF_ENDED.format(port=port, firmware=shown)
                            result = replace(result, note=(
                                result.note + " " if result.note else "") + words)
                        else:
                            result = replace(result, proof_ended=False)
                if moved or (ask_flipper and own.asker is token):
                    self._set_line(port)
        finally:
            with self._lock:
                if self._probe_tokens.get(port) is token:
                    self._probe_tokens.pop(port, None)
            if ask_flipper and own.asker is token:
                self._set_line(port)
            if changed or moved or proven or ended:
                self._fire_changed(dev)
        if ask_flipper and flipper_identity and not result.identified:
            now_high = getattr(conn, "dtr_taken", False)
            if was_high and not now_high:
                note = FLIPPER_SILENT_AFTER_AN_ANSWER
            elif not conn.dtr and now_high:
                note = FLIPPER_SILENT_DTR_STILL_HIGH
            else:
                note = FLIPPER_SILENT
            result = replace(result, note=note)
        if ask_flipper:
            requested = bool(getattr(conn, "dtr", False))
            driver = _line_driver_result(conn, requested)
            line_note = (f"DTR requested {'high' if requested else 'low'}; "
                         f"host adapter result: {driver}; board pin state: unverified.")
            return replace(result, note=(result.note + " " if result.note else "") + line_note)
        return result

    def start_hotplug(self, poll_interval: float = 2.0) -> None:
        if self._hotplug and self._hotplug.is_alive():
            return
        self._hotplug = HotPlugMonitor(self, poll_interval)
        self._hotplug.start()
        log.info("HotPlug monitor started (%.1fs interval)", poll_interval)

    def stop_hotplug(self) -> None:
        if self._hotplug:
            self._hotplug.stop()
            self._hotplug = None
            log.info("HotPlug monitor stopped")

    def _reconcile_usb(self, registered: Device, scanned: Device) -> bool:
        """Learn a missing USB identity in place. Return True for a known identity change."""
        with self._lock:
            if self._devices.get(scanned.port) is not registered:
                return False
            before = usb_identity(registered)
            if any(before):
                return before != usb_identity(scanned)
            registered.vid, registered.pid, registered.serial_number = usb_identity(scanned)
            return False

    @staticmethod
    def scan_ports() -> list[Device]:
        """Return unregistered Device objects for visible USB serial ports."""
        devices: list[Device] = []
        for info in serial.tools.list_ports.comports():
            dev = Device(
                port=info.device,
                name=info.description or info.name or info.device,
                serial_number=info.serial_number or "",
                board_type=_guess_board_type(info),
                vid=f"{info.vid:04X}" if info.vid else "",
                pid=f"{info.pid:04X}" if info.pid else "",
                description=info.description or "",
            )
            devices.append(dev)
        return devices

    # USB VID -> serial-bridge family; presence strongly implies a flashable board.
    _ESP_BRIDGE_VIDS = {
        0x10C4: "CP210x",
        0x1A86: "CH340/CH9102",
        0x0403: "FTDI",
        0x303A: "Espressif USB-JTAG",
    }

    @classmethod
    def autodetect_esp_port(cls) -> str | None:
        """Return the most-likely ESP / security-board serial port, or None.

        Scores ports by USB VID (known ESP/serial-bridge chips win) and refuses to
        guess a bare port (e.g. a Bluetooth COM or ``/dev/ttyS0``) — mirroring the
        proven "just plug it in" autodetect from the headless-marauder lineage.
        """
        best: str | None = None
        best_score = 0
        for info in serial.tools.list_ports.comports():
            vid = info.vid or 0
            desc = (info.description or "").lower()
            if vid in cls._ESP_BRIDGE_VIDS:
                score = 3
            elif "usb" in desc and ("serial" in desc or "uart" in desc):
                score = 1
            else:
                score = 0
            if score > best_score:
                best_score, best = score, info.device
        return best

    def _fire_connected(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_connected):
            try:
                cb(device)
            except Exception:
                log.exception("on_connected callback error")

    def _fire_arrived(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_arrived):
            try:
                cb(device)
            except Exception:
                log.exception("on_arrived callback error")

    def _fire_disconnected(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_disconnected):
            try:
                cb(device)
            except Exception:
                log.exception("on_disconnected callback error")

    def _fire_conn_opened(self, port: str, conn: Any) -> None:
        for cb in self._callback_snapshot(self._on_conn_opened):
            try:
                cb(port, conn)
            except Exception:
                log.exception("on_connection_opened callback error")

    def _fire_changed(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_changed):
            try:
                cb(device)
            except Exception:
                log.exception("on_device_changed callback error")

    def shutdown(self) -> None:
        """Stop hotplug monitor and close all connections."""
        self.stop_hotplug()
        with self._lock:
            ports = list(self._connections.keys())
            owed = list(self._owed_stops)
        for port in owed:
            self._end_owed_stop(port, "The app closed before STOP ALL was sent. Nothing was sent.")
        for port in ports:
            self.close_connection(port)
        log.info("DeviceManager shut down")


class HotPlugMonitor(threading.Thread):
    """Background thread that polls for USB serial device changes.

    Fires :meth:`DeviceManager.on_device_connected` and
    :meth:`DeviceManager.on_device_disconnected` callbacks.
    """

    def __init__(self, manager: DeviceManager, interval: float = 2.0) -> None:
        super().__init__(name="hotplug-monitor", daemon=True)
        self._manager = manager
        self._interval = interval
        self._stop_event = threading.Event()
        self._known_ports: set[str] = set()

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=self._interval + 1)

    def _poll(self, *, initial: bool = False) -> None:
        registered = {d.port: d for d in self._manager.list_devices()}
        current = {d.port: d for d in self._manager.scan_ports()}
        # A swap between scans has the same lifecycle as departure followed by arrival.
        # Startup seeds the list without disturbing existing links. The first live poll
        # follows immediately and also checks any board registered before startup.
        changed = set() if initial else {
            port for port in current.keys() & registered.keys()
            if self._manager._reconcile_usb(registered[port], current[port])
        }
        for port in (self._known_ports - current.keys()) | changed:
            if port in registered:
                old = self._manager.remove_device(port, gone=True, expected=registered[port])
                if old:
                    self._manager._fire_disconnected(old)
                    log.info("HotPlug: device disconnected — %s", port)

        for port in (current.keys() - self._known_ports) | changed:
            with self._manager.firmware_choice(port):
                dev = self._manager.get_device(port)
                if dev is None:
                    dev = current[port]
                    self._manager.add_device(dev)
                elif initial or port in changed or dev.detected_chip:
                    # Detect chip already announced the record. Do not open the link again.
                    continue
            self._manager._fire_connected(dev)
            if not initial:
                self._manager._fire_arrived(dev)
            log.info("HotPlug: device connected — %s", dev.display_name)
        self._known_ports = set(current)

    def run(self) -> None:
        self._poll(initial=True)
        while not self._stop_event.is_set():
            try:
                self._poll()
            except Exception:
                log.exception("HotPlug monitor error")

            self._stop_event.wait(self._interval)
