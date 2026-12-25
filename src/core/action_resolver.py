"""Resolves available actions for a target based on connected devices and their protocols."""

from __future__ import annotations

import copy
import inspect
import logging
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from types import GetSetDescriptorType
from typing import TYPE_CHECKING, Any, Literal

from src.core import safety
from src.core.command_secrets import lines_without_secrets, without_secrets
from src.core.device_manager import (
    FLIPPER_LINE_LOW,
    MOST_PRESSES,
    BeforeWrite,
    FirmwareSelection,
    Origin,
    PortRunning,
    SendRefused,
    Stop,
    as_shown,
    presses_in,
)
from src.core.diagnostics import first_word
from src.core.serial_handler import WriteDisposition, WriteReceipt
from src.models.action import ActionCategory, TargetAction
from src.models.target import Target, TargetType
from src.protocols import get_protocol_module

if TYPE_CHECKING:
    from src.core.cross_comm import EventBus
    from src.core.device_manager import ConnectionBinding, DeviceManager
    from src.core.target_ingest import TargetIngestor
    from src.models.device import Device

log = logging.getLogger(__name__)

# A scanned SSID can contain C0 controls or DEL. Strip them before serial writes so the
# injection guard accepts the rendered line.
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

#: How long the app listens for the answer to a firmware's ``NUMBER_CHECK`` when its protocol
#: names no ``NUMBER_CHECK_WAIT_S`` of its own, in seconds.
NUMBER_CHECK_WAIT_S = 1.5


@dataclass(frozen=True)
class OfferedAction:
    """One action a board offers for a target, as it would be run now."""

    name: str
    category: ActionCategory
    description: str
    #: The pre-commands and then the command, with the target's values filled in: exactly what
    #: would be written to the board, line by line.
    lines: tuple[str, ...]
    danger: str
    needs_argument: bool
    #: The lines carry the number the board gave the target in its own last scan.
    uses_index: bool
    chain_events: tuple[str, ...]
    #: Why the row the number came from may not be the board's own, in a person's words
    #: (:func:`doubt_words`), or empty.
    doubt: str
    #: What the board's number is worth, in a person's words, said with every action on it
    #: (``NUMBER_NOTE`` of its protocol), or empty.
    note: str
    #: What the board's list read at the rows *doubt* and *note* are about, each (number, name
    #: as shown, :func:`shown_name`, ``None`` for a name the app cannot show): those a doubt is
    #: about, then the target's own. Given beside the words, never inside them.
    names: tuple[tuple[int, str | None], ...]
    #: The question the app writes to the board before the lines, to learn which network the
    #: board holds at the number (``NUMBER_CHECK`` of its protocol), or empty.
    check: str


@dataclass(frozen=True)
class PortActions:
    """What the board on one port offers for a target. *firmware* is the name its actions and
    their danger were read with."""

    port: str
    firmware: str
    actions: tuple[OfferedAction, ...]


#: What became of a run. ``missing``, ``changed``, ``busy``, ``needs_confirm``, ``refused`` and
#: ``not_sure`` wrote none of the lines; ``partly`` wrote some of them and ``sent`` all of them.
#: ``unknown``: the write of a line failed in a way that may have put it on the board, and
#: nothing after it was written. ``not_sure``: the board's answer to the run's question did not
#: name the target's network.
RunOutcome = Literal["missing", "changed", "busy", "needs_confirm", "refused", "not_sure",
                     "partly", "sent", "unknown"]
DoubtStamp = tuple[object, int, tuple[str, ...]]


@dataclass(frozen=True)
class ActionRun:
    """What became of one run of an action. *written* counts the lines the app saw written.
    *reason* says in plain words why the run did not start or stopped, and is empty when every
    line went, unless the board's command line was not open (see :func:`send_held`) or the run
    asked the board about its number (see :func:`run_target_action`); for
    ``needs_confirm`` it holds the words to ask with."""

    port: str
    name: str
    lines: tuple[str, ...]
    written: int
    outcome: RunOutcome
    danger: str
    reason: str
    #: The question the run wrote to the board before its lines (:attr:`OfferedAction.check`),
    #: or ``""`` when it wrote none.
    check: str = ""
    #: False when the write of *check* failed in a way that may have put it on the board.
    check_seen: bool = True
    #: A separate yes is needed for an incomplete scan row.
    doubt_question: bool = False
    doubt_stamp: DoubtStamp | None = None
    #: The action went, or may have gone, while its network number was in doubt.
    doubt_sent: bool = False


