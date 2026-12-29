"""Review changes to closed drive recordings and save only the reviewed bytes."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from hashlib import sha256
from stat import S_ISREG
from uuid import uuid4

from flask import abort, g, request

from src.core import kept_files, local_paths
from src.core.drive import summary_csv
from src.core.field import files
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.observation import Observation
from src.core.field.source import FileKind, SourceFile
from src.core.redaction import Known, redact

LIST = "library.careList"
PREVIEW = "library.carePreview"
SUMMARY = "library.saveSummary"
HOLD = "library.quarantineLog"
UNDO = "library.restoreLog"
RISKS = {SUMMARY: {"WRITES"}, HOLD: {"ERASES", "WRITES"}, UNDO: {"WRITES"},
         PREVIEW: {"READ"}}
DIGEST = re.compile("[a-f0-9]{64}")
MAX_BYTES = 64 * 1024**2
RECEIPT_MAX = 1024**2
RETENTION = "Remote copies and upload history stay unchanged. Upload receipts stay on this computer."


def _digest(data):
    return sha256(data).hexdigest()


def _encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def mark(name: str, sha256: str | None) -> str:
    return _digest(_encode([name, sha256]))


def _name(item):
    return item.name if isinstance(item, SourceFile) else item.filename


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


def verify_original(store, session, file):
    folder = _child(store.session_dir(session.id), "originals")
    _read(_child(folder, file.name), file.sha256)


def _publish(dest, data):
    stage = dest.with_name(uuid4().hex + ".part")
    files.atomic_write_private(stage, data)
    files.promote(stage, dest)


@dataclass(frozen=True)
class Log:
    group: str
    item: SourceFile | DrivePart
    ahead: tuple[str, ...] | int

    @property
    def name(self):
        return _name(self.item)

    @property
    def mark(self):
        return mark(_name(self.item), self.item.sha256)

    def record(self, key):
        return _encode([key, self.group, self.item.to_json(), self.ahead])

    def restore_index(self, entries, held):
        order = _order(self.group, entries, (*held, self))
        ahead = set(order[:order.index(self.mark)])
        return sum(mark(_name(item), item.sha256) in ahead for item in entries)

    def path(self, folder):
        if self.group == "originals":
            folder = _child(folder, self.group)
        elif not re.fullmatch(r"part-[0-9]{5,}\.jsonl", self.name):
            raise ValueError("Invalid log part")
        return _child(folder, self.name)


def _is_log(item):
    if isinstance(item, SourceFile):
        return item.name.lower().endswith((".csv", ".log", ".jsonl", ".json")) and _safe(item.name)
    return bool(item.sha256 and item.state != "active" and item.kind == FileKind.CC_JSON
                and re.fullmatch(r"part-[0-9]{5,}\.jsonl", item.filename))


def _order(group, entries, held):
    """The marks of the listed entries, with each held log at the place its receipt gives it."""
    order = [mark(_name(item), item.sha256) for item in entries]
    listed = set(order)
    missing = {log.mark: log.ahead for log in held
               if log.group == group and log.mark not in listed}
    # An older receipt's number counts every log, so the lower numbers and the logs placed by
    # name have to be back before it is right.
    for other, ahead in sorted(missing.items(),
                               key=lambda pair: pair[1] if isinstance(pair[1], int) else -1):
        if not isinstance(ahead, int):
            before = set(ahead)
            ahead = max((index for index, value in enumerate(order, 1) if value in before),
                        default=0)
        order.insert(ahead, other)
    return order


def _logs(session, held=()):
    for group, entries in (("originals", session.files), ("parts", session.parts)):
        order = _order(group, entries, held)
        for item in entries:
            if _is_log(item):
                log = Log(group, item, ())
                yield replace(log, ahead=tuple(sorted(set(order[:order.index(log.mark)]))))


@dataclass(frozen=True)
class Unreadable:
    session: str


def _held(folder, session) -> Iterator[Log | Unreadable]:
    try:
        vault = _child(folder, "quarantine")
        copies = sorted(vault.glob("*.log"))
    except (OSError, ValueError):
        yield Unreadable(session.id)
        return
    for copy in copies:
        if not DIGEST.fullmatch(copy.stem):
            continue
        try:
            _child(vault, copy.name)
            receipt = _child(vault, copy.stem + ".json")
            raw = _read(receipt, copy.stem, RECEIPT_MAX)
            key, group, item, ahead = json.loads(raw)
            if key != session.id or group not in ("originals", "parts"):
                raise ValueError("Invalid quarantine receipt")
            if isinstance(ahead, list) and all(DIGEST.fullmatch(value) for value in ahead):
                ahead = tuple(sorted(set(ahead)))
            elif type(ahead) is not int or ahead < 0:
                raise ValueError("Invalid quarantine order")
            record = SourceFile if group == "originals" else DrivePart
            log = Log(group, record.from_json(item), ahead)
            if not log.item.sha256 or log.record(key) != raw or not _safe(log.name):
                raise ValueError("Invalid log receipt")
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            yield Unreadable(session.id)
        else:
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


def _choices(store, ids, unreadable=None):
    for key in ids:
        session = store.load(key)
        if session.state not in ("stopped", "incomplete") or any(
                part.state == "active" for part in session.parts):
            continue
        if session.parts and session.counts.get("rows"):
            yield Choice(SUMMARY, session)
        folder = store.session_dir(key)
        listed_copies = set()
        held = []
        for log in _held(folder, session):
            if isinstance(log, Unreadable):
                if unreadable is not None:
                    unreadable.add(log.session)
                continue
            entries = session.files if log.group == "originals" else session.parts
            if _is_log(log.item) and log.item in entries:
                listed_copies.add((log.group, log.name))
                try:
                    _read(log.path(folder), log.item.sha256)
                except (OSError, ValueError):
                    yield Choice(UNDO, session, log)
                else:
                    # Earlier restores left a verified copy with its original receipt.
                    yield Choice(HOLD, session, log)
            else:
                held.append(log)
                yield Choice(UNDO, session, log)
        for log in _logs(session, held):
            if (log.group, log.name) not in listed_copies:
                yield Choice(HOLD, session, log)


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
            path = Log("parts", part, ()).path(folder)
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
    name = redact(log.name, Known()).text
    field = "files" if log.group == "originals" else "parts"
    entries = getattr(session, field)
    conflict = undo and (path.exists() or any(
        item != log.item and _name(item) == log.name
        for item in entries
    ))
    target = f"{name} in {key} ({len(data)} bytes)"
    if undo:
        notice = f"Restore the verified local copy of {target}."
    else:
        notice = f"Move {target} to local quarantine. Undo can restore it."
        if log.group == "parts":
            notice += (" Its rows stay in this drive's records and in every export. Deleting the"
                       " whole drive removes them.")
    blocked = ""
    if len(record) > RECEIPT_MAX:
        blocked = "This log's saved details are too large to quarantine. Nothing was moved."
    elif (undo or receipt.exists()) and _read(receipt, limit=RECEIPT_MAX) != record:
        raise ValueError("Receipt changed")
    elif conflict:
        blocked = "The original name is occupied. Nothing will be replaced."
    review = dict(filename=name, sha256=_digest(data), size=len(data), receipt=ref,
                  notice=f"{notice} {RETENTION}", blocked=blocked)

    def save():
        if undo:
            items = list(entries)
            if log.item not in items:
                held = [other for other in _held(folder, session) if isinstance(other, Log)]
                items.insert(log.restore_index(items, held), log.item)
                store.save(replace(session, **{field: tuple(items)}))
            files.move_new(backup, path)
            _read(path, log.item.sha256)
            files.remove_file(receipt, reason="The restored log has been verified")
            return f"Restored {name} in {key}. {RETENTION}"
        if not receipt.exists():
            _publish(receipt, record)
        if _read(receipt, limit=RECEIPT_MAX) != record:
            raise ValueError("Receipt changed")
        reuse = backup.exists()
        if not reuse:
            files.move_new(path, backup)
        _read(backup, log.item.sha256)
        if reuse:
            _read(path, log.item.sha256)
        elif path.exists():
            raise FileExistsError("The original name was taken during quarantine")
        store.delete_file(key, log.group, log.name, confirm=True)
        return f"Quarantined {name} in {key}. Choose Undo to restore it. {RETENTION}"

    return review, save


def _classify(call):
    fields = call.request
    action = call.command["id"]
    selection = fields["selection"]
    if not DIGEST.fullmatch(selection):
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
        try:
            with store._io:
                if store.root.is_symlink() or store.root.is_junction():
                    raise ValueError("Linked storage")
                unreadable = set()
                choices = _choices(store, call.document.objects, unreadable)
                if command == LIST:
                    rows = [item.describe() for item in choices]
                    return dict(kind="careList", choices=rows, unreadable=sorted(unreadable))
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
    return {LIST: run, PREVIEW: run, SUMMARY: apply, HOLD: apply, UNDO: apply}
