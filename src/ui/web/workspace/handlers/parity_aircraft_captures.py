"""Aircraft recording controls and local capture groups for the workspace."""

import csv
import os
import re
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from hashlib import file_digest, sha256
from pathlib import Path
from stat import S_ISREG
from uuid import uuid4

from flask import abort, current_app, request, session

from src.core import install, local_paths
from src.core.aircraft import avr, captures
from src.core.aircraft.files import stem_time
from src.core.field import codec
from src.core.firmware_artifact import _publish_no_replace

LIST = "aircraft.captureList"
START = "aircraft.recordTrack"
FINISH = "aircraft.finishTrack"
RECOVER = "aircraft.salvageTrack"
REMOVE = "aircraft.removeTrack"
UNDO = "aircraft.restoreTrack"
ACTIONS = {RECOVER: "interrupted", REMOVE: "saved", UNDO: "removed"}
CLASSES = {LIST: "READ", START: "WRITES", FINISH: "STOP", RECOVER: "WRITES",
           REMOVE: "ERASES", UNDO: "WRITES"}


def _classify(call):
    command = call.command["id"]
    if command == LIST:
        event = request.get_json()
        document = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
        registry = current_app.view_functions["workspace.commands"]().get_json()
        if (document != call.document_id or event["revision"] != call.document.revision
                or event["registryRevision"] != registry.get("registry", registry)["revision"]):
            abort(409, "The aircraft page changed. Reopen it.")
        if call.request["order"] not in ("newest", "oldest"):
            abort(400, "Choose a recording order.")
    elif not re.fullmatch("[a-f0-9]{64}", next(iter(call.request.values()))):
        abort(400, "Refresh captures and choose a current item.")
    return {CLASSES[command]}, set()


def _key(*values):
    return sha256(repr(values).encode()).hexdigest()


def _directory(path):
    if local_paths.refusal(str(path), folder=True) or path.is_symlink() or path.is_junction():
        raise ValueError
    return path


def _version(path):
    info = path.lstat()
    if not S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


@dataclass(frozen=True)
class Group:
    state: str
    stem: str
    folder: Path
    members: tuple

    def path(self, kind):
        name = self.stem + captures._SUFFIX[kind]
        return self.folder / (f".{name}.part" if self.state == "interrupted" else name)

    def display(self, kind):
        return self.path(kind).name.split("_", 1)[1]

    def describe(self, document):
        return dict(key=_key(document, self), state=self.state, time=stem_time(self.stem),
                    files=[dict(name=self.display(kind), bytes=version[-1], type=kind)
                           for kind, version in self.members])

    def proof(self):
        hashes = []
        for kind, version in self.members:
            path = self.path(kind)
            if version[-1] > captures._LIMIT + 1024 or _version(path) != version:
                raise ValueError
            with path.open("rb") as stream:
                hashes.append(file_digest(stream, "sha256").hexdigest())
            if _version(path) != version:
                raise ValueError
        return _key(self, hashes)


def _completed(library, state):
    active = library._active
    for item in library.list():
        if item["epoch"] is None or active and item["stem"] == active.stem:
            continue
        stem = item["stem"]
        yield Group(state, stem, library.root, tuple(
            (kind, _version(library._final(stem, kind))) for kind in item["types"]))


def _groups(library):
    root = library.root
    active = library._active
    yield from _completed(library, "saved")
    pending = {}
    for path in sorted(root.glob(".*.part")):
        match = captures._PART.fullmatch(path.name)
        if not match or path.is_symlink():
            continue
        stem, suffix, _ = match.groups()
        if active and active.stem == stem:
            continue
        try:
            stem_time(stem)
        except ValueError:
            continue
        pending.setdefault(stem, []).append((captures._KINDS[suffix], _version(path)))
    for stem, members in pending.items():
        yield Group("interrupted", stem, root, tuple(members))
    for directory in _directory(root / ".removed").glob("*"):
        if not re.fullmatch("[a-f0-9]{32}", directory.name):
            continue
        yield from _completed(captures.CaptureLibrary(_directory(directory)), "removed")


def _move_group(pairs):
    moved = []
    try:
        for source, target in pairs:
            _publish_no_replace(source, target)
            moved.append((source, target))
    except (ValueError, OSError):
        for source, target in reversed(moved):
            _publish_no_replace(target, source)
        raise


def _move(library, group):
    if group.state == "removed":
        if any(os.path.lexists(library._final(group.stem, kind))
               or os.path.lexists(library._part(group.stem, kind)) for kind in captures._SUFFIX):
            abort(409, "Another capture occupies that recording time. No files restored.")
        target = library.root
    else:
        target = _directory(library.root / ".removed") / uuid4().hex
        target.mkdir(parents=True)
    _move_group([(group.path(k), target / group.path(k).name) for k, _ in group.members])