class ActionResolver:
    """Match each connected device's ``TARGET_ACTIONS`` to the target type. Fill
    ``{mac}``, ``{ssid}``, ``{channel}``, ``{rssi}`` and ``{index}`` from the target. A
    scan index belongs to one device's list, so only the discovering device can offer an
    indexed action, and only with a known index.
    """

    def __init__(self, device_manager: DeviceManager) -> None:
        self._dm = device_manager

    def resolve(self, target: Target) -> dict[str, list[TargetAction]]:
        """Map each port to its list of TargetAction objects. Omit devices with no
        actions for this target type.
        """
        result: dict[str, list[TargetAction]] = {}
        for device in self._dm.list_connected():
            usable = self._usable(device, device.firmware or device.name, target)
            if usable:
                result[device.port] = [
                    self._render_action(a, target) for a in usable
                ]
        return result

    def offers(self, target: Target) -> list[PortActions]:
        """What each connected board offers for *target*, in the order the boards are listed. A
        board that offers nothing is left out. Filtered and rendered as :meth:`resolve` does."""
        offers = []
        for device in self._dm.list_connected():
            firmware = device.firmware or device.name
            actions = tuple(self._offer(a, target, firmware)
                            for a in self._usable(device, firmware, target))
            if actions:
                offers.append(PortActions(device.port, firmware, actions))
        return offers

    def _usable(self, device: Device, firmware: str, target: Target) -> list[TargetAction]:
        protocol_mod = get_protocol_module(firmware)
        if protocol_mod is None:
            return []
        actions = getattr(protocol_mod, "TARGET_ACTIONS", {})
        return [a for a in actions.get(target.target_type, [])
                if self._action_applicable(a, device, target)]

    def _offer(self, action: TargetAction, target: Target, firmware: str) -> OfferedAction:
        rendered = self._render_action(action, target)
        lines = (*rendered.pre_commands, rendered.command_template)
        uses_index = self._uses_index(action)
        doubt = doubt_words(target, action.name) if uses_index else ""
        protocol = get_protocol_module(firmware)
        note = (getattr(protocol, "NUMBER_NOTE", "").format(index=target.extra["index"])
                if uses_index else "")
        check = (getattr(protocol, "NUMBER_CHECK", "").format(index=target.extra["index"])
                 if uses_index else "")
        return OfferedAction(
            name=action.name,
            category=action.category,
            description=action.description,
            lines=lines,
            danger=action_danger(lines, action.category, firmware),
            needs_argument=action.needs_argument,
            uses_index=uses_index,
            chain_events=tuple(action.chain_events),
            doubt=doubt,
            note=note,
            names=names_read(target) if doubt or note else (),
            check=check,
        )

    @staticmethod
    def _uses_index(action: TargetAction) -> bool:
        """True if the action depends on a per-device scan index ({index} in template or a pre-command)."""
        return "{index}" in action.command_template or any(
            "{index}" in c for c in action.pre_commands
        )

    def _action_applicable(self, action: TargetAction, device: object, target: Target) -> bool:
        """Index-based actions are only valid when (a) we actually know this target's scan index and (b) the
        device offering the action is the one that discovered the target — a scan index is meaningful only to
        its own device's list, so firing it cross-device (or with no index) could select the WRONG AP. Without
        a known index we drop the action rather than send a literal/guessed ``{index}`` (lab-safety)."""
        # A value that brings in one of the action's refuse_value characters drops it too: a name
        # with a quote in it cannot be quoted. A line holding more of a character than its
        # template got the rest from a value.
        rendered = self._render_action(action, target)
        filled = zip((*action.pre_commands, action.command_template),
                     (*rendered.pre_commands, rendered.command_template))
        if any(line.count(c) > template.count(c)
               for template, line in filled for c in action.refuse_value):
            return False
        if not self._uses_index(action):
            return True
        extra = getattr(target, "extra", None) or {}
        if extra.get("index") in (None, ""):
            return False
        return getattr(device, "port", None) == getattr(target, "device_source", None)

    def _render_action(self, action: TargetAction, target: Target) -> TargetAction:
        """Create a copy of the action with placeholders filled from the target."""
        rendered = copy.deepcopy(action)
        extra = getattr(target, "extra", None) or {}
        subs = {
            "mac": target.mac,
            "ssid": target.ssid,
            "channel": str(target.channel),
            "rssi": str(target.rssi),
            "index": str(extra.get("index", "")),
        }
        rendered.command_template = self._safe_sub(action.command_template, subs)
        rendered.pre_commands = [self._safe_sub(c, subs) for c in action.pre_commands]
        return rendered

    @staticmethod
    def _safe_sub(template: str, subs: dict[str, str]) -> str:
        """Strip braces and cap each value at 64 characters to prevent recursive
        expansion or injection.
        """
        result = template
        for key, val in subs.items():
            # Control characters trip the serial guard. Braces would let a value expand again.
            safe_val = _CTRL_RE.sub("", val)[:64].replace("{", "").replace("}", "")
            result = result.replace("{" + key + "}", safe_val)
        return result


def action_danger(lines: tuple[str, ...], category: ActionCategory, firmware: str) -> str:
    """The danger of an action that writes *lines* to a board running *firmware*: the worst that
    firmware's reading gives any one line (:func:`safety.command_danger`, as every send of the
    web judges), and at least lab-only for an attack, whatever its words."""
    floor = safety.LAB_ONLY if category is ActionCategory.ATTACK else safety.SAFE
    return safety.worst_of(floor, *(safety.command_danger(line, firmware) for line in lines))


def as_one(lines: Sequence[str]) -> str:
    """The lines of an action as one command, the way a person is asked about them: a line of
    presses is shown as the key (``device_manager.as_shown``)."""
    return " ; ".join(map(as_shown, lines))


#: What a person is told of a row whose scan is doubtful, by the reason a board's parser gave
#: (``extra['doubt']``, as the BW16's gives it), before an action on the row's number.
DOUBT_WORDS = {
    "order": ("This row may not be the board's. In this scan {port} printed number {numbers[1]} "
              "after number {numbers[0]}, and its own list only rises, so a name sent by a device "
              "nearby may have printed a row. {action} acts on the board's own number {index}, "
              "whatever name it has."),
    "twice": ("{port} printed two rows numbered {numbers[0]} in this scan. A name sent by a "
              "device nearby can print a row. The board acts on its own row {index}."),
    "broken": ("In this scan {port} printed a line inside its list that is not a row. A network "
               "name with a line end in it does that, and such a name can print a row of its own. "
               "The board acts on its own row {index}, whatever name it has."),
    "outside": ("This row did not come in a scan the app saw start. The board acts on its own "
                "row {index}, whatever name it has."),
    "names_went": ("The app keeps the names of the newest {numbers[0]} rows of a scan, and this "
                   "one printed more, so it may not name every number the scan gave twice."),
    "still_listing": ("The app asked for a scan while the board was still printing its last "
                      "list, so it cannot tell which list is the new one."),
}
SCAN_AGAIN = "Scan again to be sure."
#: What a person is told last when the board was still printing its last list.
SCAN_WHEN_STOPPED = "Scan again when the list has stopped."


