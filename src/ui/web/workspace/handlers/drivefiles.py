"""Inspect and manage saved recordings in the current Library grid."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Annotated
from urllib.parse import quote, urlencode

from src.core.redaction import Known, redact
from src.ui.web.drive_api import _details

from ..kit.commands import (
    READ,
    WRITES,
    Key,
    Need,
    Offer,
    Paged,
    Panel,
    Refused,
    Shown,
    Sift,
    Subject,
)
from ..kit.listing import listed

panel = Panel("library", "drivefiles", "Saved recordings")
MENU = ("File", "Capture", "Library")
LOCAL = (Need("madeHere", "Open this workspace on the local computer."),
         Need("localOnly", "Requires local-only access."))
CLOSED = ("stopped", "incomplete")
STOP = "Stop the recording first."
CHANGED = "Recording changed. Refresh and review again."
BUSY = "It could not be opened just now. Close programs that use it and refresh."
FORMATS = {"wigle": "WiGLE", "summary": "Summary", "csv": "CSV", "geojson": "GeoJSON",
           "kml": "KML", "gpx": "GPX", "json": "JSON", "aircraft": "Aircraft ZIP", "mesh": "Mesh ZIP"}
RecordingId = Annotated[Key, re.compile("[0-9]{8}-[0-9]{6}(?:-[0-9]+)?"), Shown(hidden=True)]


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
    name: str
    recording: Annotated[str, Shown(label="ID")]
    origin: str
    state: str
    started: str
    rows: int | None
    warnings: str
    inspect: Offer | None


@dataclass(frozen=True)
class SavedFile:
    id: str
    name: str
    group: str
    kind: str
    state: str
    rows: int
    bytes: Annotated[int, Shown(unit="B")]
    privacy: str
    sent: str
    save: Offer | None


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
        raise Refused("unavailable", "Drive storage is unavailable.")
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
    session, problem = _read(_store(call), key)
    if problem:
        return Recording(key, key, key, "unknown", "unreadable", "", None, problem, None)
    warnings = [_clean(w.text) for w in session.warnings]
    if session.counts.get("dropped"):
        warnings.append(f"{session.counts['dropped']} dropped")
    if session.state not in CLOSED:
        warnings.append(STOP)
    started = (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=session.started_at)).isoformat(timespec="seconds")
    return Recording(key, _clean(session.name) or key, key, session.origin, session.state, started,
                     session.counts.get("rows"), " · ".join(warnings), inspect.offer(session=key))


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
    return ", ".join(_clean(f"{service} · {receipt['state']}")
                     for service, receipt in outcomes[name].items()) or "No upload recorded."


@panel.query("library.recording", label="Inspect", menu=MENU, context=("grid",),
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
        save = None
        if operator and state != "active":
            save = file.offer(session=session.id, ref=ref, blocked=blocked)
        rows.append(SavedFile(ref, _clean(name), group, item.kind, state,
                              data.get("rows", data.get("rows_ok")), item.bytes,
                              data["privacy"].replace("_", " "), _sent(details["outcomes"], name), save))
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
