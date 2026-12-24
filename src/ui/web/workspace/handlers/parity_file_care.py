"""Review changes to closed drive recordings and save only the reviewed bytes."""

import json
import re
from base64 import b64decode
from contextlib import nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
from stat import S_ISREG
from uuid import uuid4

from flask import abort, g, request

from src.core import kept_files, local_paths
from src.core.aircraft import files as aircraft
from src.core.drive import summary_csv
from src.core.field import files
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.observation import Observation
from src.core.field.source import FileKind, SourceFile
from src.core.redaction import Known, redact
from src.ui.web import qm_import_api

LIST = "library.careList"
PREVIEW = "library.carePreview"
SUMMARY = "library.saveSummary"
HOLD = "library.quarantineLog"
UNDO = "library.restoreLog"
RECOVER = "library.saveCompanions"
RISKS = {SUMMARY: {"WRITES"}, HOLD: {"ERASES", "WRITES"}, UNDO: {"WRITES"},
         RECOVER: {"WRITES"}, PREVIEW: {"READ"}}
DIGEST = re.compile("[a-f0-9]{64}")
MAX_BYTES = 64 * 1024**2
RETENTION = "Remote copies and upload history stay unchanged. Upload receipts stay on this computer."


def _digest(data):
    return sha256(data).hexdigest()


def _encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def _safe(name):
    return (isinstance(name, str) and len(name) <= 255 and not kept_files.is_device_name(name)
            and local_paths.is_local_filename(name) and not name.endswith((" ", ".")))


def _child(folder, name):
    if not _safe(name):
        raise ValueError("Invalid local name")
    path = folder / name
    if path.is_symlink() or path.is_junction():
        raise ValueError("Linked file or directory")
    return path