def doubt_words(target: Target, action: str) -> str:
    """Why the row of *target* may not be the board's own, said to a person about to run
    *action* on its number, each reason in turn, or ``""`` for a row whose scan is not
    doubtful. The words name no network: the names a doubt is about are given beside them
    (:func:`names_read`)."""
    doubts = target.extra.get("doubt")
    if not doubts:
        return ""
    said = [DOUBT_WORDS[doubt["reason"]].format(
        port=target.device_source, action=action, index=target.extra.get("index"),
        numbers=doubt["numbers"]) for doubt in doubts]
    last = (SCAN_WHEN_STOPPED if any(doubt["reason"] == "still_listing" for doubt in doubts)
            else SCAN_AGAIN)
    return " ".join((*said, last))


#: The longest a network's name is, in characters: it has 32 bytes at most.
LONGEST_NAME = 32
#: The kinds of character a name from the air is shown without: controls, format and direction
#: marks, and line and paragraph separators. Any of them can move or hide the text after it.
_UNSHOWN = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def shown_name(name: str) -> str | None:
    """*name*, a network's, sent over the air, as the app shows it beside its own words, or
    ``None`` for a name that holds characters and none the app shows: it is not no name."""
    shown = "".join(c for c in name if unicodedata.category(c) not in _UNSHOWN)[:LONGEST_NAME]
    return None if name and not shown else shown


def names_read(target: Target) -> tuple[tuple[int, str | None], ...]:
    """What the board's list read at the rows the doubts of *target* are about, then at its own
    row, each once, as (number, name as shown)."""
    read = [(doubt["numbers"][0], name) for doubt in target.extra.get("doubt") or ()
            for name in doubt["names"]]
    read.append((target.extra["index"], target.ssid))
    return tuple(dict.fromkeys((number, shown_name(name)) for number, name in read))


def ask_words(action: OfferedAction) -> str:
    """The words a person is asked with before *action* runs: why its row may not be the
    board's, what the board's number is worth, the warning for its danger, then what the
    board's list read at the rows they are about, a line each. Empty for an action that has
    none of them."""
    warning = (safety.lab_only_warning_text(as_one(action.lines), action.danger)
               if action.danger else "")
    read = "\n".join(
        f"The board's list read at row {number}: {name}" if name else
        f"The board's list read no name at row {number}." if name == "" else
        f"The board's list read a name at row {number} that the app cannot show."
        for number, name in action.names)
    return "\n\n".join(filter(None, (action.doubt, action.note, warning, read)))


#: Said in place of the note that the board is asked its number first, by a window that writes
#: an action with no question to the board (:func:`ask_words_without_check`).
NOT_ASKED_FIRST = ("This window does not ask the board which network the number stands for now "
                   "before it sends the action.")


def ask_words_without_check(offers: Iterable[PortActions], port: str, name: str,
                            lines: tuple[str, ...], danger: str,
                            settings: dict[str, Any] | None) -> str:
    """Return the confirmation text for :func:`execute_action`, or ``""`` if none is
    due. Match *port* and *lines* against *offers*. A doubtful row always needs
    confirmation, as in :func:`run_target_action`. Otherwise *settings* decide by danger
    (:func:`safety.should_confirm`).

    Use :func:`ask_words` with :data:`NOT_ASKED_FIRST` because the board won't be asked
    its number. If no offer matches, as when the lines changed, use only the danger
    warning for *lines*.
    """
    offered = next((action for offer in offers if offer.port == port
                    for action in offer.actions if action.name == name and action.lines == lines),
                   None)
    doubtful = offered is not None and bool(offered.doubt)
    if not doubtful and not safety.should_confirm(danger, settings):
        return ""
    if offered is None:
        return safety.lab_only_warning_text(as_one(lines), danger)
    return ask_words(replace(offered, danger=danger,
                             note=NOT_ASKED_FIRST if offered.check else offered.note))


#: The most questions whose words the app keeps (:class:`AskedWords`).
MOST_ASKED = 256


class AskedWords:
    """The words the app last asked a person with before each action it asked about, by the
    target's key, the port and the action's name. A yes counts only for the words asked last,
    so it never runs an action whose question changed since, such as a new name at the number
    or a doubt that came. The newest :data:`MOST_ASKED` are kept, and a yes is taken once."""

    def __init__(self) -> None:
        self._words: OrderedDict[tuple, tuple[str, object | None]] = OrderedDict()
        self._lock = threading.Lock()

    def ask(self, key: tuple, words: str, context: object | None = None) -> None:
        with self._lock:
            self._words[key] = (words, context)
            self._words.move_to_end(key)
            if len(self._words) > MOST_ASKED:
                self._words.popitem(last=False)

    def kept(self, key: tuple) -> bool:
        """Whether words are kept for *key*: a question was asked and its yes not yet taken."""
        with self._lock:
            return key in self._words

    def recalled(self, key: tuple) -> tuple[str, object | None] | None:
        """The last question and its state for *key*, if its yes is still pending."""
        with self._lock:
            return self._words.get(key)

    def take(self, key: tuple, words: str) -> bool:
        """Whether *words* are the ones the app asked with last for *key*. When they are, the
        question goes in the same step, so that one yes never runs two requests."""
        with self._lock:
            if self._words.get(key, (None, None))[0] != words:
                return False
            del self._words[key]
            return True

    def take_context(self, key: tuple, words: str) -> tuple[bool, object | None]:
        """Take one yes and the state kept when its question was asked."""
        with self._lock:
            stored = self._words.get(key)
            if stored is None or stored[0] != words:
                return False, None
            del self._words[key]
            return True, stored[1]


def _echo_routed(device_port: str, cmd: str) -> None:
    """Echo routed writes in the persistent terminal via ``activity_log``. A missing GUI
    or PyQt must never affect a send, including in headless runs and tests.
    """
    if not cmd:
        return
    try:
        from src.core.activity_log import activity_log
        activity_log().emit_line("route", f"[{device_port}] > {as_shown(without_secrets(cmd)[0])}")
    except Exception:  # noqa: BLE001 — echoing must never break the send path
        pass


