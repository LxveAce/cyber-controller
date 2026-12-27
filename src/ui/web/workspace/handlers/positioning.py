"""Shared positioning in the Inventory dock."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from src.core.geo.position import Availability, Kind

from ..kit.commands import Paged, Panel, Refused, Reply, Shown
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
BLOCKED = {
    "Reserved": "Port reserved. GPS left it alone.",
    "Reservation unknown": "Cannot verify the reservation.",
    "Ambiguous": "Cannot distinguish this receiver.",
}


@dataclass(frozen=True)
class Empty:
    pass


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


@dataclass(frozen=True)
class Position:
    as_of: Annotated[str, Shown(view="evidence-age")]
    choice: str
    in_use: Annotated[str, Shown(label="In use")]
    why: str
    last_change: Annotated[str | None, Shown(label="Last change", empty="No change recorded")]
    sources: Paged[Candidate]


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
    return {"idle": "Not started", "auto": "Automatic", "gpsd": "Pinned GPS service",
            "off": "Off", "pin": "Saved port " + _label(state, state.pin)}[state.mode]


def _candidate(source):
    fix = BLOCKED.get(source.availability, FIX[source.reason])
    return Candidate(source.key, source.label, fix, source.availability, source.kind,
                     int(source.age) if source.age is not None else None,
                     _utc(source.received), _utc(source.fix_time))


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
                        last, listed([_candidate(s) for s in rows], None))
    return Reply(position, again=2, expires=state.expires)
