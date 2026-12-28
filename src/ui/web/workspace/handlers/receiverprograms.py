"""Choose a local program for future receiver starts."""

from dataclasses import dataclass
from typing import Annotated, Literal

from src.core.sdr import programs
from src.ui.web import gate_api, sdr_api

from ..kit.commands import WRITES, Limit, Need, Offer, Panel, Refused, Secret, Shown, Subject, Words
from ..kit.providers import _digest

panel = Panel("receivers", "receiverprograms", "Receiver programs", note=(
    "Choose a file for the next start. Running receivers keep their current program. "
    "Check aircraft readiness to see which programs answer and their versions."))
MENU = ("Tools", "Devices", "Receivers")
LOCAL = (Need("local", "Use this computer with remote access off."),)
DOC = ("document",)


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Program:
    name: Annotated[Literal[*programs.PROGRAM_NAMES], Shown(label="Program"),
                    Words({name: name for name in programs.PROGRAM_NAMES})]


@dataclass(frozen=True)
class Save(Program):
    path: Annotated[Secret, Limit(high=4096), Shown(label="Full local path")]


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


def _paths(call):
    field = call.services.field
    gate_api.asked_here(field.local_only, field.behind_proxy, "Receiver controls are available")
    return sdr_api.program_paths(field)


@panel.query("receivers.programs", label="Refresh programs", menu=MENU, context=DOC, load="open")
def listing(call, request: Empty) -> Listing:
    if call.access.role != "operator" or not call.access.capabilities.get("local"):
        return Listing([Row(name, name, "Local operator only", "", None) for name in programs.PROGRAM_NAMES])
    rows = [Row(name, name, state if old else "Automatic", old or candidate or "Not found",
                Offer("receivers.clear", {"name": name}, "Clear") if old else None)
            for name, old, candidate, state in programs.locations(_paths(call))]
    return Listing(rows)


def _target(call, request):
    old = _paths(call).get(request.name, "")
    new = ""
    if isinstance(request, Save):
        new = request.path.strip()
        if new.startswith('"') and new.endswith('"'):
            new = new[1:-1]
        if not new:
            raise Refused("invalid", "Enter a full local path.", field="path")
    elif not old:
        raise Refused("conflict", "Already using automatic lookup.")
    subject = Subject("program", _digest([request.name, old, new]))
    if call.subjects and subject.encode() not in call.subjects:
        raise Refused("conflict", "The saved location changed. Refresh programs.")
    return subject, old, new


def _subjects(call, request):
    return (_target(call, request)[0],)


def _review(call, request):
    _, old, new = _target(call, request)
    words = "Use automatic lookup next time. The file stays on disk."
    if new:
        try:
            programs.inspect(new, request.name)
        except (ValueError, OSError):
            raise Refused("invalid", f"Choose the installed {request.name} program on a local disk.",
                          field="path") from None
        words = (f"Checking runs this program now with your account’s permissions "
                 f"({programs.probe_flag(request.name)}). Choose only a program you trust.")
    current = "Same as new location" if new and new == old else old or "Automatic"
    return (f"{request.name}\nCurrent location: {current}\n{words}\nRunning receivers stay as they are."
            + ("\nNew location" if new else ""))


@panel.action("receivers.save", WRITES, label="Save", menu=MENU, context=DOC,
              needs=LOCAL, subjects=_subjects, review=_review)
def save(call, request: Save) -> str:
    return _change(call, request)


@panel.action("receivers.clear", WRITES, label="Clear", menu=MENU, context=DOC,
              needs=LOCAL, subjects=_subjects, review=_review)
def clear(call, request: Program) -> str:
    return _change(call, request)


def _change(call, request):
    _, old, new = _target(call, request)
    if call.stopped():
        raise Refused("conflict", "STOP ALL cancelled the change.")
    try:
        answer = sdr_api.change_program(call.services.field, request.name, new, expected=old)
    except (OSError, ValueError):
        raise Refused("conflict", "Could not verify or save the choice. Refresh programs.") from None
    words = "Program path saved." if new else "Automatic lookup restored."
    return request.name + " · " + words + (" For this session only." if answer["run_only"] else "")