def _log_sent(what: str, port: str, line: str) -> None:
    """Write that *line* went to *port*. The line carries the target's values, a network's name
    among them. INFO gets the first word; DEBUG stops at the first known secret."""
    log.info("%s sent to %s: %s", what, port, first_word(line))
    log.debug("%s sent to %s with details: %s", what, port, without_secrets(line)[0])


#: What :func:`_receipt_of` gives for a failure that carries no receipt at all.
_NO_RECEIPT = object()


def _receipt_of(failure: Exception) -> object:
    """Read only the receipt on *failure* itself, where the serial layer puts one.

    An inherited value says nothing about this write. A class that hides the instance
    dictionary or supplies a receipt descriptor makes the receipt unreadable (``None``).
    Neither lookup runs failure code.
    """
    if type(inspect.getattr_static(failure, "__dict__", None)) is not GetSetDescriptorType:
        return None
    receipt = BaseException.__dict__["__dict__"].__get__(failure, BaseException).get(
        "receipt", _NO_RECEIPT)
    if receipt is not _NO_RECEIPT:
        return receipt
    inherited = inspect.getattr_static(failure, "receipt", _NO_RECEIPT)
    if (inherited is not _NO_RECEIPT
            and inspect.getattr_static(type(inherited), "__get__", None) is not None):
        return None
    return _NO_RECEIPT


def _not_written(failure: Exception) -> bool:
    """Whether the serial layer says that the write which raised *failure* put none of its
    bytes on the port. Only a receipt the serial layer made says so. Anything else in its
    place, or a receipt that cannot be read, proves nothing."""
    return failed_write(failure) is FailedWrite.NOT_WRITTEN


class FailedWrite(Enum):
    """What a write that raised did, as a route that sends a person's line answers it."""

    #: Refused before the port: none of it was handed to the port.
    REFUSED = "refused"
    #: The serial layer's receipt proves that the port took no byte of it.
    NOT_WRITTEN = "not_written"
    #: Some of it may be on the board.
    MAY_HAVE_GONE = "may_have_gone"


def failed_write(failure: Exception) -> FailedWrite:
    """What the write that raised *failure* did: by its receipt first, and by its kind only
    when it carries none. The serial layer gives a receipt to every failure raised once the
    port was handed the write, so one with none was raised before it when it is a refusal of
    the device layer or a ``ValueError``: a line with a control character or one its encoding
    cannot carry. Any other failure with no receipt may have put the line on the board. The
    receipt is read once (:func:`_receipt_of`)."""
    receipt = _receipt_of(failure)
    if receipt is _NO_RECEIPT:
        return (FailedWrite.REFUSED if isinstance(failure, (SendRefused, ValueError))
                else FailedWrite.MAY_HAVE_GONE)
    if (type(receipt) is WriteReceipt
            and receipt.disposition is WriteDisposition.DEFINITELY_NOT_WRITTEN):
        return FailedWrite.NOT_WRITTEN
    return FailedWrite.MAY_HAVE_GONE


#: What a person is told when the board named another network at the number the action uses.
OTHER_NETWORK = ("{port} answered {found} for network number {index}; the app expected "
                 "{target}. A device nearby can write such an answer. The app sent only the "
                 "question {check}. Scan again for fresh numbers, then run the action.")
#: ... when no answer of the board's counted (:func:`answered`).
NO_ANSWER = ("{port} gave no whole answer to {check}, so the app does not know which network "
             "that number is there. A scan that runs prints its rows into the answer, and a name "
             "can break it. The app sent only that question. Stop what the board runs "
             "(stopscan), then run the action again.")
#: ... when the write of the question failed in a way that may have put it on the board.
CHECK_NOT_KNOWN = ("The app cannot tell whether the question {check} reached {port}: {why}. "
                   "It sent nothing of the action. Run the action again.")
#: What is said of an answer that named the target's network: at the end of the words a person
#: is asked with, or as the reason of a run that asked nothing.
ANSWERED = ("The app asked {port} which network number {index} is, and it answered {found}, "
            "this network's address. A device nearby can send a name that writes that answer, "
            "so the app is not sure of it.")
OTHER_WRITE = ("Something else was written to {port} while the app waited for {check}. "
               "The app sent nothing of the action. Run the action again.")
HELD_AFTER_CHECK = ("Another action holds {port} after the app wrote the question {check}. "
                    "The app sent only that question. Run the action again.")
ROW_QUESTION = ("A scan row on {port} was incomplete. The app cannot be sure which network "
                "number {index} stands for. You chose {network}. It sent only the question "
                "{check}. Send the action anyway?")
ROW_SENT = ("The app sent network number {index} on {port} while it could not be sure which "
            "network that number stands for.")
ROW_MAY_SENT = ("The app may have sent network number {index} on {port} while it could not be "
                "sure which network that number stands for.")
BARE_QUESTION = ("The whole answer to {check} on {port} named {network}, the address you chose. "
                 "Beside it, {bare_line}. A name in a running scan can write an address line. Stop "
                 "the scan with stopscan before checking again to keep names out of the "
                 "answer. The app sent only the question {check}. Send the action anyway?")
BARE_SENT = ("Beside the whole answer for {network}, the app read {bare_line}. A name in a "
             "running scan can write an address line.")
READER_NOT_SURE = ("The scan reader for {port} changed or was unavailable while the app "
                   "checked {check}. The app cannot tell which network that number stands for. "
                   "It sent only the question. Stop the scan and scan again before running "
                   "the action.")


def answered(heard: Sequence[tuple[str, dict]], index: int) -> str:
    """The address, in lower case, that the board gave for its network number *index*, read
    from the events (kind, data) its parser gave after the question, or ``""`` when no answer
    counts. One counts only when exactly one ``ap_info`` for *index* came, no
    ``ap_info_not_sure`` named *index* or no number, and its address is not empty and not all
    zeros, which is what the board prints for a number its list does not hold."""
    found = [data["bssid"] for kind, data in heard if kind == "ap_info" and data["index"] == index]
    doubted = any(kind == "ap_info_not_sure"
                  and (not data or index in (data.get("index"), data.get("also")))
                  for kind, data in heard)
    if doubted or len(found) != 1 or not found[0].strip("0:"):
        return ""
    return found[0]


