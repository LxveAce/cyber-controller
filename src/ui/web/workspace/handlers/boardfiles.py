"""Saved images and checks against local records, independent of a connected board."""

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from stat import S_ISREG
from typing import Annotated, NamedTuple

from flask import request as http_request

from src.core import backup, firmware_coverage, firmware_files, kept_files
from src.core.flash_core import _sha256_file
from src.core.redaction import Known, redact

from ..kit.commands import (
    ERASES,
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

panel = Panel("firmware", "boardfiles", "Saved files", scope="firmware-files", above="wire-board-fit")
MENU = ("Tools", "Devices", "Firmware", "Files")
BACKUPS = (*MENU, "Board backups")
OWN = (*MENU, "Your firmware files")
LOCAL = (Need("local", "Use this computer with remote access off."),)
DOCUMENT = ("document",)
CHANGED = "File changed. Refresh and review again."
UNREADABLE = "Cannot verify this file. Check storage and refresh."
CHECKS = {
    "ok": "Matches the saved SHA-256.",
    "mismatch": "SHA-256 mismatch. Do not restore this backup.",
    "no_meta": "Metadata missing or unreadable.",
    "no_sha": "No saved SHA-256.",
    "unreadable": "Cannot read the file or its metadata.",
    "missing": "Backup missing. Refresh the list.",
}


@dataclass(frozen=True)
class Browse:
    sift: Sift | None


@dataclass(frozen=True)
class Pick:
    key: Annotated[Key, re.compile(r"[a-f0-9]{64}\.[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Stored:
    id: str
    item: Annotated[str, Shown(width=16)]
    store: str
    when: str
    found: Annotated[str, Shown(label="Note")]
    size: Annotated[int, Shown(unit="B")]
    kind: str
    chip: str
    project: str
    version: str
    check: Offer | None
    erase: Offer | None


@dataclass(frozen=True)
class Files:
    note: Annotated[str, Shown(label="")]
    rows: Annotated[Paged[Stored], Shown(label="", empty="")]


@dataclass(frozen=True)
class Check:
    item: str
    status: Annotated[str, Shown(hidden=True)]
    message: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Gone:
    message: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    profile: str
    status: str
    reason: str


@dataclass(frozen=True)
class Coverage:
    verified: int
    total: int
    rows: Annotated[Paged[Definition], Shown(label="", empty="No shipped definitions.")]


def _clean(text):
    return redact(text, Known()).text


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Stamp(NamedTuple):
    device: int
    inode: int
    mode: int
    size: int
    modified: int
    changed: int


def _stamp(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return Stamp(info.st_dev, info.st_ino, info.st_mode, info.st_size,
                 info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class Entry:
    store: str
    name: str
    item: str
    when: str
    path: str
    key: str
    stamps: tuple[Stamp | None, ...]

    def current(self):
        return tuple(_stamp(p) for p in self.paths) == self.stamps

    @property
    def paths(self):
        return (self.path, self.path + ".meta") if self.store == "Backup" else (self.path,)

    def subject(self, *, final_digests=None):
        # Confirmation resolves subjects twice. Only reuse a digest on the same
        # request, never for the last check at the store's unlink.
        cache = vars(http_request._get_current_object()).setdefault("cc_file_digests", {})
        final = final_digests is not None
        facts = []
        for name, path, stamp in zip(("file", "record"), self.paths, self.stamps):
            if _stamp(path) != stamp:
                raise Refused("stale", CHANGED)
            if stamp is None:
                digest = "absent"
            elif not S_ISREG(stamp.mode):
                raise Refused("conflict", UNREADABLE)
            elif stamp.size > firmware_files.MOST_BYTES:
                digest = "large"
                if final:
                    final_digests[name] = _sha256_file(path)
            elif final:
                digest = _sha256_file(path)
            else:
                if (path, stamp) not in cache:
                    cache[path, stamp] = _sha256_file(path)
                digest = cache[path, stamp]
            facts.append((name, digest))
        if not self.current():
            raise Refused("stale", CHANGED)
        return Subject(self.store, self.key, tuple(facts))


def _identity(call, store, name):
    return _hash([call.document_id, store, name])


def _entry(call, store, row):
    name = row["name"]
    saved = store == "Backup"
    path = (backup if saved else firmware_files).path_of(name)
    if path is None:
        return None
    stamp = _stamp(path)
    if stamp is None:
        return None
    stamps = (stamp, _stamp(path + ".meta")) if saved else (stamp,)
    identity = _identity(call, store, name)
    key = identity + "." + _hash([identity, call.revision, row, stamps])
    if saved:
        taken = row["taken"]
        when = (f"{taken[:4]}-{taken[4:6]}-{taken[6:8]} {taken[9:11]}:{taken[11:13]}"
                if re.fullmatch(r"[0-9]{8}_[0-9]{6}", taken) else "Date unknown")
        item = "#" + identity[:9]
    else:
        item = _clean(name)
        when = datetime.fromtimestamp(row["arrived"], UTC).strftime("%Y-%m-%d %H:%M UTC")
    return Entry(store, name, item, when, path, key, stamps)


def _shown(entry, row, operator):
    saved = entry.store == "Backup"
    erase = delete if saved else remove
    found = _clean(row.get("found", ""))
    if saved:
        found = {True: "Capacity detected", False: "Estimated capacity. This copy may be incomplete.",
                 None: "Capacity detection unknown"}[row["size_detected"]]
    elif found == "a file that cannot be read":
        found = "Cannot read this file."
    return Stored(entry.key.split(".")[0], entry.item, "Backup" if saved else "Own",
                  entry.when, found, row["size"],
                  _clean(row.get("kind", "")), _clean(row["chip"]), _clean(row.get("project", "")),
                  _clean(row.get("version", "")), check.offer(key=entry.key) if saved else None,
                  erase.offer(key=entry.key) if operator else None)


@panel.query("firmware-files.files", label="Refresh files", menu=OWN, context=DOCUMENT, load="open")
def files(call, request: Browse) -> Files:
    operator = call.access.role == "operator"
    stores = [("Firmware", firmware_files, "No stored firmware files.")]
    if operator and call.access.capabilities["local"]:
        stores.insert(0, ("Backup", backup, "No saved backups."))
    notes, rows = [], []
    for store, source, empty in stores:
        try:
            records = source.known()
        except OSError:
            notes.append(f"Cannot list {store.lower()} files. Check storage and refresh.")
            continue
        if not records:
            notes.append(empty)
        if source is backup and any(row["size_detected"] is False for row in records):
            notes.append("Backups with estimated capacity may be incomplete.")
        for row in records:
            try:
                entry = _entry(call, store, row)
            except OSError:
                notes.append(UNREADABLE)
                continue
            if entry:
                rows.append(_shown(entry, row, operator))
    return Files(" ".join(notes), listed(rows, request.sift))


def _selected(call, request):
    saved = call.command["id"] != "firmware-files.remove"
    store, source = ("Backup", backup) if saved else ("Firmware", firmware_files)
    identity = request.key.split(".")[0]
    try:
        for row in source.known():
            if _identity(call, store, row["name"]) == identity:
                entry = _entry(call, store, row)
                if entry is None:
                    break
                if entry.key != request.key:
                    raise Refused("stale", CHANGED)
                return entry
    except OSError as error:
        raise Refused("conflict", UNREADABLE) from error
    if call.command["id"] == "firmware-files.check":
        raise Refused("missing", CHECKS["missing"])
    raise Refused("missing", f"{store} is already gone. Refresh the list.")


@panel.query("firmware-files.check", label="Check SHA-256", menu=BACKUPS, roles=("operator",),
             needs=LOCAL, context=DOCUMENT)
def check(call, request: Pick) -> Check:
    entry = _selected(call, request)
    status = backup.check(entry.name)
    return Check(entry.item, status, CHECKS[status])


def _subjects(call, request):
    try:
        return (_selected(call, request).subject(),)
    except OSError as error:
        raise Refused("conflict", UNREADABLE) from error


def _review(call, request):
    entry = _selected(call, request)
    warning = ("Delete the backup and its record from this computer. This cannot be undone."
               if entry.store == "Backup" else "Remove this local copy. This cannot be undone.")
    return f"{entry.item} ({entry.stamps[0].size} bytes, {entry.when})\n{warning}"


def _erase(call, request, source):
    entry = _selected(call, request)
    final_digests = {}

    def guard():
        if entry.subject(final_digests=final_digests).encode() not in call.subjects:
            raise Refused("stale", CHANGED)

    try:
        removed = source.delete(entry.name, guard=guard)
    except kept_files.NotDeleted as error:
        raise Refused("conflict", _clean(str(error).replace(entry.name, entry.item))) from error
    except OSError as error:
        raise Refused("conflict", UNREADABLE) from error
    if not removed:
        raise Refused("missing", f"{entry.item} is already gone. Refresh the list.")
    if final_digests:
        call.audit("workspace_file_removed", digest=_hash(final_digests))
    if source is backup:
        try:
            remains = _stamp(entry.path + ".meta") is not None
        except OSError:
            remains = True
        if remains:
            return Gone("File removed. Its record may remain.")
    return Gone(f"Removed {entry.item}.")


@panel.action("firmware-files.delete", ERASES, label="Delete", menu_path=(*BACKUPS, "Delete"),
              context=DOCUMENT, needs=LOCAL, subjects=_subjects, review=_review)
def delete(call, request: Pick) -> Gone:
    return _erase(call, request, backup)


@panel.action("firmware-files.remove", ERASES, label="Remove", menu_path=(*OWN, "Remove"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def remove(call, request: Pick) -> Gone:
    return _erase(call, request, firmware_files)


@panel.query("firmware-files.coverage", label="Check offline firmware coverage", menu=OWN,
             context=DOCUMENT)
def coverage(call, request: Browse) -> Coverage:
    rows = [Definition(profile=row["id"], **row) for row in firmware_coverage.offline_coverage()]
    return Coverage(sum(row.status == "Verified offline" for row in rows), len(rows),
                    listed(rows, request.sift))