def _read(path, expected=None, limit=MAX_BYTES):
    info = path.lstat()
    if not S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError("Expected a bounded regular file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) != info.st_size or (expected and _digest(data) != expected.lower()):
        raise ValueError("File changed")
    return data


def _publish(dest, data):
    stage = dest.with_name(uuid4().hex + ".part")
    files.atomic_write_private(stage, data)
    files.promote(stage, dest)


@dataclass(frozen=True)
class Log:
    group: str
    item: SourceFile | DrivePart
    position: int

    @property
    def name(self):
        return self.item.name if self.group == "originals" else self.item.filename

    def record(self, key):
        return _encode([key, self.group, self.item.to_json(), self.position])

    def path(self, folder):
        if self.group == "originals":
            folder = _child(folder, self.group)
        elif not re.fullmatch(r"part-[0-9]{5,}\.jsonl", self.name):
            raise ValueError("Invalid log part")
        return _child(folder, self.name)


def _logs(session):
    for index, item in enumerate(session.files):
        if item.name.lower().endswith((".csv", ".log", ".jsonl", ".json")) and _safe(item.name):
            yield Log("originals", item, index)
    for index, part in enumerate(session.parts):
        if (part.sha256 and part.state != "active" and part.kind == FileKind.CC_JSON
                and re.fullmatch(r"part-[0-9]{5,}\.jsonl", part.filename)):
            yield Log("parts", part, index)


def _held(folder, session):
    vault = _child(folder, "quarantine")
    if not vault.exists():
        return
    for receipt in sorted(vault.glob("*.json")):
        if not DIGEST.fullmatch(receipt.stem):
            continue
        raw = _read(_child(vault, receipt.name), limit=1024**2)
        key, group, item, position = json.loads(raw)
        if (key != session.id or _digest(raw) != receipt.stem or group not in ("originals", "parts")
                or type(position) is not int or position < 0):
            raise ValueError("Invalid quarantine receipt")
        record = SourceFile if group == "originals" else DrivePart
        log = Log(group, record.from_json(item), position)
        if not log.item.sha256 or log.record(key) != raw or not _safe(log.name):
            raise ValueError("Invalid log receipt")
        current = next((entry for entry in _logs(session)
                        if entry.name == log.name and entry.group == group), None)
        if current is None or (current.item == log.item and not log.path(folder).exists()):
            yield log


@dataclass(frozen=True)
class Choice:
    action: str
    session: DriveSession
    log: Log | None = None

    def describe(self):
        key = self.session.id
        if not self.log:
            label = "Device summary · " + redact(self.session.name, Known()).text
            identity = key
        else:
            label = ("Undo" if self.action == UNDO else "Quarantine") + " · " + redact(
                self.log.name, Known()).text
            identity = _digest(self.log.record(key))
        return dict(selection=_digest((self.action + identity).encode()), action=self.action,
                    label=f"{label} · {key}")


def _choices(store, ids):
    for key in ids:
        session = store.load(key)
        if session.state not in ("stopped", "incomplete") or any(
                part.state == "active" for part in session.parts):
            continue
        if session.parts and session.counts.get("rows"):
            yield Choice(SUMMARY, session)
        for log in _logs(session):
            yield Choice(HOLD, session, log)
        for log in _held(store.session_dir(key), session):
            yield Choice(UNDO, session, log)


def _summary(folder, session):
    originals = {file.name: file for file in session.files}
    part_count = len(session.parts)
    recorded_rows = 0
    for part in session.parts:
        if not part.sha256:
            raise ValueError("Unverified part")
        source = originals.get(part.filename)
        if source:
            if source.sha256 != part.sha256:
                raise ValueError("Part identity changed")
            path = _child(_child(folder, "originals"), source.name)
        else:
            path = Log("parts", part, 0).path(folder)
            recorded_rows += part.rows
        data = _read(path, part.sha256)
        if len(data) != part.bytes:
            raise ValueError("Incomplete part")

    # Imported CSV parts and recorded JSON lines share one ordered observation stream.
    raw = _read(_child(folder, "observations.jsonl"))
    observations = raw.count(b"\n")
    if (not raw.endswith(b"\n") or observations != session.counts.get("rows")
            or session.origin != "import" and observations != recorded_rows):
        raise ValueError("Incomplete observation stream")
    rows = (Observation.from_json(json.loads(line)) for line in raw.splitlines())
    content = summary_csv.summarize(rows).encode()
    parsed = summary_csv.read(content.decode())
    if parsed.bad or not parsed.rows:
        raise ValueError("No complete summary")
    name = session.id + ".summary.csv"
    path = _child(_child(folder, "exports"), name)
    count = len(parsed.rows)
    review = dict(fields=parsed.header, rows=parsed.rows[:100], total=count, parts=part_count,
                  filename=name, sha256=_digest(content), stream=_digest(raw),
                  notice=f"Write {count} device rows from {part_count} parts to exports/{name}.",
                  blocked="This summary already exists. It will stay unchanged." if path.exists() else "")

    def save():
        _publish(path, content)
        return f"Saved {count} device rows in {session.id}/exports/{name}."

    return review, save


def _log_change(store, choice, folder):
    session, log = choice.session, choice.log
    key = session.id
    path = log.path(folder)
    vault = _child(folder, "quarantine")
    record = log.record(key)
    ref = _digest(record)
    receipt = _child(vault, ref + ".json")
    backup = _child(vault, ref + ".log")
    undo = choice.action == UNDO
    data = _read(backup if undo else path, log.item.sha256)
    if len(data) != log.item.bytes:
        raise ValueError("File changed")
    if not undo and backup.exists() and _read(backup) != data:
        raise ValueError("Quarantine copy changed")
    if receipt.exists() and _read(receipt) != record:
        raise ValueError("Receipt changed")
    name = redact(log.name, Known()).text
    exists = undo and path.exists()
    conflict = exists and _read(path) != data
    target = f"{name} in {key} ({len(data)} bytes)"
    if undo:
        action = "Reattach" if exists else "Restore"
        notice = f"{action} the verified local copy of {target}."
    else:
        notice = f"Move {target} to local quarantine. Undo can restore it."
        if log.group == "parts":
            notice += (" Its rows stay in this drive's records and in every export. Deleting the"
                       " whole drive removes them.")
    review = dict(filename=name, sha256=_digest(data), size=len(data), receipt=ref,
                  notice=f"{notice} {RETENTION}",
                  blocked="The original name is occupied. Nothing will be replaced."
                  if conflict else "")

    def save():
        if undo:
            if not exists:
                _publish(path, data)
            field = "files" if log.group == "originals" else "parts"
            items = list(getattr(session, field))
            if log.item not in items:
                items.insert(log.position, log.item)
                store.save(replace(session, **{field: tuple(items)}))
            return f"Restored {name} in {key}. {RETENTION}"
        if not backup.exists():
            _publish(backup, data)
        if not receipt.exists():
            _publish(receipt, record)
        if (_read(backup) != data or _read(receipt) != record or _read(path) != data):
            raise ValueError("Log changed during transfer")
        store.delete_file(key, log.group, log.name, confirm=True)
        return f"Quarantined {name} in {key}. Choose Undo to restore it. {RETENTION}"

    return review, save


def _recovery(store, copies):
    entries = json.loads(copies)
    if not isinstance(entries, list) or not 1 <= len(entries) <= 16:
        raise ValueError("Invalid selection")
    staged = []
    for item in entries:
        if (not isinstance(item, list) or len(item) != 2 or not _safe(item[0])
                or not isinstance(item[1], str)):
            raise ValueError("Invalid file")
        staged.append((item[0], b64decode(item[1], validate=True)))
    if sum(len(data) for _, data in staged) > 45 * 1024:
        raise ValueError("Selection too large")
    sessions = store.list()
    plan = aircraft.preview_recovery(staged, sessions)
    review = plan.preview()
    known = {name.casefold() for name in plan.present}
    for session in sessions:
        for file in session.files:
            if file.name.casefold() in known:
                folder = _child(store.session_dir(session.id), "originals")
                _read(_child(folder, file.name), file.sha256)
    review["blocked"] = ("Resolve conflicting names before saving." if plan.conflicts else
                         "No missing companions to save." if not plan.missing else "")
    review["notice"] = (f"Save {len(plan.missing)} missing companions in a new recording. "
                        "The selected copies and completed files stay unchanged. "
                        + ", ".join(plan.missing))
    if plan.rejected:
        review["notice"] += " Some input was rejected. " + " ".join(plan.rejected)

    def save():
        saved = plan.save(store)
        return f"Saved {len(saved.files)} missing companions in new recording {saved.id}."

    return review, save


def _classify(call):
    fields = call.request
    action = call.command["id"]
    selection = fields["selection"]
    if selection == "recovery":
        if action not in (PREVIEW, RECOVER) or not fields.get("copies"):
            return set(), set()
    elif not DIGEST.fullmatch(selection) or fields.get("copies") or action == RECOVER:
        return set(), set()
    if action != PREVIEW and not DIGEST.fullmatch(fields["proof"]):
        return set(), set()
    return RISKS[action], set()


def bind(services):
    def run(call, *, commit=False):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "Library changed. Reopen it before continuing.")
        store = services.field.service("drive_store")
        if store is None:
            abort(503, "Drive storage is unavailable.")
        command = call.command["id"]
        selection = call.request.get("selection")
        recovery = selection == "recovery"
        # The archive importer shares these names. Acquire its lock before the store lock.
        lock = qm_import_api._commit_lock if recovery else nullcontext()
        try:
            with lock, store._io:
                if store.root.is_symlink() or store.root.is_junction():
                    raise ValueError("Linked storage")
                if recovery:
                    review, save = _recovery(store, call.request["copies"])
                    action = RECOVER
                else:
                    choices = _choices(store, call.document.objects)
                    if command == LIST:
                        return dict(kind="careList", choices=[item.describe() for item in choices])
                    choice = next((c for c in choices if c.describe()["selection"] == selection), None)
                    if choice is None:
                        abort(409, "The selection changed. List saved logs again.")
                    action = choice.action
                    folder = store.session_dir(choice.session.id)
                    if action == SUMMARY:
                        review, save = _summary(folder, choice.session)
                    else:
                        review, save = _log_change(store, choice, folder)
                    review["session"] = choice.session.id
                    review["manifest"] = _digest(_encode(choice.session.to_json()))
                review.update(kind="carePreview", action=action, selection=selection)
                review["proof"] = _digest(_encode(review))
                if command == PREVIEW:
                    return review
                if command != action or review["blocked"] or review["proof"] != call.request["proof"]:
                    abort(409, "Files changed or the destination is occupied. Preview again.")
                if not commit:
                    g.file_review = review["notice"]
                    return (selection, review["proof"])
                if call.subjects != (selection, review["proof"]):
                    abort(409, "The review changed. Preview again.")
                return dict(kind="careSaved", action=action, selection=selection, message=save(),
                            proof=review["proof"])
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            if commit:
                return dict(kind="careSaved", selection=selection, interrupted=True,
                            message="Save interrupted. Check the recording and quarantine before retrying.")
            abort(409, "Cannot verify the files. Check for changes or incomplete data and preview again.")

    def apply(call):
        return run(call, commit=True)

    run.classify = apply.classify = _classify
    apply.subjects = run
    apply.review = lambda call: g.file_review
    return {LIST: run, PREVIEW: run, SUMMARY: apply, HOLD: apply, UNDO: apply, RECOVER: apply}
