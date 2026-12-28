"""Boards that wait at a password prompt, boards whose firmware is not proven, and what is kept
of an unlock or of the app's work.

Every send goes through the route the older pages use, so its checks, its limiter and its
activity record are the same whoever asks. What this module adds is the review, and that a
password goes only to the board and the prompt the review spoke of.
"""

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum
from typing import Annotated, Literal

from flask import current_app
from werkzeug.exceptions import HTTPException

from src.core.broadcast import (
    KIND_BEHIND_NODE,
    KIND_FIRMWARE_UNKNOWN,
    KIND_FLASHING,
    KIND_UNSUPPORTED,
    BroadcastPlan,
    BroadcastVerb,
    only_stop_of,
    stop_lines,
    stop_of,
    waiting_stop_sends,
)
from src.core.device_manager import (
    RESET_BOARD,
    ConnectionBinding,
    PortState,
    can_choose_firmware,
    gate_is_sure,
    gate_why,
)
from src.models.device import Device
from src.protocols import PROTOCOL_DISPLAY_NAMES, PROTOCOLS, resolve_protocol_name

from ..kit.commands import (
    ERASES,
    WRITES,
    Key,
    Limit,
    Offer,
    Panel,
    Refused,
    Reply,
    Secret,
    Shown,
    Subject,
    Uncertain,
    Words,
)
from ..kit.dispatch import fixed_view
from ..kit.providers import board_id
from .wire_ports import _scope

PANEL = Panel("inventory", "board-gate", "Locked and unnamed boards", dock="main", note=(
    "A name you give lasts until you take it back, unplug the board or close the app."))
CONTEXT = ("grid", "document")
MENU = ("Tools", "Devices", "Inventory", "Locked and unnamed boards")
BoardKey = Annotated[Key, re.compile("[0-9a-f]{64}"), Shown(hidden=True)]
GONE = "This board is not connected any more. Nothing was sent."
CHANGED = "The selection changed. Nothing was sent. Read the board's row again."
REFUSALS = {400: "invalid", 401: "denied", 403: "denied", 404: "missing", 409: "conflict",
            429: "rate"}

Prompt = Literal[
    "Password prompt", "Perhaps a password prompt", "Asks for the password to erase itself",
    "Refused a line, its prompt was not seen", "Not clear", "A gate line behind an LxveNode"]

# The value is the name the app's own route takes, the word what a person reads.
Firmware = Enum("Firmware", {name: name for name in PROTOCOLS if can_choose_firmware(name)})
FIRMWARE_WORDS = {item.value: PROTOCOL_DISPLAY_NAMES.get(item.value, item.value) for item in Firmware}


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Unlock:
    board: BoardKey
    password: Annotated[Secret, Limit(1, 256), Shown(label="Board password")]


@dataclass(frozen=True)
class OneBoard:
    board: BoardKey


@dataclass(frozen=True)
class Name:
    board: BoardKey
    firmware: Annotated[Firmware, Words(FIRMWARE_WORDS), Shown(label="Firmware")]