def _never_sent(port: str, line: str) -> str:
    """Why *line* of a run is never written to *port*, in a refusal's words, or ``""``: more
    presses than one write carries, or a line of text that holds a control character. A line
    end at its end is the serial layer's to take, as for any line."""
    presses = presses_in(line)
    if presses > MOST_PRESSES:
        return (f"{port} is not sent {presses} presses of Ctrl+C in one write. One write carries "
                f"1 to {MOST_PRESSES}. Nothing was sent.")
    if not presses and _CTRL_RE.search(line.rstrip("\r\n")):
        return f"{port} is not sent a command that holds a control character. Nothing was sent."
    return ""


def _refused_whole(port: str, lines: tuple[str, ...]) -> str:
    """Why a run of *lines* is refused before any of them goes (:func:`_never_sent`), or
    ``""``, so that no line goes without the ones the person was shown after it."""
    return next(filter(None, (_never_sent(port, line) for line in lines)), "")


def _write_lines(dm: DeviceManager, port: str, binding: ConnectionBinding,
                 lines: tuple[str, ...], origin: Origin,
                 stopping: Stop | None,
                 before_write: BeforeWrite | None = None) -> tuple[int, str, bool, bool]:
    """Write *lines* to *port* in order, bound to *binding*, *stopping* when they are a stop
    (see ``DeviceManager.send_text``), until one is not written. A line
    made only of ``device_manager.CTRL_C`` is that many presses of the key, and every other
    line is sent as a line. Gives how many were written, the words of what stopped the rest,
    whether the line it stopped at may have reached the board all the same, and whether the
    board's command line was open for every line written (see ``DeviceManager.send_text``).
    An error of the write itself says nothing of that, whatever its type: only its receipt
    does."""
    written, heard = 0, True
    for line in lines:
        try:
            if written:
                dm.wait_for_answer(binding)
            check = {"before_write": before_write} if before_write is not None else {}
            if presses := presses_in(line):
                went = dm.send_interrupt(port, presses, origin=origin, bound=binding,
                                         stop=stopping, **check)
            else:
                went = dm.send_text(port, line, origin=origin, bound=binding, stop=stopping,
                                    **check)
        except Exception as failure:  # noqa: BLE001 - the run gives its account whatever failed
            end = failed_write(failure)
            # Without a receipt, only the device layer's own refusal proves nothing was sent. A
            # bare ValueError leaves delivery uncertain.
            uncertain = end is FailedWrite.MAY_HAVE_GONE or (
                end is FailedWrite.REFUSED and not isinstance(failure, SendRefused))
            return written, str(failure), uncertain, heard
        _echo_routed(port, line)
        written += 1
        heard = heard and went
    return written, "", False, heard


def send_held(dm: DeviceManager, port: str, binding: ConnectionBinding,
              lines: tuple[str, ...], origin: Origin, *,
              wait: float = 0.0, stopping: Stop | None = None,
              before_write: BeforeWrite | None = None) -> tuple[RunOutcome, int, str]:
    """Hold *port* and write *lines* to it in order, bound to *binding*, until one is not
    written (see :meth:`DeviceManager.hold` and :func:`_write_lines`). A port another run
    holds is waited for up to *wait* seconds. The lines of STOP ALL are sent *stopping*.

    Every line is read first: a run that holds a line the app never writes
    (:func:`_never_sent`) is refused whole, before the port is held, so that no line goes
    without the ones the person was shown after it.

    Gives what became of them (``busy``: another run held the port and nothing was written;
    else ``refused``, ``partly``, ``sent`` or ``unknown``), how many lines the app saw written,
    and in plain words why the rest were not. When every line went the words are empty, or
    ``device_manager.FLIPPER_LINE_LOW`` when the board's command line was not open for one of
    them."""
    if refusal := _refused_whole(port, lines):
        return "refused", 0, refusal
    try:
        with dm.hold(port, binding, wait=wait):
            went = _write_lines(dm, port, binding, lines, origin, stopping, before_write)
    except PortRunning as running:
        return "busy", 0, str(running)
    return _outcome(port, lines, *went)


def _outcome(port: str, lines: tuple[str, ...], written: int, stop: str, uncertain: bool,
             heard: bool) -> tuple[RunOutcome, int, str]:
    """What became of the *lines* of a run held on *port*, from :func:`_write_lines`' account
    of them, as :func:`send_held` gives it."""
    total = len(lines)
    if uncertain:
        return "unknown", written, (
            f"The app cannot tell whether command {written + 1} of {total} reached "
            f"{port}: {stop.rstrip('.')}. Nothing after it was sent.")
    if written == total:
        return "sent", written, "" if heard else FLIPPER_LINE_LOW.format(port=port)
    if written == 0:
        return "refused", written, stop
    # A refusal says that nothing was sent, which is true only of the line it refused.
    refused = " ".join(stop.replace("Nothing was sent.", "").split()).rstrip(".")
    return "partly", written, (f"{written} of {total} commands went to {port}. "
                               f"The next was not sent: {refused}. The rest were not sent.")


@dataclass(frozen=True)
class ChosenStopRun:
    outcome: RunOutcome
    written: int
    detail: str
    selection: FirmwareSelection | None
    lines: tuple[str, ...]


