"""Shared positioning in the Inventory dock."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from src.core.geo.position import (
    BLOCKED,
    Availability,
    ChoiceError,
    Kind,
    evidence,
    refusal,
    target,
    vouches,
)

from ..kit.commands import WRITES, Key, Need, Offer, Paged, Panel, Refused, Reply, Shown, Subject
from ..kit.listing import listed
from .wire_ports import _scope

PANEL = Panel("inventory", "positioning", "Positioning", dock="side",
              note="Connect a receiver’s port under Serial ports first. A USB hint alone cannot confirm a fix.")
CONTEXT = ("grid", "document")
FIX = {
    "ready": "Usable fix", "idle": "Not started", "missing": "No data yet",
    "finding_satellites": "Finding satellites", "silent": "No data for over 15 s",
    "stale": "Old fix", "untrusted": "Not trusted", "invalid_time": "Invalid time",
    "invalid_location": "Invalid location", "hdop": "Dilution above the limit",
}


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Change:
    op: Annotated[Key, re.compile("auto|gpsd|off|pin|handheld|clear"), Shown(hidden=True)]
    key: Annotated[Key | None, re.compile("[0-9a-f]{64}"), Shown(hidden=True)]
    version: Annotated[Key, re.compile("[0-9]{1,20}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Candidate:
    id: str
    receiver: str
    fix: str
    availability: Availability
    kind: Kind
    age: Annotated[int | None, Shown(label="Age at report", unit="s", empty="No timed fix")]
    received: Annotated[str | None, Shown(label="Received UTC", empty="No timed fix")]
    fix_time: Annotated[str | None, Shown(label="Receiver UTC", empty="Time not reported")]
    pin: Offer | None
    name: Offer | None


@dataclass(frozen=True)
class Position:
    as_of: Annotated[str, Shown(view="evidence-age")]
    choice: str
    in_use: Annotated[str, Shown(label="In use")]
    why: str
    last_change: Annotated[str | None, Shown(label="Last change", empty="No change recorded")]
    automatic: Offer | None
    gpsd: Offer | None
    off: Offer | None
    sources: Paged[Candidate]
    release: str


@dataclass(frozen=True)
class Receipt:
    choice: str
    in_use: Annotated[str, Shown(label="In use")]
    outcome: str
    at: str
    release: str


def _service(call):
    if _scope(call):
        raise Refused("denied", "Positioning affects all boards. Open Inventory without a device selection.")
    try:
        service = call.services.field.loaded_service("position")
    except RuntimeError:
        service = None
    if service is None:
        raise Refused("unavailable", "Positioning unavailable. Read GPS sources again.")
    return service


def _utc(stamp):
    if stamp is not None:
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return None


def _label(state, key):
    if not key:
        return "None"
    return next((s.label for s in state.sources if s.key == key and s.availability != "Gone"),
                "Previous receiver unavailable")


def _choice(state):
    if state.mode == "pin":
        return ("Saved port " if state.saved else "Pinned ") + _receiver(state, state.pin)
    return {"idle": "Not started", "auto": "Automatic", "gpsd": "Pinned GPS service",
            "off": "Off"}[state.mode]


def _receiver(state, key):
    return next((s.label for s in state.sources if s.key == key), "None")


def _release(state):
    release = state.release
    if not release:
        return "No release recorded this run."
    reader = release.reader + "."
    if release.reader == "Unconfirmed":
        if state.mode == "off":
            reader += " GPS stopped. Its reader may still be ending."
        else:
            reader += " The previous reader may still be ending."
    return (f"{_utc(release.at)} · {_label(state, release.source)} · {reader} "
            "Receiver power not controlled here.")


def _offer(access, state, op, label, source=None):
    if access.role != "operator":
        return None
    blocked = refusal(source, op) if source and op != "clear" else ""
    if not access.capabilities.get("local"):
        blocked = "Local access required."
    return change.offer(label=label, op=op, key=source.key if source else None,
                        version=str(state.version), blocked=blocked)


def _candidate(access, state, source):
    fix = BLOCKED.get(source.availability, FIX[source.reason])
    pin = name = None
    if source.port:
        if source.reason == "untrusted" and not source.port.blocked:
            fix = ("Not trusted until you choose it" if source.trust == "Choose"
                   else "Not trusted. This board can print what it hears")
        if state.pin != source.key or state.saved or source.trust in (None, "Choose"):
            pin = _offer(access, state, "pin", "Pin", source)
        if source.port.bridge and (state.handheld != source.key or (
                source.trust == "Choose" and not source.port.blocked)):
            name = _offer(access, state, "handheld", "Use as handheld fallback", source)
    elif source.key == state.pin:
        fix = "Saved port unavailable." if state.saved else "Board or firmware changed. Choose again."
    if source.key == state.handheld and not name:
        name = _offer(access, state, "clear", "Forget fallback", source)
    return Candidate(source.key, source.label, fix, source.availability, source.kind,
                     int(source.age) if source.age is not None else None,
                     _utc(source.received), _utc(source.fix_time),
                     pin, name)


@PANEL.query("inventory.position", label="Read GPS sources", load="press", context=CONTEXT,
             menu=("View", "Devices", "Inventory", "Positioning"))
def read(call, request: Empty) -> Reply[Position]:
    state = _service(call).inspect()
    why = state.reason
    if not any(s.port and s.received is not None for s in state.sources):
        why += " No registered GPS stream. Connect a receiver's port under Serial ports first."
    why += f" Other ports without GPS evidence: {state.others}."
    last = None
    if state.changed is not None:
        last = f"{_utc(state.changed)} · From {_label(state, state.previous)}"
    first = (state.pin, state.active, state.handheld)
    rows = sorted(state.sources, key=lambda s: first.index(s.key) if s.key in first else 3)
    position = Position(_utc(state.at), _choice(state), _label(state, state.active), why,
                        last, _offer(call.access, state, "auto", "Automatic"),
                        _offer(call.access, state, "gpsd", "Pin GPS service"),
                        _offer(call.access, state, "off", "Off and release"),
                        listed([_candidate(call.access, state, s) for s in rows], None), _release(state))
    return Reply(position, again=2, expires=state.expires)


def _resolve(call, request):
    service = _service(call)
    state = service.inspect()
    try:
        source = target(state, request.op, request.key, int(request.version))
        facts = evidence(state, source, request.op)
        config = service.config_id(request.op)
    except ChoiceError as error:
        raise Refused(error.code, str(error), field=error.field) from error
    subject = Subject("position", request.op, facts + (("config", config),))
    return subject, state, source


def subjects(call, request):
    return (_resolve(call, request)[0],)


def _checked(call, request):
    subject, state, source = _resolve(call, request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", "GPS choice changed. Review again.")
    return subject, state, source


def review(call, request):
    _, state, source = _checked(call, request)
    op = request.op
    old = _choice(state)
    new = {"off": "Off", "auto": "Automatic", "gpsd": "Pinned GPS service"}.get(op)
    if op in ("handheld", "clear"):
        old = "Handheld " + _receiver(state, state.handheld)
        new = "Handheld " + source.label if op == "handheld" else "No handheld"
    if op == "pin":
        new = "Pinned " + source.label
    words = [f"Changes GPS for this run for all users, including an active drive. {old} to {new}."]
    if op in ("pin", "handheld"):
        if vouches(source):
            words.append("Uses every position this port prints. Choose it again after a replug.")
        elif source.trust != "Proved":
            words.append("Positions from this port are not trusted and will not be used.")
    if op in ("pin", "gpsd"):
        words.append("Pinned GPS does not switch receivers.")
    if op in ("auto", "gpsd"):
        words.append("May connect to the configured GPS service.")
    if op == "off":
        words.append("Stops shared positioning. Other board connections stay open. "
                     "Receiver power is not controlled here.")
    if op in ("handheld", "clear"):
        words.append("Affects Automatic only.")
    return " ".join(words)


@PANEL.action("inventory.choosePosition", WRITES, label="Change GPS source",
              menu=("Tools", "Devices", "Inventory", "Positioning"), context=CONTEXT,
              needs=(Need("local", "Local access required."),), subjects=subjects, review=review)
def change(call, request: Change) -> Receipt:
    with call.services.field.starting() as admitted:
        if not admitted:
            raise Refused("conflict", "The application is closing.")
        subject, _, _ = _checked(call, request)
        try:
            state = _service(call).choose(request.op, request.key, int(request.version),
                                          dict(subject.facts)["config"], reviewed=subject.facts[:-1])
        except ChoiceError as error:
            raise Refused(error.code, str(error), field=error.field) from error
    outcome = state.reason
    if request.op == "off":
        outcome = "Shared positioning off. Other apps and board streams may still receive GPS."
    elif request.op == "handheld":
        outcome = f"Handheld fallback: {_receiver(state, state.handheld)}. Affects Automatic only."
    elif request.op == "clear":
        outcome = "Forgot handheld fallback. Affects Automatic only."
    return Receipt(_choice(state), _label(state, state.active), outcome, _utc(state.at), _release(state))
