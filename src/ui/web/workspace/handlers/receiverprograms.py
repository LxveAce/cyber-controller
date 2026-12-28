"""Choose installed receiver programs without starting them on a page read."""

import re
import secrets
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from flask import current_app

from src.core.sdr import programs
from src.ui.web import gate_api, sdr_api

from ..kit.commands import WRITES, Key, Limit, Need, Offer, Panel, Refused, Secret, Shown, Subject

panel = Panel("receivers", "receiverprograms", "Receiver programs", note=(
    "Choose the program for the next start. Running receivers keep their current program. "
    "Only an operator on this computer with remote access off can change locations."))
MENU = ("Tools", "Devices", "Receivers")
LOCAL = (Need("local", "Use this computer with remote access off."),)
DOC = ("document",)
STALE = "Refresh receiver programs and choose again."


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Inspect:
    name: Annotated[Literal[*programs.PROGRAM_NAMES], Shown(label="Program")]
    path: Annotated[Secret, Limit(high=4096), Shown(label="Full local path")]


@dataclass(frozen=True)
class Selection:
    ref: Annotated[Key, re.compile("[0-9a-f]{32}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Row:
    id: str
    program: str
    next_start: str
    location: str
    clear: Offer | None


@dataclass(frozen=True)
class Listing:
    rows: list[Row]


@dataclass(frozen=True)
class Preview:
    program: str
    save: Offer


@dataclass(frozen=True)
class Choice:
    name: str
    old: str
    new: str
    expires: float


_lock = Lock()


def _local(call):
    field = call.services.field
    if call.access.role != "operator":
        raise Refused("denied", "Sign in as a local operator.")
    gate_api.asked_here(field.local_only, field.behind_proxy, "Receiver controls are available")
    return field


def _choices():
    return current_app.extensions.setdefault("cc_receiver_choices", {})


def _offer(call, name, old, new):
    key = secrets.token_hex(16)
    now = monotonic()
    with _lock:
        choices = _choices()
        while choices and (len(choices) >= 256 or next(iter(choices.values())).expires <= now):
            choices.pop(next(iter(choices)))
        choices[call.access.audience, key] = Choice(name, old, new, now + 300)
    action = "save" if new else "clear"
    return Offer("receivers." + action, {"ref": key}, action.capitalize())


def _selected(call, request):
    field = _local(call)
    with _lock:
        choice = _choices().get((call.access.audience, request.ref))
    if (not choice or choice.expires <= monotonic()
            or bool(choice.new) != (call.command["id"] == "receivers.save")
            or sdr_api.program_paths(field).get(choice.name, "") != choice.old):
        raise Refused("conflict", STALE)
    return choice


def _subjects(call, request):
    return (Subject("program", _selected(call, request).name, (("choice", request.ref),)),)


def _review(call, request):
    choice = _selected(call, request)
    old = choice.old or "Automatic"
    if choice.new:
        words = (f"New location: {choice.new}\nChecking runs this program now with "
                 f"{programs.probe_flag(choice.name)} and your account’s "
                 "permissions. Choose only a program you trust.")
    else:
        words = "Use automatic lookup on the next start. The file stays on disk."
    return f"{choice.name}\nCurrent location: {old}\n{words}\nRunning receivers stay as they are."


@panel.query("receivers.programs", label="Refresh programs", menu=MENU, context=DOC, load="open")
def listing(call, request: Empty) -> Listing:
    if call.access.role != "operator" or not call.access.capabilities.get("local"):
        return Listing([Row(name, name, "Local operator only", "", None) for name in programs.PROGRAM_NAMES])
    paths = sdr_api.program_paths(_local(call))
    rows = []
    for name, old, candidate, state in programs.locations(paths):
        if old:
            rows.append(Row(name, name, state, old, _offer(call, name, old, "")))
        else:
            rows.append(Row(name, name, "Automatic", candidate or state, None))
    return Listing(rows)


@panel.query("receivers.inspect", label="Inspect file", menu=MENU, context=DOC,
             needs=LOCAL, roles=("operator",))
def inspect_file(call, request: Inspect) -> Preview:
    field = _local(call)
    text = request.path.strip()
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    try:
        path = programs.inspect(text, request.name)
    except (ValueError, OSError):
        raise Refused("invalid", f"Choose the installed {request.name} executable on a local disk.",
                      field="path") from None
    old = sdr_api.program_paths(field).get(request.name, "")
    return Preview(request.name, _offer(call, request.name, old, str(path)))


def _change(call, request):
    choice = _selected(call, request)
    if call.stopped():
        raise Refused("conflict", "STOP ALL cancelled the change.")
    try:
        answer = sdr_api.change_program(call.services.field, choice.name, choice.new, expected=choice.old)
    except (OSError, ValueError):
        raise Refused("conflict", "Could not verify the program or save the choice. " + STALE) from None
    with _lock:
        _choices().pop((call.access.audience, request.ref), None)
    words = "Program path saved." if choice.new else "Automatic lookup restored."
    return choice.name + " · " + words + (" For this session only." if answer["run_only"] else "")


@panel.action("receivers.save", WRITES, label="Save", menu=MENU, context=DOC,
              needs=LOCAL, subjects=_subjects, review=_review)
def save(call, request: Selection) -> str:
    return _change(call, request)


@panel.action("receivers.clear", WRITES, label="Clear", menu=MENU, context=DOC,
              needs=LOCAL, subjects=_subjects, review=_review)
def clear(call, request: Selection) -> str:
    return _change(call, request)