def send_chosen_stop(dm: DeviceManager, port: str, binding: ConnectionBinding,
                     lines_for: Callable[[str], tuple[tuple[str, ...], str]],
                     origin: Origin, *, wait: float, stopping: Stop,
                     before_write: BeforeWrite | None = None) -> ChosenStopRun:
    """Select STOP ALL under the port hold, then admit each line against that generation.
    *before_write* is called as each line is about to be written (see ``_write_lines``)."""
    written, heard = 0, True
    selection = None
    lines: tuple[str, ...] = ()

    def done(outcome: RunOutcome, written: int, detail: str) -> ChosenStopRun:
        return ChosenStopRun(outcome, written, detail, selection, lines)

    try:
        with dm.hold(port, binding, wait=wait):
            with dm.firmware_choice(port):
                selection = dm.stop_selection(port)
                if selection is None:
                    return done("refused", 0, f"No live connection on {port}. Nothing was sent.")
                lines, refusal = lines_for(selection.firmware)
                if not lines:
                    return done("refused", 0, refusal)
                if refusal := next(filter(None, (_never_sent(port, line) for line in lines)), ""):
                    return done("refused", 0, refusal)
                went, refusal, uncertain, heard = _write_lines(
                    dm, port, binding, lines[:1], origin, stopping, before_write)
                written += went
            for line in lines[1:] if written else ():
                try:
                    dm.wait_for_answer(binding)
                except Exception:  # noqa: BLE001 - no later line was attempted
                    return done("partly", written, (
                        f"{written} of {len(lines)} STOP ALL lines went to {port}. The app "
                        "could not wait for the next answer. No later line went. "
                        "The board may still be transmitting."))
                with dm.firmware_choice(port):
                    if not dm.selection_is_current(port, selection.generation):
                        return done("partly", written, (
                            f"The firmware choice changed after {written} of {len(lines)} STOP ALL "
                            f"lines went to {port}. No later line went. "
                            "The board may still be transmitting."))
                    went, refusal, uncertain, line_heard = _write_lines(
                        dm, port, binding, (line,), origin, stopping, before_write)
                    written += went
                    heard = heard and line_heard
                if not went:
                    break
    except PortRunning as running:
        return done("busy", 0, str(running))
    if uncertain:
        return done("unknown", written, (
            f"The app cannot tell whether command {written + 1} of {len(lines)} reached "
            f"{port}: {refusal.rstrip('.')}. Nothing after it was sent."))
    if written == len(lines):
        return done("sent", written, "" if heard else FLIPPER_LINE_LOW.format(port=port))
    if not written:
        return done("refused", 0, refusal)
    refused = " ".join(refusal.replace("Nothing was sent.", "").split()).rstrip(".")
    return done("partly", written, (f"{written} of {len(lines)} commands went to {port}. "
                                    f"The next was not sent: {refused}. The rest were not sent."))


def execute_action(
    action: TargetAction,
    device_port: str,
    device_manager: DeviceManager,
    event_bus: object | None = None,
    *,
    origin: Origin,
) -> bool:
    """Execute a target action on a specific device.

    Sends pre_commands first (e.g., select AP), then the main command, each through
    :meth:`DeviceManager.send_text`, which stamps the firmware's terminator and refuses a board
    that may not be written to. Every line is bound to the connection the run starts on, so a
    command whose pre-command went to one board never goes to another connected in its place.
    Returns ``True`` if the command was sent, ``False`` when the port has no live connection.

    Args:
        action: The resolved :class:`TargetAction` to execute.
        device_port: Serial port of the device to send commands to.
        device_manager: Active :class:`DeviceManager` instance.
        event_bus: Optional :class:`EventBus` to publish an
            ``action.executed`` event on success.
        origin: Who decided to run this action. The caller that took the request knows.

    Raises:
        SendRefused: The board is at its Dead Man's Switch prompt, this is the app's own action
            and the board has not been identified, the port has another connection than the
            one the run started on, or another run holds the port. Nothing further is sent.
    """
    binding = device_manager.bind(device_port)
    if binding is None:
        log.warning("No active connection on %s", device_port)
        return False

    with device_manager.hold(device_port, binding):
        for pre_cmd in action.pre_commands:
            device_manager.send_text(device_port, pre_cmd, origin=origin, bound=binding)
            _log_sent("Pre-command", device_port, pre_cmd)
            _echo_routed(device_port, pre_cmd)

        device_manager.send_text(device_port, action.command_template, origin=origin,
                                 bound=binding)
        _log_sent("Action", device_port, action.command_template)
        _echo_routed(device_port, action.command_template)

    if event_bus and hasattr(event_bus, "publish"):
        event_bus.publish("action.executed", {
            "action": action.name,
            "device": device_port,
            "command": action.command_template,
        })

    return True


