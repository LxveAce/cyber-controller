"""List the logs of earlier surveys, read one from its newest entry back, and save a copy."""

import logging
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Literal

from src.core import install
from src.core.alerts.categories import load_categories
from src.core.alerts.classify import own_label
from src.core.alerts.evidence_log import CSV_HEAD, EvidenceLog, export_line, redacted
from src.core.alerts.recon import ENDINGS, LIVE
from src.core.field.alert import INPUT_KEYED

from ..kit.commands import (
    SHARES,
    Key,
    Need,
    Offer,
    Paged,
    Panel,
    Refused,
    Shown,
    Sift,
    Subject,
    Words,
)
from ..kit.listing import listed
from .survey_session import TRANSPORTS, LogState, log_state

history = Panel("evidence", "history", "Recon history", above="meter-tools")
CONTEXT = ("document",)
VIEW = ("View", "Analyze", "Evidence")
LOCAL = (Need("local", "Open Evidence locally to read Recon history."),)
LOG = re.compile(r"[A-Za-z0-9_-]{1,80}\.jsonl")
PAGE = re.compile(LOG.pattern + r"(?::[0-9]{1,15})?")
STAMP = re.compile(r"recon_([0-9]{8}-[0-9]{6})")
ROWS = 500
CEILING = 16 * 1024 * 1024
MOVED = "This log changed. Open it again."
GONE = "This log is no longer there. Refresh history."
UNREADABLE = "This log could not be read. The app's log has the cause."
HIDDEN = "Redacted"
CATEGORIES = {item["key"]: item["label"] for item in load_categories()}


@dataclass(frozen=True)
class Browse:
    sift: Sift | None


@dataclass(frozen=True)
class Pick:
    page: Annotated[Key, PAGE, Shown(hidden=True)]


@dataclass(frozen=True)
class Save:
    log: Annotated[Key, LOG, Shown(hidden=True)]
    addresses: Annotated[bool, Shown(label="Include addresses and private details")]
    csv: Annotated[bool, Shown(label="CSV instead of JSON lines")]


@dataclass(frozen=True)
class Saved:
    id: str
    started: Annotated[str, Shown(empty="Not recorded")]
    open: Annotated[Offer, Shown(label="Log")]
    ended: str
    size: Annotated[int, Shown(unit="KB")]
    kind: str
    written: Annotated[str, Shown(label="Last written")]
    file: Annotated[str, Shown(width=60)]


@dataclass(frozen=True)
class History:
    storage: LogState
    logs: Annotated[Paged[Saved], Shown(empty="No log yet. Start a survey under Recon.")]


@dataclass(frozen=True)
class Entry:
    id: str
    time: str
    grade: Annotated[Literal["none", "low", "medium", "high"],
                     Words({"none": "None", "low": "Low", "medium": "Medium", "high": "High"})]
    category: str
    label: Annotated[str, Shown(width=64)]
    transport: str
    address: Annotated[str | None, Shown(width=64)]
    name: Annotated[str, Shown(width=64)]
    maker: Annotated[str, Shown(width=64)]
    best: Annotated[float | None, Shown(unit="dBm")]
    count: int
    reasons: Annotated[str, Shown(width=200)]


@dataclass(frozen=True)
class Opened:
    says: Annotated[str, Shown(label="Status")]
    export: Annotated[Offer, Shown(label="")]
    newest: Annotated[Offer, Shown(label="")]
    entries: Annotated[Paged[Entry], Shown(empty="This log holds no entry.")]


@dataclass(frozen=True)
class SavedFile:
    name: str
    type: str
    text: str


@dataclass(frozen=True)
class Download:
    says: Annotated[str, Shown(label="Status")]
    file: Annotated[SavedFile, Shown(label="File", view="recon-file")]


def _utc(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _survey(call):
    survey = call.services.field.service("recon")
    if survey is None:
        raise Refused("unavailable", "Recon is unavailable. Reopen Evidence.")
    return survey.state()


def _folder():
    return install.alerts_dir() / "recon"


@contextmanager
def _readable():
    try:
        yield
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).exception("A Recon log could not be read")
        raise Refused("unavailable", UNREADABLE) from error


def _logs():
    """Each log of the folder with its file facts. A link could lead out of the folder."""
    try:
        for path in _folder().iterdir():
            if not LOG.fullmatch(path.name):
                continue
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                yield path, info
    except FileNotFoundError:
        return


def _find(name):
    """A log by a name that came back from the page. The name is never joined to a path."""
    with _readable():
        for path, _ in _logs():
            if path.name == name:
                return EvidenceLog(path)
    raise Refused("missing", GONE)


def _kind(path, begun):
    # An older log named like this one was written whole, and it has no mark of its start.
    whole = path.stem.endswith("_full") or path.stem.startswith("recon_") and not begun
    return "Full" if whole else "Redacted"