def _valid(line, kind):
    if not line.endswith(b"\n"):
        return False
    if kind == "avr":
        frame = line.rstrip(b"\r\n")
        return (len(frame) <= 42 and frame.endswith(b";") and frame.count(b";") == 1
                and avr.parse(frame) is not None)
    try:
        row = next(csv.reader([line.decode("ascii")], strict=True))
        if len(row) != 10 or not row[0].endswith("Z") or not re.fullmatch("[0-9A-F]{6}", row[1]):
            return False
        codec.epoch(datetime.fromisoformat(row[0]).timestamp())
        codec.latitude(float(row[3]))
        codec.longitude(float(row[4]))
        for value in row[5:9]:
            if value:
                codec.number(float(value))
        return True
    except (csv.Error, ValueError, OverflowError, OSError):
        return False


def _survivors(group, kind, version):
    path = group.path(kind)
    if _version(path) != version:
        raise ValueError
    rows = size = 0
    with path.open("rb") as stream:
        if kind == "track":
            if stream.readline(512) != captures.TRACK_HEADER.encode():
                return 0, 0
            size = stream.tell()
        while line := stream.readline(512):
            if not _valid(line, kind):
                break
            size += len(line)
            rows += 1
    return rows, size


def _recover(library, group, proof):
    stem = library._unused(stem_time(group.stem))
    archive = _directory(library.root / ".interrupted") / uuid4().hex
    archive.mkdir(parents=True)
    reports, moves = [], []
    for kind, version in group.members:
        rows, size = _survivors(group, kind, version)
        source = group.path(kind)
        final = library._final(stem, kind)
        reports.append(dict(name=group.display(kind), rows=rows, lost=version[-1] - size,
                            saved=final.name.split("_", 1)[1] if rows else ""))
        if rows:
            stage = archive / (final.name + ".part")
            with source.open("rb") as reader, stage.open("xb") as writer:
                remaining = size
                while remaining:
                    data = reader.read(min(remaining, 1024 * 1024))
                    if not data:
                        raise ValueError
                    writer.write(data)
                    remaining -= len(data)
                writer.flush()
                os.fsync(writer.fileno())
            moves.append((stage, final))
        moves.append((source, archive / source.name))
    if group.proof() != proof:
        raise ValueError
    if any(row["rows"] for row in reports):
        _move_group(moves)
    return reports


@dataclass
class Recording:
    key: str
    active: captures._Capture
    counts: dict
    retained: dict
    initial_shift: int
    joined: bool
    feed: object
    reason: str = ""

    def progress(self, air, library):
        live = library._active is self.active
        if not live and not self.reason:
            self.reason = air._capture_error or library.reason or (
                "Viewer closed" if not air._viewer else "Recording finished")
            if library.reason or air._capture_error:
                self.counts = self._saved_counts(library)
        delta = self.active.shift - self.initial_shift
        if delta:
            clock = f"GPS corrected {delta:+d} s"
        elif not self.active.dated:
            clock = "Provisional system time"
        else:
            clock = "GPS time"
        return dict(record=self.key, active=live, time=self.active.base,
                    bytes=self.active.size, retained=self.retained,
                    added={field: max(0, self.counts[field] - count)
                           for field, count in self.retained.items()},
                    clock=clock, reason=self.reason or library.reason)

    def _saved_counts(self, library):
        # A limit can stop the writer halfway through the last receiver batch.
        totals = dict(points=0, frames=0)
        for kind, field in (("track", "points"), ("avr", "frames")):
            path = library._final(self.active.stem, kind)
            if path.is_file():
                with path.open("rb") as stream:
                    lines = sum(chunk.count(b"\n") for chunk in iter(
                        lambda: stream.read(1024 * 1024), b""))
                totals[field] = max(0, lines - int(kind == "track"))
        return totals


@contextmanager
def _locked(field):
    # Constructing the field service would recover files during a read.
    with field._lock:
        air = field._services.get("aircraft")
        library = field._services.get("capture_library")
        if library is None:
            root = _directory(install.aircraft_dir()) / "captures"
            yield None, captures.CaptureLibrary(_directory(root))
            return
    with air._lock if air else nullcontext(), library._lock:
        _directory(library.root.parent)
        _directory(library.root)
        yield air, library


