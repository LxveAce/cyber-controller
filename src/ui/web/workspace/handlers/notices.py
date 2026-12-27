"""Shared detection quiet time and a read-only view of workspace notices."""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from ..kit.commands import READ, WRITES, Key, Need, Offer, Panel, Refused, Reply, Shown, Subject
from ..kit.status import read_notices
from ..kit.web_context import Service

panel = Panel("notifications", "notices", "Notices", above="alert-switch")
STATUS = Service("cc_workspace_status", "notice feed")
MENU = ("Tools", "Settings", "Notifications")
LOCAL = (Need("local", "Open on this computer."),)
MISSING = "Not reported"
UNAVAILABLE = "Quiet time unavailable."
Id = Annotated[Key, re.compile("[0-9a-f]{32}"), Shown(hidden=True)]
Deadline = Annotated[Key, re.compile("[0-9]{1,16}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Ask:
    selected: Id | None


@dataclass(frozen=True)
class Change:
    deadline: Deadline


@dataclass(frozen=True)
class Changed:
    message: str


@dataclass(frozen=True)
class Row:
    id: str
    message: str
    severity: str
    state: str
    grade: str
    last: str
    count: int
    details: Offer


@dataclass(frozen=True)
class Detail:
    message: str
    severity: str
    state: str
    category: str
    grade: str
    sources: str
    first: str
    last: str
    made: str
    span: Annotated[float, Shown(unit="s")]
    count: int
    peak: Annotated[float | None, Shown(unit="dBm", empty=MISSING)]
    next_step: str


@dataclass(frozen=True)
class Counted:
    id: str
    drive: str
    category: str
    notices: int
    held: int
    reports: int


@dataclass(frozen=True)
class Desk:
    status: str
    quiet: str
    change: Offer | None
    audio: Annotated[bool, Shown(view="fault-sounds", label="")]
    selected: Annotated[Detail | None, Shown(empty="")]
    history: Annotated[list[Row], Shown(empty="No notices yet.")]
    totals: Annotated[list[Counted], Shown(empty="")]
    losses: str


def _utc(stamp):
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _grade(row):
    return (row.confidence or MISSING) if row.category else "Not graded"


def _detail(row):
    next_step = {"stop_all": "Check Stop results.", "stop": "Check the command's result.",
                 "board_lost": "Check Devices.", "detection": "Check Drive alert policy.",
                 "flood": "Check Drive alert policy."}
    made = "Held, not announced" if row.state == "silenced" else _utc(row.at)
    return Detail(row.message, row.severity, row.state, row.category or MISSING, _grade(row),
                  ", ".join(row.sources) or MISSING, _utc(row.first), _utc(row.last), made,
                  max(0, row.last - row.first), row.count, row.peak,
                  next_step.get(row.kind, "Check Drive warnings."))


def _summary(feed):
    status, totals, losses = [], [], []
    if not feed.complete:
        status.append("Some notices are unavailable.")
    if not feed.current and feed.temporary is not None:
        status.append("No recording.")
    for prefix, name, tally in (("now:", "This drive", feed.current), ("last:", "Last drive", feed.previous)):
        if not tally:
            continue
        status.append(f"{name} · {tally.phase} · started {_utc(tally.started)}.")
        if tally.phase == "discarded":
            continue
        if not tally.rows:
            status.append(f"{name} has no detections yet.")
        for row in tally.rows:
            totals.append(Counted(prefix + row.category, name, row.category, row.notices, row.held, row.reports))
        for number, what in ((tally.evicted, "older notices removed"), (tally.dropped, "inputs dropped"),
                             (tally.delayed, "inputs delayed"), (tally.missed, "evidence missed"),
                             (tally.errors, "errors")):
            if number:
                losses.append(f"{name} · {number} {what}")
    if feed.lost:
        losses.append(f"{feed.lost} older faults and stops removed")
    return status, totals, " · ".join(losses) or ("None." if feed.complete else "Unknown.")


def _state(field, watch):
    return watch.quiet_state(field.load_settings().get("alerts", {}))


def _quiet(field):
    try:
        watch = field.service("alert_watch")
        if watch is None:
            return UNAVAILABLE, None
        state = _state(field, watch)
    except Exception:
        logging.getLogger(__name__).exception("Could not read the detection quiet time")
        return UNAVAILABLE, None
    lines = []
    if state.seconds:
        minutes, seconds = divmod(state.seconds, 60)
        lines.append(f"Quiet for {minutes} min {seconds} s more")
    if state.scheduled_until:
        lines.append(f"Quiet hours until {state.scheduled_until}")
    if not lines:
        lines.append("No quiet time")
    if state.unreadable:
        lines.append("Check the saved quiet hours.")
    action = resume if state.seconds else quiet
    return " · ".join(lines), action.offer(deadline=str(state.deadline))


@panel.query("notices.read", label="Refresh notices", menu=MENU, context=("document",), load="open",
             roles=("operator",), needs=LOCAL, classify=lambda call, request: ({READ}, set()))
def read(call, request: Ask) -> Reply[Desk]:
    line, change = _quiet(call.services.field)
    feed = read_notices(call.services.get(STATUS))
    if feed.temporary is None:
        line, change = UNAVAILABLE, None
    status, totals, losses = _summary(feed)
    history = []
    selected = None
    for row in sorted(feed.value or (), key=lambda item: item.at, reverse=True):
        current = row.id == request.selected
        if current:
            selected = _detail(row)
        history.append(Row(row.id, row.message, row.severity, row.state, _grade(row), _utc(row.last),
                           row.count, read.select(label="Details", selected=row.id, current=current)))
    if request.selected is None:
        status.append("Choose a notice for details.")
    elif selected is None:
        status.append("This notice is no longer in the list." if feed.complete else "This notice is unavailable.")
    return Reply(Desk(" ".join(status), line, change, True, selected, history, totals, losses), again=2, expires=6)


def _watch(call):
    watch = call.services.field.service("alert_watch")
    if watch is None:
        raise Refused("unavailable", UNAVAILABLE)
    return watch


def _subjects(call, request):
    state = _state(call.services.field, _watch(call))
    return (Subject("notice-quiet", str(state.deadline),
                    (("running", "yes" if state.seconds else "no"), ("hours", state.scheduled_until or ""))),)


def _review(call, resume):
    until = _state(call.services.field, _watch(call)).scheduled_until
    if resume:
        return ("End the ten minutes for everybody who uses the app on this computer."
                + (f" Quiet hours continue until {until}." if until else ""))
    return ("Hold back detection banners and their sounds for ten minutes, for everybody who uses the app "
            "on this computer. The history goes on. Recording faults, lost boards, STOP ALL and the line for "
            "a radio that may still be sending stay visible. Fault sounds follow each tab's own choice."
            + (" The quiet hours go on after that." if until else ""))


def _change(call, request, running):
    watch = _watch(call)
    with watch.edit_preferences():
        state = _state(call.services.field, watch)
        if str(state.deadline) != request.deadline or bool(state.seconds) != running:
            raise Refused("conflict", "The quiet time changed. Look again.")
        watch.quiet(0 if running else 10)
    return Changed("The ten minutes are over." if running else "Quiet for ten minutes.")


@panel.action("notices.quiet", WRITES, label="Quiet detections for 10 minutes", menu=MENU,
              context=("document",), needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
              subjects=_subjects, review=lambda call, request: _review(call, False))
def quiet(call, request: Change) -> Changed:
    return _change(call, request, False)


@panel.action("notices.resume", WRITES, label="Resume detections", menu=MENU,
              context=("document",), needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
              subjects=_subjects, review=lambda call, request: _review(call, True))
def resume(call, request: Change) -> Changed:
    return _change(call, request, True)