def run_target_action(
    dm: DeviceManager,
    target: Target,
    port: str,
    name: str,
    *,
    lines: Sequence[str],
    origin: Origin,
    confirmed: bool,
    acknowledged_doubt: bool = False,
    settings: dict[str, Any] | None,
    asked: AskedWords,
    busy: Callable[[str], bool] | None = None,
    bus: EventBus | None = None,
    hear: TargetIngestor | None = None,
) -> ActionRun:
    """Run *name* only if the board still offers it for *target* with the exact *lines*
    shown. Check for a flash, a live connection and another run holding the port before
    writing. The caller relays :attr:`ActionRun.reason` to the person.

    Require literal ``True`` when *settings* call for confirmation. A doubtful row
    number always needs it. Only the last question for this target, port and action
    counts. Ask again if *asked* has no matching words. Consume a yes once and restore
    it on ``busy`` or ``refused`` when nothing went. With no connection or a blocked
    board check, ask if confirmation is still due. Otherwise refuse the run.

    Confirm before asking the board about a number (:attr:`OfferedAction.check`).
    :func:`_checked_run` releases the port while waiting and abandons the action if
    another write intervenes. Only *hear* can supply an answer. After a match, an
    incomplete scan row needs separate consent unless Safety disables that question. A
    yes repeats the board check. A new incomplete row needs fresh consent.

    Send each line as *origin* through :meth:`DeviceManager.send_text` on the same
    connection. Stop on the first refusal or failed write. On an unidentified board,
    :meth:`DeviceManager.wait_for_answer` gives each line time to trigger a Dead Man's
    Switch prompt that stops the rest. Only refusal or a serial receipt showing zero
    bytes proves nothing went. Any other failure leaves the write uncertain.

    Publish ``action.executed`` once on *bus* if any line may have reached the board.
    Neither ``partial`` nor ``unknown`` opens a capture window.
    """
    found = next(((offer.firmware, action) for offer in ActionResolver(dm).offers(target)
                  if offer.port == port for action in offer.actions if action.name == name), None)
    if found is None:
        return ActionRun(port, name, (), 0, "missing", safety.SAFE,
                         "That board offers no action of that name for this target now. "
                         "Nothing was sent.")
    firmware, offered = found

    def not_run(outcome: RunOutcome, reason: str) -> ActionRun:
        return ActionRun(port, name, offered.lines, 0, outcome, offered.danger, reason)

    if tuple(lines) != offered.lines:
        return not_run("changed", "The commands of this action changed since the list was made, "
                                  "for example a new scan number. Nothing was sent. "
                                  "Look at the list again.")
    if busy is not None and busy(port):
        return not_run("busy", f"{port} is busy with a flash. Nothing was sent.")
    question = (target.key, port, name)
    ask_doubt = safety.confirmation_required(safety.LAB_ONLY, settings)
    must_ask = bool(offered.doubt) or safety.confirmation_required(offered.danger, settings)
    doubt_key = (target.key, port, name, offered.lines, ask_words(offered), "row")
    pending_words = asked.recalled(doubt_key) if offered.check else None
    pending_doubt = pending_words is not None
    accepted_doubt: DoubtStamp | None = None

    def ask(words: str) -> ActionRun:
        asked.ask(question, words)
        return not_run("needs_confirm", words)

    def unreached(outcome: RunOutcome, reason: str) -> ActionRun:
        # Ask before checking the port, even when confirmation cannot count.
        if must_ask and (confirmed is not True or not asked.kept(question)):
            return ask(ask_words(offered))
        return not_run(outcome, reason)

    binding = dm.bind(port)
    if binding is None:
        return unreached("refused", f"{port} has no live connection. Nothing was sent.")
    if offered.check:
        if pending_doubt:
            if ask_doubt and acknowledged_doubt is not True:
                return ActionRun(port, name, offered.lines, 0, "needs_confirm",
                                 offered.danger, pending_words[0], doubt_question=True)
            taken, stamp = asked.take_context(doubt_key, pending_words[0])
            if not taken:
                return ActionRun(port, name, offered.lines, 0, "needs_confirm",
                                 offered.danger, pending_words[0], doubt_question=True)
            accepted_doubt = stamp
        words = ask_words(offered) if must_ask else ""
        if (words and not pending_doubt
                and (confirmed is not True or not asked.take(question, words))):
            return ask(words)
        try:
            run = _checked_run(dm, binding, target, offered, port, origin=origin, hear=hear,
                               wait=getattr(get_protocol_module(firmware), "NUMBER_CHECK_WAIT_S",
                                            NUMBER_CHECK_WAIT_S),
                               ask_doubt=ask_doubt,
                               acknowledged_doubt=accepted_doubt)
        except PortRunning as running:
            if words:
                asked.ask(question, words)
            return unreached("busy", str(running))
        if run.doubt_question:
            asked.ask(doubt_key, run.reason, run.doubt_stamp)
        if words and run.outcome == "refused":
            asked.ask(question, words)
    else:
        words = ask_words(offered) if must_ask else ""
        if words and (confirmed is not True or not asked.take(question, words)):
            return ask(words)
        outcome, written, reason = send_held(dm, port, binding, offered.lines, origin)
        if words and outcome in ("busy", "refused"):
            # Nothing was written, so the confirmation still stands.
            asked.ask(question, words)
        run = ActionRun(port, name, offered.lines, written, outcome, offered.danger, reason)
    if bus is not None and (run.written or run.outcome == "unknown"):
        bus.publish("action.executed", {
            "action": name,
            "port": port,
            "target_mac": target.mac,
            "target_ssid": target.ssid,
            "status": "partial" if run.outcome == "partly" else run.outcome,
            "detail": as_one(lines_without_secrets(offered.lines[:run.written])[0]),
            "chain_events": list(offered.chain_events),
            "source": "target",
        })
    return run


