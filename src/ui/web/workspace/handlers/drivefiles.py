"""Inspect and manage saved recordings in the current Library grid."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import Annotated
from urllib.parse import quote, urlencode

from src.core import wardrive_import
from src.core.drive.board_feed import session_ports
from src.core.drive.recorder import DriveRecorder
from src.core.drive.service import StartKept
from src.core.drive.store import ManifestNotSaved
from src.core.redaction import Known, redact
from src.core.uploads.ledger import UNCONFIRMED
from src.core.uploads.queue import automatic
from src.ui.web.drive_api import _details

from .. import maplogs, trails
from ..kit.commands import (
    ERASES,
    READ,
    TX,
    WRITES,
    FileRef,
    Key,
    Limit,
    Need,
    Offer,
    Paged,
    Panel,
    Refused,
    Shown,
    Sift,
    Subject,
    Uncertain,
)
from ..kit.listing import listed

panel = Panel("library", "drivefiles", "Saved recordings", above="archive")
MENU = ("File", "Capture", "Library")
HERE = "Open this workspace on the local computer."
LOCAL = (Need("madeHere", HERE),
         Need("localOnly", "Requires local-only access."))
CLOSED = ("stopped", "incomplete")
STOP = "Stop the recording first."
CHANGED = "Recording changed. Refresh and review again."
BUSY = "It could not be opened just now. Close programs that use it and refresh."
FORMATS = {"wigle": "WiGLE", "summary": "Summary", "csv": "CSV", "geojson": "GeoJSON",
           "kml": "KML", "gpx": "GPX", "json": "JSON", "aircraft": "Aircraft ZIP", "mesh": "Mesh ZIP"}
RECORDING = "[0-9]{8}-[0-9]{6}(?:-[0-9]+)?"
RecordingId = Annotated[Key, re.compile(RECORDING), Shown(hidden=True)]


@dataclass(frozen=True)
class Browse:
    sift: Sift | None


@dataclass(frozen=True)
class Selection:
    session: RecordingId


@dataclass(frozen=True)
class Inspect(Selection):
    sift: Sift | None


@dataclass(frozen=True)
class File(Selection):
    ref: Annotated[Key, re.compile("[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Export(Selection):
    format: Annotated[Key, re.compile("[a-z]+(?::[0-9]+)?"), Shown(hidden=True)]


@dataclass(frozen=True)
class Recording:
    id: str
    name: Annotated[str, Shown(width=17)]
    state: str
    warnings: Annotated[str, Shown(label="Note")]
    rows: int | None
    started: str
    origin: str
    recording: Annotated[str, Shown(label="ID")]
    inspect: Offer | None
    snapshot: Annotated[Offer | None, Shown(label="Trail")]
    resume: Offer | None
    erase: Annotated[Offer | None, Shown(label="Delete")]


@dataclass(frozen=True)
class SavedFile:
    id: str
    name: str
    state: str
    rows: int
    bytes: Annotated[int, Shown(unit="B")]
    sent: str
    privacy: str
    group: str
    kind: str
    open: Offer | None
    save: Annotated[Offer | None, Shown(label="Download")]
    erase: Annotated[Offer | None, Shown(label="Delete")]


@dataclass(frozen=True)
class Format:
    id: str
    format: str
    download: Offer


@dataclass(frozen=True)
class Contents:
    recording: str
    files: Annotated[Paged[SavedFile], Shown(empty="No saved files.")]
    exports: Annotated[list[Format], Shown(empty="")]


@dataclass(frozen=True)
class Library:
    recordings: Annotated[Paged[Recording], Shown(empty="No saved recordings.", label="")]


@dataclass(frozen=True)
class Download:
    selection: str
    address: Annotated[str, Shown(view="drive-download", label="")]


def _clean(text):
    return redact(text, Known()).text


def _service(call, name):
    service = call.services.field.service(name)
    if service is None:
        raise Refused("unavailable", "The selected service is unavailable.")
    return service


def _store(call):
    return _service(call, "drive_store")


def _name(session):
    return f"{_clean(session.name)} ({session.id})" if session.name else session.id


def _read(store, key):
    try:
        return store.load(key), ""
    except FileNotFoundError as error:
        raise Refused("stale", CHANGED) from error
    except (ValueError, RecursionError):
        return None, f"{key} cannot be read, so its name, state and what was sent are not known."
    except OSError:
        return None, BUSY


def _selected(call, request):
    if request.session not in call.document.objects:
        raise Refused("stale", CHANGED)
    return _read(_store(call), request.session)


def _session(call, request, *, closed=True):
    session, problem = _selected(call, request)
    if problem:
        raise Refused("conflict", problem)
    if closed and session.state not in CLOSED:
        raise Refused("conflict", STOP)
    return session


def _record(call, key):
    store = _store(call)
    session, problem = _read(store, key)
    remove = None
    if call.access.role == "operator" and problem != BUSY:
        recording = DriveRecorder.active(store, key) is not None or session and session.state not in CLOSED
        blocked = STOP if recording else ""
        remove = erase.offer(session=key, blocked=blocked, label="Delete")
    if problem:
        note = "Busy. Close programs and refresh." if problem == BUSY else "Damaged file cannot be read."
        return Recording(id=key, name=key, state="unreadable", warnings=note, rows=None, started="",
                         origin="unknown", recording=key, inspect=None, snapshot=None,
                         resume=None, erase=remove)
    start = None
    if call.access.role == "operator" and session.state in CLOSED and session.origin != "import":
        start = resume.offer(session=key)
    warnings = [_clean(w.text) for w in session.warnings]
    if session.counts.get("dropped"):
        warnings.append(f"{session.counts['dropped']} dropped")
    if session.state not in CLOSED and call.access.role == "operator":
        warnings.append("Stop before downloading or deleting.")
    # Keep room for the recording's status and any read error beside the row buttons.
    trail = snapshot.select(session=key, label="Map") if call.access.capabilities.get("madeHere") else None
    started = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=session.started_at)
    return Recording(id=key, name=_clean(session.name) or key, state=session.state,
                     warnings=" · ".join(warnings), rows=session.counts.get("rows"),
                     started=started.isoformat(timespec="seconds"), origin=session.origin,
                     recording=key, inspect=inspect.offer(session=key), resume=start, erase=remove,
                     snapshot=trail)


@panel.query("library.recordings", label="Refresh", menu=MENU, context=("grid",), load="open")
def recordings(call, request: Browse) -> Library:
    rows = [_record(call, key) for key in call.document.objects]
    return Library(listed(rows, request.sift))


def _files(session):
    for group, items in (("originals", session.files), ("parts", session.parts)):
        for item in items:
            name = item.name if group == "originals" else item.filename
            ref = sha256(f"{session.id}/{group}/{name}/{item.sha256}".encode()).hexdigest()
            yield ref, group, name, item


def _formats(session):
    yield from FORMATS.items()
    for part in session.parts:
        if part.kind == "wigle" and part.state != "active":
            yield f"wigle:{part.index}", f"WiGLE part {part.index}"


def _sent(outcomes, name):
    if not isinstance(outcomes, dict) or name not in outcomes:
        return "Upload history unknown."
    labels = []
    for service, receipt in outcomes[name].items():
        state = receipt["state"]
        if state == UNCONFIRMED:
            state = "answered without confirming"
        labels.append(_clean(f"{service} · {state}"))
    return ", ".join(labels) or "No upload recorded."


@panel.query("library.recording", label="Inspect", menu=MENU, context=("grid",), load="open",
             classify=lambda call, request: ({READ}, set()))
def inspect(call, request: Inspect) -> Contents:
    session = _session(call, request, closed=False)
    details = _details(session, call.services.field.service("uploads"))
    metadata = iter(details["files"] + details["parts"])
    operator = call.access.role == "operator"
    blocked = "" if session.state in CLOSED else STOP
    rows = []
    for ref, group, name, item in _files(session):
        data = next(metadata)
        state = data.get("state", "imported")
        preview = save = remove = None
        if operator and state != "active":
            if maplogs.eligible(item, name):
                if blocked:
                    preview = open_log.offer(session=session.id, ref=ref, blocked=blocked)
                else:
                    preview = open_log.select(session=session.id, ref=ref)
            save = file.offer(session=session.id, ref=ref, blocked=blocked, label="Download")
            remove = erase_file.offer(session=session.id, ref=ref, blocked=blocked, label="Delete")
        rows.append(SavedFile(id=ref, name=_clean(name), state=state, rows=data.get("rows", data.get("rows_ok")),
                              bytes=item.bytes, sent=_sent(details["outcomes"], name),
                              privacy=data["privacy"].replace("_", " "), group=group, kind=item.kind,
                              open=preview, save=save, erase=remove))
    formats = [Format(key, label, download.offer(session=session.id, format=key, blocked=blocked))
               for key, label in _formats(session)] if operator else []
    return Contents(_name(session), listed(rows, request.sift), formats)


def _file(session, request):
    for ref, group, name, item in _files(session):
        if ref == request.ref and getattr(item, "state", None) != "active":
            return group, name, item
    raise Refused("stale", CHANGED)


def _download(call, request):
    session = _session(call, request)
    base = f"/api/drive/sessions/{quote(session.id, safe='')}"
    if isinstance(request, File):
        group, name, item = _file(session, request)
        target = request.ref
        label = f"{name} ({item.bytes} bytes)"
        address = f"{base}/files/{group}/{quote(name, safe='')}"
    else:
        target = request.format
        label = dict(_formats(session)).get(target)
        if label is None:
            raise Refused("stale", CHANGED)
        kind, _, part = target.partition(":")
        query = {"format": kind}
        if part:
            query["part"] = part
        address = base + "/export?" + urlencode(query)
    selection = f"{_name(session)} · {label}"
    subject = Subject("recording", session.id, (("target", target),
                                               ("selection", sha256(selection.encode()).hexdigest())))
    return subject, Download(selection, address)


def _targets(call, request):
    return (_download(call, request)[0],)


def _checked(call, request):
    subject, result = _download(call, request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    return result


def _review(call, request):
    return f"Download {_checked(call, request).selection}? This file can hold places and network names."


@panel.action("library.download", WRITES, label="Download", menu=MENU, context=("grid",),
              classify=lambda call, request: ({WRITES}, set()), subjects=_targets, review=_review)
def download(call, request: Export) -> Download:
    return _checked(call, request)


@panel.action("library.file", WRITES, label="Download file", menu=MENU, context=("grid",), needs=LOCAL,
              classify=lambda call, request: ({WRITES}, set()), subjects=_targets, review=_review)
def file(call, request: File) -> Download:
    return _checked(call, request)


@dataclass(frozen=True)
class Removal:
    message: str


@dataclass(frozen=True)
class Plan:
    subject: Subject
    review: str
    group: str = ""
    name: str = ""


def _inventory(folder):
    entries = []
    pending = [folder]
    while pending:
        parent = pending.pop()
        try:
            children = list(parent.iterdir())
        except OSError:
            entries.append((parent.relative_to(folder).as_posix(), "unknown", 0, 0))
            continue
        for child in children:
            relative = child.relative_to(folder).as_posix()
            try:
                info = child.lstat()
                linked = S_ISLNK(info.st_mode) or child.is_junction()
            except OSError:
                entries.append((relative, "unknown", 0, 0))
                continue
            if linked:
                kind = "link"
            elif S_ISDIR(info.st_mode):
                kind = "folder"
                pending.append(child)
            elif S_ISREG(info.st_mode):
                kind = "file"
            else:
                kind = "unknown"
            entries.append((relative, kind, info.st_size, info.st_mtime_ns))
    return sorted(entries)


def _identity(key, facts):
    return Subject("removal", key, (("revision", sha256(json.dumps(facts).encode()).hexdigest()),))


def _folder_plan(store, key, session, problem):
    entries = _inventory(store.session_dir(key))
    known = [(name, size) for name, kind, size, _ in entries if kind == "file"]
    unknown = sum(kind in ("unknown", "link") for _, kind, _, _ in entries)
    label = _name(session) if session else key
    total = sum(size for _, size in known)
    lines = [problem] if problem else []
    lines.append(f"Permanently delete {label} and its files? The whole folder goes: "
                 f"{len(known)} files, {total} bytes. It cannot be resumed, and this cannot be undone. "
                 "Copies already sent to a service or saved elsewhere remain.")
    lines.extend(f"{name} ({size} bytes)" for name, size in known[:200])
    if len(known) > 200:
        lines.append(f"and {len(known) - 200} more")
    if unknown:
        lines.append(f"{unknown} entries could not be read. They go too.")
    return Plan(_identity(key, (entries, label, session and session.state)), "\n".join(lines))


def _file_plan(store, session, request):
    group, name, item = _file(session, request)
    path = store._saved_file(session, group, name)
    try:
        info = path.lstat()
    except FileNotFoundError:
        size, modified = 0, None
    else:
        size, modified = info.st_size, info.st_mtime_ns
    label = _name(session)
    rows = ("Its rows stay in this drive's records and in every export. Deleting the whole drive removes them."
            if group == "parts" else "Rows imported from it stay.")
    review = (f"Permanently delete {name} ({size} bytes) from {label}? This cannot be undone. "
              f"Copies already sent to a service will remain there. {rows} "
              "To take it out of the way and keep it, use Quarantine.")
    if modified is None:
        review = "The file is gone. Delete its entry. " + review
    facts = (label, session.state, item.sha256, size, modified)
    return Plan(_identity(request.ref, facts), review, group, name)


def _plan(call, request, drive, store):
    active = drive._active
    if ((active and active.recorder.session.id == request.session)
            or DriveRecorder.active(store, request.session) is not None):
        raise Refused("conflict", STOP)
    session, problem = _selected(call, request)
    if problem == BUSY or (problem and isinstance(request, File)):
        raise Refused("conflict", problem)
    if session and session.state not in CLOSED:
        raise Refused("stale", CHANGED if call.subjects else STOP)
    try:
        if isinstance(request, File):
            plan = _file_plan(store, session, request)
        else:
            plan = _folder_plan(store, request.session, session, problem)
    except (OSError, ValueError) as error:
        raise Refused("conflict", BUSY) from error
    if call.subjects and plan.subject.encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    return plan


def _removal(call, request):
    drive, store = _service(call, "drive"), _store(call)
    with drive._lock, store._io:
        return _plan(call, request, drive, store)


def _bound(call, request):
    return (_removal(call, request).subject,)


def _question(call, request):
    return _removal(call, request).review


@panel.action("library.eraseFile", ERASES, label="Delete file", menu=MENU, context=("grid",), needs=LOCAL,
              classify=lambda call, request: ({ERASES}, set()), subjects=_bound, review=_question)
def erase_file(call, request: File) -> Removal:
    drive, store = _service(call, "drive"), _store(call)
    with drive._lock, store._io:
        plan = _plan(call, request, drive, store)
        try:
            store.delete_file(request.session, plan.group, plan.name, confirm=True)
        except ManifestNotSaved:
            return Removal("The file is gone. Its entry could not be removed. Press Delete again.")
        except (OSError, ValueError) as error:
            raise Refused("conflict", "Close programs that use this file and delete again.") from error
    return Removal("File removed.")


@panel.action("library.erase", ERASES, label="Delete recording", menu=MENU, context=("grid",),
              classify=lambda call, request: ({ERASES}, set()), subjects=_bound, review=_question)
def erase(call, request: Selection) -> Removal:
    drive, store = _service(call, "drive"), _store(call)
    with drive._lock, store._io:
        _plan(call, request, drive, store)
        try:
            store.delete(request.session, confirm=True)
        except OSError:
            left = _inventory(store.folder(request.session))
            count = sum(kind != "folder" for _, kind, _, _ in left)
            return Removal(f"Not everything could be removed. {count} files are left. "
                           "Close programs that use them and delete again.")
    return Removal("Recording removed.")


@dataclass(frozen=True)
class Resumed:
    state: str
    recording: Annotated[str, Shown(label="ID")]
    warnings: str
    drive: Annotated[str, Shown(label="", view="drive-download")]


def _resume_plan(call, request, drive):
    if request.session not in call.document.objects:
        raise Refused("stale", CHANGED)
    if drive._active:
        if drive._active.recorder.session.id == request.session:
            raise Refused("conflict", "This recording is already running.")
        raise Refused("conflict", "Another drive is running.")
    session = _session(call, request)
    if session.origin == "import":
        raise Refused("conflict", "Imported recordings cannot be resumed.")
    ports = session_ports(session)
    field = call.services.field
    connections = []
    if ports:
        if not call.access.capabilities.get("local"):
            raise Refused("conflict", "Resume this drive with its selected boards at this computer.")
        boards = _service(call, "boards")
        connected = set(boards.connected())
        devices = {row["port"]: row for row in call.services.boards()}
        for port in ports:
            row = devices.get(port)
            if not row or not row["connected"] or row["gated"] or port not in connected:
                raise Refused("conflict", "Reconnect all selected boards before resuming.")
            connections.append((port, row["id"], row["firmware"]))
    uploads_start = automatic(field.load_settings())
    name = _name(session)
    facts = (name, session.state, session.row_policy, [ref.to_json() for ref in session.sources],
             connections, drive.preferences(), uploads_start)
    revision = sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
    subject = Subject("resume", session.id, (("revision", revision),))
    if call.subjects and subject.encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    sources = ", ".join(_clean(f"{ref.family} ({ref.id})") for ref in session.sources)
    uploads = ("Upload on its own is on. Ending this drive in the workspace keeps its files on this "
               "computer. Stop and save on the older Drive page sends its finished files."
               if uploads_start else "Uploads do not start automatically.")
    review = (f"Resume {name}? Sources: {sources or 'none'}. Ports: {', '.join(ports) or 'none'}. "
              f"Row policy: {session.row_policy}. {uploads} "
              "An active scan sends probe requests from this computer or scanner nodes.")
    return Plan(subject, review)


def _resume(call, request):
    drive = _service(call, "drive")
    with drive._lock:
        return _resume_plan(call, request, drive)


@panel.action("library.resume", TX, WRITES, label="Resume", menu=("Run", "Capture", "Library"),
              context=("grid",), classify=lambda call, request: ({TX, WRITES}, set()),
              subjects=lambda call, request: (_resume(call, request).subject,),
              review=lambda call, request: _resume(call, request).review)
def resume(call, request: Selection) -> Resumed:
    drive = _service(call, "drive")
    with call.services.field.starting() as ready, drive._lock:
        if not ready:
            raise Refused("unavailable", "The app is closing.")
        _resume_plan(call, request, drive)
        try:
            session = drive.resume(request.session, stopped=call.stopped)
        except StartKept as error:
            raise Refused("conflict", error.said) from error
        except (RuntimeError, OSError) as error:
            raise Uncertain from error
        except ValueError as error:
            raise Refused("conflict", _clean(str(error))) from error
    return Resumed(session.state, session.id, " · ".join(_clean(w.text) for w in session.warnings),
                   "/work/capture/drive?run=" + quote(session.id, safe=""))


@dataclass(frozen=True)
class ChosenLog:
    file: Annotated[FileRef, Limit(high=wardrive_import.TEXT_FILE_LIMIT),
                    Shown(label="Browse for WiGLE CSV or KML")]


@panel.query("library.browse", label="Browse…", menu=MENU, context=("grid",), roles=("operator",),
             hosts=("webview", "qtwebengine"), needs=LOCAL, load="edit",
             output="preview")
def browse_log(call, request: ChosenLog) -> maplogs.Preview:
    return maplogs.browse(call, request.file.key, analyze_log)


@dataclass(frozen=True)
class CheckedLog(File):
    session: Annotated[Key, re.compile(f"{RECORDING}|staged"), Shown(hidden=True)]
    digest: Annotated[Key, re.compile("[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Analyze(CheckedLog):
    nodes: Annotated[int | None, Limit(low=1, high=5000), Shown(label="Nodes (default 3)")]


@panel.query("library.open", label="Open log", menu=MENU, context=("grid",), roles=("operator",),
             needs=(Need("madeHere", HERE),), classify=lambda call, request: ({READ}, set()))
def open_log(call, request: File) -> maplogs.Preview:
    return maplogs.preview(call, request, analyze_log)


@panel.query("library.analyze", label="Analyze WiGLE CSV", menu=("Tools", "Capture", "Library"),
             context=("grid",), roles=("operator",), needs=LOCAL,
             classify=lambda call, request: ({READ}, set()))
def analyze_log(call, request: Analyze) -> maplogs.Report:
    return maplogs.analyze(call, request, (save_kml, save_gpx, save_geojson))


@panel.action("library.saveKML", WRITES, label="Save KML", menu=MENU, context=("grid",),
              needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
              subjects=maplogs.subjects, review=maplogs.question)
def save_kml(call, request: CheckedLog) -> maplogs.Saved:
    return maplogs.save(call, request)


@panel.action("library.saveGPX", WRITES, label="Save GPX", menu=MENU, context=("grid",),
              needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
              subjects=maplogs.subjects, review=maplogs.question)
def save_gpx(call, request: CheckedLog) -> maplogs.Saved:
    return maplogs.save(call, request)


@panel.action("library.saveGeoJSON", WRITES, label="Save GeoJSON", menu=MENU, context=("grid",),
              needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
              subjects=maplogs.subjects, review=maplogs.question)
def save_geojson(call, request: CheckedLog) -> maplogs.Saved:
    return maplogs.save(call, request)


@panel.query("library.list", label="List saved trails", menu=("Tools", "Capture", "Library"),
             context=("grid",), needs=(Need("madeHere", HERE),),
             classify=lambda call, request: ({READ}, set()))
def saved_trails(call, request: Browse) -> Paged[trails.Trail]:
    return trails.listing(request, open_trail)


@panel.query("library.snapshot", label="Load map snapshot", menu=("Tools", "Capture", "Library"),
             context=("grid",), needs=(Need("madeHere", HERE),),
             classify=lambda call, request: ({READ}, set()))
def snapshot(call, request: Selection) -> trails.View:
    return trails.view(call, save_trail, session=request.session)


@panel.query("library.trail", label="Open trail", menu=MENU, context=("grid",),
             needs=(Need("madeHere", HERE),), classify=lambda call, request: ({READ}, set()))
def open_trail(call, request: trails.Open) -> trails.View:
    return trails.view(call, save_trail, ref=request.ref)


@panel.action("library.saveTrail", WRITES, label="Save trail", menu=MENU, context=("grid",),
              needs=(Need("madeHere", HERE),), classify=lambda call, request: ({WRITES}, set()),
              subjects=trails.subjects, review=trails.question)
def save_trail(call, request: trails.Save) -> trails.Saved:
    return trails.save(call, request, saved_trails)