def bind(services):
    feed = recording = None
    generation = uuid4().hex

    def state(air, library):
        nonlocal feed, generation
        if air is None:
            return dict(session="", source="", raw=False, viewer=False, drive=False,
                        message="Offline. No aircraft receiver is running.")
        if air._stop is not feed:
            feed = air._stop
            generation = uuid4().hex
        status = air.status()
        ready = (status["listening"] and air._thread and not air._stop.is_set()
                 and (status["viewer"] or status["drive"]) and not air._closed
                 and air._captures is library and not air._recording and not library._active)
        key = _key(generation, air._source, air._receiver, air._viewer,
                   air._drive.session_id if air._drive else None) if ready else ""
        return dict(session=key, source=status["source"], raw=status["raw"],
                    viewer=status["viewer"], drive=status["drive"], message=status["detail"])

    def report(call, air, library, message="", recovered=None):
        data = state(air, library)
        progress = recording.progress(air, library) if recording and air else None
        if library._active and not (progress and progress["active"]):
            data["message"] = "Another capture is running."
        items = [group.describe(call.document_id) for group in _groups(library)]
        items.sort(key=lambda item: item["time"], reverse=call.request.get("order") != "oldest")
        return dict(kind="aircraftCaptures", input=data, progress=progress,
                    items=items, message=message, recovered=recovered or [])

    def run(call, review=False):
        nonlocal generation, recording
        command = call.command["id"]
        with _locked(services.field) as (air, library):
            if command == LIST:
                return report(call, air, library)
            if command == START:
                source = state(air, library)
                if source["session"] != call.request["session"]:
                    abort(409, "The listening session changed. Refresh captures.")
                subjects = (source["session"], source["source"],
                            "viewer" if source["viewer"] else "drive")
                if review:
                    return subjects
                if call.subjects != subjects:
                    abort(409, "The aircraft source changed.")
                joined = not source["viewer"]
                if joined:
                    join = air.start_viewer(air._source, stopped=call.stopped)
                    if not join.get("viewer"):
                        abort(409, join["reason"] if join.get("stopped")
                              else "Could not join the drive feed.")
                started = air.capture(True, stopped=call.stopped)
                if not started["ok"]:
                    if joined:
                        air.stop_viewer()
                    abort(409, started["reason"] if started.get("stopped") else
                          "Could not start recording. Check the clock and 32 MiB free space.")
                generation = uuid4().hex
                active = library._active
                recording = Recording(_key(generation), active, air._recording,
                                      dict(points=started["points"], frames=started["frames"]),
                                      active.shift, joined, air._stop)
                return report(call, air, library, "Recording started.")
            if command == FINISH:
                if (not recording or not air or recording.key != call.request["record"]
                        or recording.feed is not air._stop or recording.active is not library._active
                        or recording.counts is not air._recording):
                    abort(409, "That recording is no longer active. Refresh captures.")
                if recording.joined and air._drive:
                    air.stop_viewer()
                else:
                    air.capture(False)
                    if recording.joined:
                        air._stop.set()
                return report(call, air, library, "Capture stopped.")
            group = next((g for g in _groups(library) if g.state == ACTIONS[command]
                          and _key(call.document_id, g) == call.request["record"]), None)
            if group is None:
                abort(409, "The selected capture changed. Refresh captures.")
            proof = group.proof()
            subjects = (proof, *(f"{group.display(k)} ({v[-1]} bytes)" for k, v in group.members))
            if review:
                return subjects
            if call.subjects != subjects:
                abort(409, "The files changed. Review them again.")
            if command == RECOVER:
                recovered = _recover(library, group, proof)
                message = ("Recovered complete records. Originals preserved."
                           if any(r["rows"] for r in recovered) else "No complete records. Originals unchanged.")
                return report(call, air, library, message, recovered)
            _move(library, group)
            message = "Moved to Removed. Undo is available." if command == REMOVE else "Capture restored."
            return report(call, air, library, message)

    def describe(call):
        command = call.command["id"]
        if command == START:
            key, source, owner = call.subjects
            action = "Join the drive feed" if owner == "drive" else "Use the current viewer"
            frames = "Includes raw AVR frames." if source == "rtl_adsb" else "No live raw frames."
            return (f"{action} ({source}, session {key[:8]}). Save retained and new records "
                    f"locally in plain text until stopped or the viewer closes. {frames}")
        note = {RECOVER: "Save complete rows up to the first broken record. Keep the original files.",
                REMOVE: "Move these files to Removed on this computer. Undo restores them.",
                UNDO: "Restore these files to the capture library without replacing any files."}
        return "\n".join((note[command], *call.subjects[1:]))

    def handle(call, review=False):
        try:
            return run(call, review)
        except (OSError, ValueError, OverflowError):
            abort(409, "Capture storage changed or is unavailable. Refresh to check each file.")

    handle.classify = _classify
    handle.subjects = lambda call: handle(call, review=True)
    handle.review = describe
    return dict.fromkeys(CLASSES, handle)