def _checked_run(dm: DeviceManager, binding: ConnectionBinding, target: Target,
                 offered: OfferedAction, port: str, *, origin: Origin,
                 hear: TargetIngestor | None, wait: float, ask_doubt: bool,
                 acknowledged_doubt: DoubtStamp | None) -> ActionRun:
    """Run *offered*, an action on a number of the board's list. Ask the board which
    network it holds at that number, then write the action if no other line went to the port.

    The question (:attr:`OfferedAction.check`) is written as *origin*, through
    :meth:`DeviceManager.send_text` as every line, so a board at its gate or one the app may not
    write to on its own gets it no more than the lines. It transmits nothing. The events the
    port's parser gives are heard from just before it is written until *wait* seconds after.
    The question and action have separate port holds, so other writes can go during the wait.
    Unless the board's answer counts (:func:`answered`) and its address is the target's network
    (for a client, the access point it was seen with), the run ends ``not_sure`` and none of
    the lines goes. A matching address is no proof, as a device nearby can write the answer.
    If a scan row was incomplete, the app asks separately before sending, unless Safety turned
    questions off. A yes repeats the board check and counts only if no new incomplete row came.
    Any other line written during the wait gives up the action.

    Raises:
        PortRunning: Another run held *port* before the question. Nothing was written.
    """
    index = target.extra["index"]
    network = (target.extra["ap_mac"] if target.target_type is TargetType.CLIENT
               else target.mac).lower()

    def run(outcome: RunOutcome, reason: str, written: int = 0, check: str = offered.check,
            seen: bool = True, *, doubt_question: bool = False,
            doubt_stamp: DoubtStamp | None = None,
            doubt_sent: bool = False) -> ActionRun:
        return ActionRun(port, offered.name, offered.lines, written, outcome, offered.danger,
                         reason, check, seen, doubt_question, doubt_stamp, doubt_sent)

    if refusal := _refused_whole(port, offered.lines):
        return run("refused", refusal, check="")
    heard: list[tuple[str, dict]] = []
    watching = False
    other_wrote = False
    parser = hear.parser_for(port) if hear is not None else None
    row_doubt = parser.number_check_doubt() if parser is not None else None

    def on_event(event: Any, from_port: str) -> None:
        if from_port == port:
            heard.append((event.event_type, event.data))

    def on_writing(from_port: str, _line: str) -> None:
        nonlocal other_wrote
        if watching and from_port == port:
            other_wrote = True

    if hear is not None:
        hear.add_event_observer(on_event)
    dm.on_command_writing(on_writing)
    try:
        with dm.hold(port, binding):
            sent, stop, uncertain, _open = _write_lines(
                dm, port, binding, (offered.check,), origin, None)
            watching = bool(sent)
        if uncertain:
            return run("not_sure", CHECK_NOT_KNOWN.format(
                check=offered.check, port=port, why=stop.rstrip(".")), seen=False)
        if not sent:
            return run("refused", stop, check="")
        time.sleep(wait)
        try:
            with dm.hold(port, binding):
                if other_wrote:
                    return run("not_sure", OTHER_WRITE.format(port=port, check=offered.check))
                if hear is not None:
                    current = hear.parser_for(port)
                    if current is not parser or row_doubt is None:
                        return run("not_sure", READER_NOT_SURE.format(
                            port=port, check=offered.check))
                found = answered(heard, index)
                if not found:
                    return run("not_sure", NO_ANSWER.format(port=port, check=offered.check))
                if found != network:
                    return run("not_sure", OTHER_NETWORK.format(
                        port=port, index=index, found=found, target=network,
                        check=offered.check))
                bare_addresses = set()
                for position, (kind, data) in enumerate(heard):
                    raw = data.get("message", "") if kind == "info" else ""
                    extra_address = re.fullmatch(r"\s*BSSID:\s*([\da-fA-F:]{17})\s*", raw)
                    if extra_address and extra_address.group(1).lower() != network:
                        address = extra_address.group(1).lower()
                        # After a forged whole match, the true answer can be read as a
                        # legacy multi-line AP record. Its ESSID, BSSID, channel and
                        # completed AP event are a whole other-address answer.
                        complete_other = (
                            position > 0 and position + 2 < len(heard) and
                            heard[position - 1][0] == "info" and
                            heard[position - 1][1].get("message", "").startswith("ESSID:") and
                            heard[position + 1][0] == "info" and
                            heard[position + 1][1].get("message", "").startswith("Channel:") and
                            heard[position + 2][0] == "ap_found" and
                            heard[position + 2][1].get("bssid", "").lower() == address and
                            not heard[position + 2][1].get("name_incomplete"))
                        if complete_other:
                            return run("not_sure", OTHER_NETWORK.format(
                                port=port, index=index, found=address, target=network,
                                check=offered.check))
                        bare_addresses.add(address)
                bare_addresses = tuple(sorted(bare_addresses))
                current_doubt = current.number_check_doubt() if hear is not None else (False, 0)
                row_unsure = (row_doubt is not None and
                              (row_doubt[0] or current_doubt[1] != row_doubt[1]))
                under_doubt = bool(row_unsure or bare_addresses)
                stamp = (parser, current_doubt[1], bare_addresses)
                if bare_addresses:
                    named = " and ".join(bare_addresses)
                    bare_line = ("a separate address line naming " if len(bare_addresses) == 1
                                 else "separate address lines naming ") + named
                    question_words = ("A scan row on {port} was incomplete. ".format(port=port)
                                      if row_unsure else "") + BARE_QUESTION.format(
                                          port=port, index=index, network=network,
                                          check=offered.check, bare_line=bare_line)
                else:
                    question_words = ROW_QUESTION.format(
                        port=port, index=index, network=network, check=offered.check)
                if under_doubt and ask_doubt and (
                        acknowledged_doubt is None or
                        acknowledged_doubt[0] is not parser or
                        acknowledged_doubt[1] != row_doubt[1] or
                        current_doubt[1] != row_doubt[1] or
                        not set(bare_addresses).issubset(acknowledged_doubt[2])):
                    return run("needs_confirm", question_words,
                        doubt_question=True, doubt_stamp=stamp)
                dm.remove_command_writing_callback(on_writing)
                said = ANSWERED.format(port=port, index=index, found=found)
                if under_doubt:
                    said += " " + ROW_SENT.format(port=port, index=index)
                if bare_addresses:
                    said += " " + BARE_SENT.format(network=network, bare_line=bare_line)
                went = _write_lines(dm, port, binding, offered.lines, origin, None)
        except PortRunning:
            if other_wrote:
                return run("not_sure", OTHER_WRITE.format(port=port, check=offered.check))
            return run("not_sure", HELD_AFTER_CHECK.format(port=port, check=offered.check))
    finally:
        dm.remove_command_writing_callback(on_writing)
        if hear is not None:
            hear.remove_event_observer(on_event)
    outcome, written, reason = _outcome(port, offered.lines, *went)
    may_have_sent = bool(written or outcome == "unknown")
    if under_doubt and may_have_sent and outcome != "sent":
        words = ROW_SENT if written else ROW_MAY_SENT
        reason += " " + words.format(port=port, index=index)
        if bare_addresses:
            reason += " " + BARE_SENT.format(network=network, bare_line=bare_line)
    return run(outcome, said if outcome == "sent" else reason, written,
               doubt_sent=bool(under_doubt and may_have_sent))