@dataclass(frozen=True)
class PutAside:
    note: Annotated[Key, re.compile(r"(unlock|work):[^\x00-\x1f]{1,64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Waiting:
    id: str
    board: str
    shows: Annotated[Prompt, Shown(label="What it shows")]
    tries: Annotated[int | None, Shown(label="Tries left", empty="Not said")]
    unlock: Offer | None


@dataclass(frozen=True)
class Unproven:
    id: str
    board: str
    firmware: Annotated[str | None, Shown(empty="Not known")]
    named: Annotated[Literal["Nobody", "Remembered, not proven", "You, not proven", "You, proven"],
                     Shown(label="Named by")]
    stop: Annotated[str, Shown(label="STOP ALL")]
    identify: Offer | None
    name: Offer | None
    take_back: Offer | None


@dataclass(frozen=True)
class Note:
    id: str
    board: str
    about: Literal["An unlock", "Work of this app"]
    checked: Offer | None


@dataclass(frozen=True)
class Boards:
    waiting: Annotated[list[Waiting], Shown(label="Boards at a password prompt",
                                            empty="No board waits for a password.")]
    said: Annotated[list[str], Shown(label="What the waiting boards said", empty="")]
    open: Annotated[list[Unproven], Shown(label="Connected boards whose firmware is not proven",
                                          empty="Every connected board is identified.")]
    open_said: Annotated[list[str], Shown(label="What STOP ALL leaves out", empty="")]
    notes: Annotated[list[Note], Shown(label="To check yourself", empty="Nothing to check.")]
    note_words: Annotated[list[str], Shown(label="What to check", empty="")]


@dataclass(frozen=True)
class Said:
    words: Annotated[str, Shown(hidden=True)]


def _boards(call) -> Iterator[tuple[str, Device]]:
    """The registered boards of the page's document, by their row id. A page opened on one
    board finds no other."""
    manager = call.services.field.device_manager
    for device in manager.list_devices():
        choice = manager.stop_selection(device.port)
        if choice is None:
            continue
        key = board_id(device.port, choice.generation)
        if key in call.document.objects:
            yield key, device


def _connected(call, board: str) -> tuple[str, ConnectionBinding]:
    manager = call.services.field.device_manager
    for key, device in _boards(call):
        if key == board and (bound := manager.bind(device.port)) is not None:
            return device.port, bound
    raise Refused("missing", GONE)


def _shows(port: str, watch) -> tuple[Prompt, bool]:
    """What the board of *watch*'s gate shows, and whether the watch would take an unlock."""
    if watch.erase_asked:
        return "Asks for the password to erase itself", False
    if watch.mask_uncertain or watch.awaiting_link_prompt:
        return "Not clear", False
    if not watch.prompt:
        return "Refused a line, its prompt was not seen", False
    takes = watch.port == port
    if watch.relay:
        return "A gate line behind an LxveNode", takes
    return ("Perhaps a password prompt" if watch.doubt else "Password prompt"), takes


def _said(port: str, watch) -> str:
    """A full sentence for a waiting board: what it printed, then what the app makes of it."""
    if watch.port != port:
        return f"{port} talks through {watch.port}, and the prompt was read there."
    clear = not (watch.mask_uncertain or watch.awaiting_link_prompt)
    words = []
    # The app masks a sent password in these lines. A masked "password" in the prompt's own
    # words would tell which word was sent.
    if clear and not watch.password_sent:
        printed = [f"“{line}”" for line in (watch.prompt, watch.notice) if line]
        if printed:
            words.append(f"{port} printed {', then '.join(printed)}.")
    if watch.erase_asked and not watch.relay:
        words.append(f"{port} asks for its password to erase itself. Nothing is sent. "
                     f"{RESET_BOARD}")
    elif clear and not watch.prompt and not watch.relay:
        words.append(f"{port} refused a line as a wrong password, and the app did not see its "
                     f"prompt. {RESET_BOARD}")
    elif why := gate_why(watch):
        words.append(why)
    return " ".join(words) or f"{port} shows its password prompt."


def _tries(left: int | None) -> str:
    if left is None:
        return ("The board has not said how many tries are left. It may be the last: it counts "
                "wrong passwords across restarts, allows 2 unless its owner chose another number, "
                "and erases itself after the last.")
    if left <= 1:
        count = "One try is left." if left == 1 else "The board says no try is left."
        return f"{count} A wrong password erases the board now."
    return (f"{left} tries are left. A wrong password uses one. After the last the board erases "
            "itself.")


def _named(firmware: str) -> str | None:
    """The firmware's name as a person reads it, or None for one the app does not know."""
    known = resolve_protocol_name(firmware) if firmware.strip() else None
    return PROTOCOL_DISPLAY_NAMES.get(known, known) if known and known != "generic" else None


def _stop_plan() -> BroadcastPlan | None:
    """What STOP ALL would do now, as its own planner decides it. Nothing is sent."""
    hub = current_app.config.get("cc_hub")
    return hub.broadcast.plan(BroadcastVerb.STOP_ALL) if hub is not None else None


def _owes(call, port: str) -> str:
    """What waits for the board on *port* of a STOP ALL another run held back, or nothing. It
    waits whatever name the board has, so a plan by its name does not tell."""
    manager = call.services.field.device_manager
    bound = manager.bind(port)
    if bound is None or manager.pending_stop_id(port, bound) is None:
        return ""
    return f"An earlier STOP ALL still waits for {port}."


def _only(sends: tuple[str, tuple[str, ...]]) -> str:
    whose, lines = sends
    return only_stop_of(_named(whose) or whose, lines)


def _waiting_words(port: str, by_name: str) -> str:
    """What a review says of a STOP ALL that waits. *by_name* is what it sends under each name
    the board may have by then: whether it goes before the change or after is not known here."""
    return (f"A STOP ALL already waits for {port}. It sends nothing before the port is free. What "
            f"it sends then depends on the name {port} has at that moment: {by_name}. It may send "
            "only some of these lines, or none. The activity record says how it ends.")


def _stop_words(device: Device, name: str | None, through: bool,
                plan: BroadcastPlan | None, owes: str) -> tuple[str, str]:
    """What STOP ALL does with *device* by its own *plan*, for the row, and a sentence when it
    sends nothing. *through* is for a board reached over a node, *owes* what still waits for
    it (:func:`_owes`)."""
    port = device.port
    quiet = f"{port} may still be transmitting."
    if plan is None:
        return "Not known", f"The app cannot say what STOP ALL would send {port}."
    if owes:
        return "A STOP ALL already waits", f"{owes} Another press sends nothing more. {quiet}"
    for command in plan.concrete:
        if command.port == port:
            return f"Sends {stop_of(name, command.lines)}", ""
    kind = plan.kinds.get(port)
    if through or kind == KIND_BEHIND_NODE:
        return "Sends nothing through a node", (
            f"STOP ALL sends nothing through {port}. The board behind it may still be "
            "transmitting: stop it at the board itself.")
    if kind == KIND_UNSUPPORTED:
        return "Has no stop line for it", f"STOP ALL has no stop line for {name}. {quiet}"
    if kind == KIND_FLASHING:
        return "Skips it", f"STOP ALL skips {port} while a flash uses it."
    if kind == KIND_FIRMWARE_UNKNOWN:
        return "Skips it", (f"STOP ALL sends {port} nothing until it has a name. It may still be "
                            "transmitting.")
    return "Skips it", f"STOP ALL sends {port} nothing now. {quiet}"


def _unproven(call, key: str, device: Device, plan) -> tuple[Unproven, str] | None:
    """The row of a connected board that is not at a gate and not identified by its own answer
    alone, with what STOP ALL leaves out."""
    manager = call.services.field.device_manager
    port, state = device.port, manager.port_state(device.port)
    if state is None or state is PortState.GATED:
        return None
    name, chosen = _named(device.firmware), device.firmware_forced
    proven = state is PortState.IDENTIFIED
    if name and proven and not chosen:
        return None
    # A node link writes through its gateway's port. Its board is named by its own answer only.
    through = bool(getattr(manager.get_connection(port), "gateway_port", None))
    node = through or resolve_protocol_name(device.firmware) == "lxvenode"
    stop, said = _stop_words(device, name, through, plan, _owes(call, port))
    acts = call.access.role == "operator"
    return Unproven(
        key, port, name,
        "Nobody" if name is None else "Remembered, not proven" if not chosen
        else "You, proven" if proven else "You, not proven", stop,
        identify.offer(board=key) if acts else None,
        name_by_hand.offer(board=key) if acts and not node else None,
        take_back.offer(board=key) if acts and chosen else None), said


def _notes(call) -> dict[str, tuple[str, str, bool]]:
    """Each note a person settles by looking at the board, by its key: the port, the words and
    whether it can be put aside. A page opened on one board has that board's notes alone."""
    state = current_app.extensions["cc_safety_state"]()
    only = {device.port for _, device in _boards(call)} if _scope(call) else None
    found = {}
    for kind, entries in (("unlock", state["unlocks_not_known"]), ("work", state.get("app_work", ()))):
        for entry in entries:
            if only is None or entry["port"] in only:
                found[f"{kind}:{entry['port']}"] = (
                    entry["port"], entry["words"], kind == "work" or entry.get("can_dismiss", False))
    return found


def _gate(call, board: str):
    port, _ = _connected(call, board)
    manager = call.services.field.device_manager
    watch = manager.gate(port)
    if watch is None:
        raise Refused("conflict", f"{port} is not waiting for a password now. Nothing was sent.")
    shows, takes = _shows(port, watch)
    if not takes:
        raise Refused("conflict", f"{_said(port, watch)} The password was not sent.")
    if watch.unlocking:
        raise Refused("conflict", f"{port} is still answering an earlier password. This one was "
                      "not sent.")
    standing = manager.gate_standing(port)
    return port, watch, standing, Subject("board-gate", board, (
        ("gate", standing), ("shows", shows), ("tries", str(watch.attempts_left))))


def _unlock_subjects(call, request):
    return (_gate(call, request.board)[3],)


def _unlock_review(call, request):
    port, watch, _, _ = _gate(call, request.board)
    words = [f"Send this password once to {port}.", _tries(watch.attempts_left),
             "It says nothing when it starts to erase."]
    if not gate_is_sure(watch):
        words += [gate_why(watch), "If this is not the board's own prompt, whatever runs there "
                                   "gets the password."]
    return "\n".join(words)


def _ask(endpoint: str, path: str, **body) -> tuple[int, dict]:
    """The reply of one of the app's own routes. Its failure leaves open what it had done."""
    try:
        response = fixed_view(current_app, endpoint, path, body=json.dumps(body).encode())
        data = response.get_json(silent=True)
    except HTTPException:
        raise
    except Exception:
        raise Uncertain() from None
    if not isinstance(data, dict):
        raise Uncertain()
    return response.status_code, data


def _refused(status: int, data: dict) -> Refused:
    return Refused(REFUSALS.get(status, "unavailable"), data.get("error") or "Refused.")


def _stop_after(call, port: str) -> str:
    device = call.services.field.device_manager.get_device(port)
    name = _named(device.firmware) if device is not None else None
    plan = _stop_plan()
    if name is None or plan is None:
        return "STOP ALL skips it until it has a name. Press Identify in a few seconds."
    if owes := _owes(call, port):
        return f"{owes} Another press sends nothing more. Press Identify to check its name."
    whose = "the name you gave it" if device.firmware_forced else "the name the app remembers"
    for command in plan.concrete:
        if command.port == port:
            return (f"STOP ALL sends it {stop_of(name, command.lines)}, {whose}. Press Identify to "
                    "check it.")
    return f"STOP ALL sends it nothing as {name}, {whose}. Press Identify to check it."


def _unlock_words(call, port: str, status: int, data: dict) -> str:
    said = data.get("status")
    if status == 502 and said == "unknown":
        return data["error"]
    if status in (400, 401, 403, 404, 409, 429, 500):
        raise _refused(status, data)
    if status == 200 and said == "unlocked":
        return f"{port} took the password and starts its firmware. {_stop_after(call, port)}"
    if status == 200 and said == "refused":
        return f"{port} refused the password. {_tries((data.get('gate') or {}).get('attempts_left'))}"
    if status == 200 and said == "no-answer":
        return (f"{port} did not answer. It may have taken the password, counted it as wrong, or "
                "begun to erase itself: it says nothing then. Look at the board. Send no other "
                "password until its prompt shows again.")
    if status == 200 and said == "not-sure":
        return ("Something behind the node answered. The app cannot be sure it was the board. "
                "Check the board itself.")
    if status == 200 and said == "erase-asked":
        return (f"{port} took that line as a request to erase itself and asks for the password "
                f"to confirm. Nothing more is sent. {RESET_BOARD}")
    raise Uncertain()


@PANEL.action("boardGate.unlock", WRITES, ERASES, label="Unlock", menu=MENU, context=CONTEXT,
              fixed=True, subjects=_unlock_subjects, review=_unlock_review)
def unlock(call, request: Unlock) -> Said:
    port, _, standing, subject = _gate(call, request.board)
    if subject.encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    # The device manager compares the standing again as it writes: an older page can send a
    # password meanwhile, and the board can be plugged in again.
    status, data = _ask("api_gate_unlock", "/api/device/gate-unlock", port=port,
                        password=request.password, reviewed=standing)
    return Said(_unlock_words(call, port, status, data))


def _free(call, board: str) -> tuple[str, Device, Subject]:
    """A connected board that is not at a gate, for a command that is not a password."""
    port, bound = _connected(call, board)
    manager = call.services.field.device_manager
    device, state = manager.get_device(port), manager.port_state(port)
    if device is None or state is None:
        raise Refused("missing", GONE)
    if state is PortState.GATED:
        raise Refused("conflict", f"{port} waits for a password now. Nothing was sent.")
    return port, device, Subject("board-firmware", board, (
        ("connection", str(getattr(bound.wire, "number", None))), ("epoch", str(bound.epoch)),
        ("firmware", device.firmware), ("chosen", str(device.firmware_forced)),
        ("state", state.value)))


def _free_subjects(call, request):
    return (_free(call, request.board)[2],)


def _naming_subjects(call, request):
    """A name decides which stop line a waiting STOP ALL sends, so its review ends when one
    begins to wait or goes out."""
    port, _, subject = _free(call, request.board)
    return subject, Subject("board-stop", request.board, (("owes", _owes(call, port)),))


def _checked(call, request, subjects=_free_subjects) -> str:
    port = _free(call, request.board)[0]
    if any(subject.encode() not in call.subjects for subject in subjects(call, request)):
        raise Refused("stale", CHANGED)
    return port


def _identify_review(call, request):
    port, _, _ = _free(call, request.board)
    return (f"Sends the word help to {port}, and status once it answers. A Flipper gets one word.\n"
            "If the board waits at a password prompt the app has not seen, each counts as a wrong "
            "password, and the last one erases the board.\n"
            f"If you are not sure, first: {RESET_BOARD}")


@PANEL.action("boardGate.identify", WRITES, ERASES, label="Identify", menu=MENU, context=CONTEXT,
              subjects=_free_subjects, review=_identify_review)
def identify(call, request: OneBoard) -> Said:
    port = _checked(call, request)
    status, data = _ask("api_device_identify", "/api/device/identify", port=port)
    if status == 409 and ("gated" in data or "sent" in data):
        # A line may have gone, so this is not a refusal. The route's words say what did.
        return Said(data["error"])
    if status in REFUSALS:
        raise _refused(status, data)
    if status != 200:
        raise Uncertain()
    note = data["note"]
    if data["identified"]:
        words = f"{port} runs {_named(data['firmware']) or data['firmware']}."
    elif not data["alive"]:
        words = f"No answer from {port}."
    else:
        words = (f"{port} answered." if note else
                 f"{port} answered, but not with a name the app knows.")
    return Said(f"{words} {note}".strip())


def _set_firmware(port: str, firmware: str) -> Said:
    status, data = _ask("api_device_firmware", "/api/device/firmware", port=port, firmware=firmware)
    if status in REFUSALS:
        raise _refused(status, data)
    if status != 200:
        raise Uncertain()
    return Said(data["message"])


def _name_review(call, request):
    port, device, _ = _free(call, request.board)
    name = FIRMWARE_WORDS[request.firmware.value]
    manager = call.services.field.device_manager
    now = waiting_stop_sends(manager, port)
    then = waiting_stop_sends(manager, port, request.firmware.value)
    stop = f"STOP ALL sends it {stop_of(name, stop_lines(request.firmware.value))}."
    if now and then:
        named = _named(device.firmware)
        before, after = _only(now), _only(then)
        if before == after:
            present = "under the name it has now" if named else "with no name, as now,"
            stop = _waiting_words(port, f"{present} and under this name alike, {before}")
        else:
            present = "under the name it has now" if named else "with no name, as now"
            stop = _waiting_words(port, f"{present}, {before}; under this name, {after}")
    return (f"The app will speak to {port} as {name}. A command in the wrong dialect may do nothing "
            "or something else. A board at a password prompt can count a wrong line as a wrong "
            "password. The name is your word, not the board's.\n"
            f"{stop} The app cannot tell whether the board stopped.\n"
            "Routing rules and anything else the app sends by itself wait until the board is "
            "identified.\n"
            "It may restart the board.")


@PANEL.action("boardGate.name", WRITES, label="Name by hand", menu=MENU, context=CONTEXT,
              subjects=_naming_subjects, review=_name_review)
def name_by_hand(call, request: Name) -> Said:
    port = _checked(call, request, _naming_subjects)
    return _set_firmware(port, request.firmware.value)


def _take_back_review(call, request):
    port, _, _ = _free(call, request.board)
    manager = call.services.field.device_manager
    now, asked = waiting_stop_sends(manager, port), waiting_stop_sends(manager, port, "")
    waiting = ""
    if now and asked:
        waiting = _waiting_words(port, (
            f"under the name it has now, {_only(now)}; under lxvenode, a node's port, nothing; "
            "under another name with stop lines of its own, only those lines; under any other "
            f"name, or no name, {_only(asked)}, as when STOP ALL was pressed")) + "\n"
    return ("The name from before comes back if this is still the same connection. Otherwise the "
            "board has no name, and a new press of STOP ALL sends it nothing.\n"
            f"{waiting}It may restart the board.")


@PANEL.action("boardGate.takeBack", WRITES, label="Take back my choice", menu=MENU, context=CONTEXT,
              subjects=_naming_subjects, review=_take_back_review)
def take_back(call, request: OneBoard) -> Said:
    port = _checked(call, request, _naming_subjects)
    return _set_firmware(port, "")


def _note(call, request) -> tuple[str, str, Subject]:
    port, words, can = _notes(call).get(request.note, ("", "", False))
    if not can:
        raise Refused("missing", "This note is not here any more. Nothing was changed.")
    digest = hashlib.sha256(words.encode()).hexdigest()
    return port, words, Subject("board-note", request.note, (("words", digest),))


def _note_subjects(call, request):
    return (_note(call, request)[2],)


def _note_review(call, request):
    return "This only removes the note. It sends nothing to the board and stops nothing."


@PANEL.action("boardGate.putAside", WRITES, label="I checked it", menu=MENU, context=CONTEXT,
              subjects=_note_subjects, review=_note_review)
def put_aside(call, request: PutAside) -> Said:
    port, _, subject = _note(call, request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", "The note says something else now. Read it again. Nothing was "
                      "changed.")
    if request.note.startswith("unlock:"):
        status, data = _ask("api_gate_unlock_dismiss", "/api/device/gate-unlock/dismiss", port=port)
        gone = data.get("dismissed") is True
    else:
        status, data = _ask("api_remove_warning", "/api/arm/remove-warning", port=port)
        gone = data.get("status") in ("put_aside", "removed")
    if status >= 500:
        raise Uncertain()
    if status != 200 or not gone:
        raise _refused(status if status != 200 else 409,
                       {"error": "The note stays.", **data})
    return Said(f"The note on {port} is gone. Nothing was sent to the board.")


# Declared after the actions, so that their fields stand above the tables.
@PANEL.query("boardGate.read", label="Reload", menu=MENU, context=CONTEXT, load="open")
def read(call, request: Empty) -> Reply[Boards]:
    manager = call.services.field.device_manager
    acts = call.access.role == "operator"
    waiting, said, unproven, left_out = [], [], [], []
    plan = _stop_plan()
    for key, device in _boards(call):
        port = device.port
        watch = manager.gate(port)
        if watch is None:
            if found := _unproven(call, key, device, plan):
                unproven.append(found[0])
                left_out += filter(None, found[1:])
            continue
        shows, takes = _shows(port, watch)
        waiting.append(Waiting(key, port, shows, watch.attempts_left, unlock.offer(
            board=key, label=f"Unlock {port}") if acts and takes else None))
        said.append(_said(port, watch))
    notes, words = [], []
    for key, (port, told, can) in _notes(call).items():
        notes.append(Note(key, port, "An unlock" if key.startswith("unlock:") else "Work of this app",
                          put_aside.offer(note=key, label=f"I checked {port}")
                          if acts and can else None))
        words.append(told if port in told else f"{port}: {told}")
    return Reply(Boards(waiting, said, unproven, left_out, notes, words), again=2)