def _saved(path, info, running):
    begun = None
    on = path.stem == running
    started, end = "", "No end was recorded"
    if stamp := STAMP.match(path.name):
        day, clock = stamp[1].split("-")
        started = f"{day[:4]}-{day[4:6]}-{day[6:]} {clock[:2]}:{clock[2:4]}:{clock[4:]} UTC"
    try:
        begun, ended = EvidenceLog(path).marks()
        if begun:
            started = _utc(begun["time_utc"])
        if ended:
            end = f"{_utc(ended['time_utc'])[11:]}, {ENDINGS[ended['why']]}"
    except (KeyError, OSError, OverflowError, TypeError, ValueError):
        # One damaged log must not take the list of the others with it.
        logging.getLogger(__name__).exception("A Recon log could not be read")
    return Saved(path.name, started, open_log.select(page=path.name, label="Open"),
                 "Running" if on else end, -(-info.st_size // 1024),
                 _kind(path, begun or on), _utc(info.st_mtime), path.name)


@history.query("reconHistory.refresh", label="Refresh history", load="open", menu=VIEW,
               context=CONTEXT, needs=LOCAL)
def refresh(call, request: Browse) -> History:
    state = _survey(call)
    running = state["id"] if state["state"] in LIVE else ""
    with _readable():
        logs = sorted(_logs(), key=lambda log: (log[1].st_mtime, log[0].name), reverse=True)
    return History(log_state(call, state), listed([_saved(*log, running) for log in logs], request.sift))


def _entry(alert, number):
    hidden = alert.key == "redacted"

    def private(value):
        return HIDDEN if hidden else value

    # The key of a detector's report names a port and a category, no device.
    address = None if alert.transport in INPUT_KEYED else private(alert.key)
    return Entry(str(number), _utc(alert.time_utc), alert.confidence,
                 CATEGORIES.get(alert.category, alert.category), own_label(alert),
                 TRANSPORTS.get(alert.transport, alert.transport), address, private(alert.name),
                 private(alert.vendor), alert.rssi_peak, alert.count, private("; ".join(alert.evidence)))


@history.action("reconHistory.export", SHARES, label="Export log",
                menu=("File", "Analyze", "Evidence"), context=CONTEXT, needs=LOCAL,
                subjects=lambda call, request: [Subject("log", request.log)],
                review=lambda call, request: _review(request))
def export(call, request: Save) -> Download:
    log = _find(request.log)
    path = log.path
    lines = []
    size = len(CSV_HEAD) + 1 if request.csv else 0
    end, left = None, 0
    with _readable():
        while True:
            alerts, older = log.tail(end, ROWS)
            for at, alert in enumerate(alerts):
                line = export_line(alert, csv=request.csv, addresses=request.addresses) + "\n"
                size += len(line.encode("utf-8", "surrogatepass"))
                if size > CEILING:
                    left = len(alerts) - at + (log.count(older) if older else 0)
                    break
                lines.append(line)
            if left or older is None:
                break
            end = older
    says = f"{len(lines)} {'entry' if len(lines) == 1 else 'entries'} saved."
    if left:
        says += (f" {left} older {'one' if left == 1 else 'ones'} did not fit in 16 MiB. "
                 f"The whole log is in {path.parent}.")
    if request.csv:
        lines.append(CSV_HEAD + "\n")
    # A copy without addresses must not carry the name that says it has them.
    stem = path.stem if request.addresses else path.stem.removesuffix("_full")
    kind = ("csv", "text/csv") if request.csv else ("jsonl", "application/x-ndjson")
    return Download(says, SavedFile(f"{stem}.{kind[0]}", kind[1], "".join(reversed(lines))))


def _review(request):
    log = _find(request.log)
    with _readable():
        total = log.count()
        kind = _kind(log.path, log.marks()[0])
    says = [f"Saves a copy of {log.path.name} as {'CSV' if request.csv else 'JSON lines'}.",
            f"It holds {total} {'entry' if total == 1 else 'entries'}. The newest go in, up to 16 MiB."]
    if not request.addresses:
        says.append("Addresses, names, makers, places and evidence are left out.")
    elif kind == "Redacted":
        says.append("This log is redacted. Including addresses and private details adds nothing.")
    else:
        says.append("Addresses, names, makers, places and evidence go into the file.")
    return "\n".join(says)


@history.query("reconHistory.open", label="Open log", menu=VIEW, context=CONTEXT, needs=LOCAL)
def open_log(call, request: Pick) -> Opened:
    name, _, at = request.page.partition(":")
    log = _find(name)
    with _readable():
        end = int(at) if at else None
        if end is not None and not log.line_starts(end):
            raise Refused("missing", MOVED)
        alerts, older = log.tail(end, ROWS)
        total = log.count()
        last = log.count(end) if at else total
    if call.access.role != "operator":
        # A locked gate leaves a viewer, who may see what a redacted log would hold.
        alerts = [redacted(alert) for alert in alerts]
    says = f"{name}, "
    if alerts:
        says += f"entries {last} to {max(1, last - len(alerts) + 1)} of {total}, newest first."
    else:
        says += "no entries."
    rows = [_entry(alert, last - index) for index, alert in enumerate(alerts)]
    after = open_log.select(page=f"{name}:{older}", label="Older") if older else None
    return Opened(says, export.offer(log=name), open_log.select(page=name, label="Newest"),
                  Paged(rows, total, next=after))
