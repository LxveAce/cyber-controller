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

from src.core import (
    backup,
    downloads,
    firmware_coverage,
    firmware_file,
    firmware_files,
    flash_core,
    kept_builds,
    kept_files,
    releases,
)
from src.core.flash_core import _sha256_file
from src.core.redaction import Known, redact

from ..kit import staging
from ..kit.commands import (
    ERASES,
    SHARES,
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
)
from ..kit.listing import listed
from ..kit.web_context import STAGED

panel = Panel("firmware", "boardfiles", "Saved files", scope="firmware-files", above="wire-board-fit")
MENU = ("Tools", "Devices", "Firmware", "Files")
BACKUPS = (*MENU, "Board backups")
KEPT = (*MENU, "Kept downloads")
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
        return (self.path, self.path + ".meta") if self.store != "Firmware" else (self.path,)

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
    if store == "Download":
        path = os.path.join(downloads.folder(), name)
    else:
        path = (backup if saved else firmware_files).path_of(name)
    if path is None:
        return None
    stamp = _stamp(path)
    if stamp is None or not S_ISREG(stamp.mode):
        return None
    stamps = (stamp,) if store == "Firmware" else (stamp, _stamp(path + ".meta"))
    if store == "Download" and (not stamps[1] or not S_ISREG(stamps[1].mode)):
        return None
    identity = _identity(call, store, name)
    key = identity + "." + _hash([identity, call.revision, row, stamps])
    if saved:
        taken = row["taken"]
        when = (f"{taken[:4]}-{taken[4:6]}-{taken[6:8]} {taken[9:11]}:{taken[11:13]}"
                if re.fullmatch(r"[0-9]{8}_[0-9]{6}", taken) else "Date unknown")
        item = "#" + identity[:9]
    elif store == "Download":
        item, when = _clean(name), row["when"] or "Date unknown"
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
        if row["label"]:
            found = _clean(row["label"]) + " · " + found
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
    store, source = {
        "firmware-files.check": ("Backup", backup.known),
        "firmware-files.delete": ("Backup", backup.known),
        "firmware-files.remove": ("Firmware", firmware_files.known),
        "firmware-files.forget": ("Download", _downloads),
    }[call.command["id"]]
    identity = request.key.split(".")[0]
    try:
        for row in source():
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
    warning = {
        "Backup": "Delete the backup and its record from this computer. This cannot be undone.",
        "Firmware": "Remove this local copy. This cannot be undone.",
        "Download": "You may need to download it again before flashing.",
    }[entry.store]
    return f"{entry.item} ({entry.stamps[0].size} bytes, {entry.when})\n{warning}"


def _erase(call, request, discard):
    entry = _selected(call, request)
    final_digests = {}

    def guard():
        if entry.subject(final_digests=final_digests).encode() not in call.subjects:
            raise Refused("stale", CHANGED)

    try:
        removed = discard(entry.name, guard=guard)
    except kept_files.NotDeleted as error:
        raise Refused("conflict", _clean(str(error).replace(entry.name, entry.item))) from error
    except (OSError, downloads.Refused) as error:
        raise Refused("conflict", UNREADABLE) from error
    if not removed:
        raise Refused("missing", f"{entry.item} is already gone. Refresh the list.")
    if final_digests:
        call.audit("workspace_file_removed", digest=_hash(final_digests))
    if entry.store != "Firmware":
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
    return _erase(call, request, backup.delete)


@panel.action("firmware-files.remove", ERASES, label="Remove", menu_path=(*OWN, "Remove"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def remove(call, request: Pick) -> Gone:
    return _erase(call, request, firmware_files.delete)


@dataclass(frozen=True)
class PickFile:
    file: Annotated[FileRef, Limit(high=firmware_files.MOST_BYTES), Shown(label="Choose a firmware file")]


@dataclass(frozen=True)
class Preview:
    name: str
    size: Annotated[int, Shown(unit="B")]
    sha256: Annotated[str, Shown(label="SHA-256")]
    kind: str
    chip: str
    project: str
    version: str
    found: Annotated[str, Shown(label="")]
    keep: Offer


@dataclass(frozen=True)
class Keep:
    ref: Annotated[Key, re.compile(r"[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Saved:
    name: str
    size: Annotated[int, Shown(unit="B")]


def _picker(call):
    return staging.Owner(staging.session_id(), call.user, call.document_id,
                         "firmware-files.choose", "file", call.revision)


@panel.query("firmware-files.choose", label="Choose a firmware file", menu=OWN, roles=("operator",),
             context=DOCUMENT, needs=LOCAL, load="edit")
def choose(call, request: PickFile) -> Preview:
    try:
        with call.services.get(STAGED).borrow(_picker(call), request.file.key) as item:
            header = firmware_file.read(item.handle.read(firmware_file.HEAD))
            warning = "Headers cannot prove authenticity or board compatibility."
            found = f"Found {_clean(header.found).rstrip('.')}. " if header.found else ""
            return Preview(_clean(item.ref.name), item.ref.size, item.digest, _clean(header.kind),
                           _clean(header.chip) or "not stated", _clean(header.project) or "not stated",
                           _clean(header.version) or "not stated", found + warning, keep.offer(ref=item.ref.key))
    except OSError as error:
        raise Refused("conflict", staging.STORAGE) from error


def _copy_subject(item):
    return Subject("firmware", sha256((item.ref.key + item.digest).encode()).hexdigest())


def _copy_subjects(call, request):
    return (_copy_subject(call.services.get(STAGED).reviewed(_picker(call), request.ref)),)


def _copy_review(call, request):
    item = call.services.get(STAGED).reviewed(_picker(call), request.ref)
    return (f"Save {_clean(item.ref.name)} ({item.ref.size} bytes, SHA-256 {item.digest}) "
            "as a local firmware copy.")


@panel.action("firmware-files.keep", WRITES, label="Bring in file", menu_path=(*OWN, "Bring in file"), needs=LOCAL,
              context=DOCUMENT, subjects=_copy_subjects, review=_copy_review)
def keep(call, request: Keep) -> Saved:
    store = call.services.get(STAGED)
    try:
        with store.borrow(_picker(call), request.ref, claim=True) as item:
            if _copy_subject(item).encode() not in call.subjects:
                raise Refused("stale", staging.CHANGED)
            digest = sha256()
            left = item.ref.size

            def read(count):
                nonlocal left
                chunk = item.handle.read(count)
                digest.update(chunk)
                left -= len(chunk)
                if not chunk or (not left and digest.hexdigest() != item.digest):
                    raise Refused("stale", staging.CHANGED)
                store.verify(item)
                return chunk

            name = firmware_files.take(item.ref.name, item.ref.size, read)
            return Saved(_clean(name), item.ref.size)
    except (firmware_files.NotWritten, firmware_files.NotTaken, OSError) as error:
        raise Refused("missing", staging.STORAGE) from error


@panel.query("firmware-files.coverage", label="Check offline firmware coverage", menu=OWN,
             context=DOCUMENT)
def coverage(call, request: Browse) -> Coverage:
    rows = [Definition(profile=row["id"], **row) for row in firmware_coverage.offline_coverage()]
    return Coverage(sum(row.status == "Verified offline" for row in rows), len(rows),
                    listed(rows, request.sift))


@dataclass(frozen=True)
class Build:
    id: str
    name: str
    firmware: str
    release: str
    build: str
    chip: str
    size: Annotated[int, Shown(unit="B")]
    when: str
    forget: Annotated[Offer | None, Shown(label="Remove")]


@dataclass(frozen=True)
class Downloads:
    warning: Annotated[str, Shown(label="", tone="warning")]
    updates: Offer | None
    rows: Annotated[Paged[Build], Shown(label="Kept downloads", empty="")]
    note: Annotated[str, Shown(label="")] = "Offline flashing uses kept downloads."


@dataclass(frozen=True)
class Batch:
    key: Annotated[Key, re.compile(r"[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Release:
    firmware: str
    kept: list[str]
    said: str
    current: bool


@dataclass(frozen=True)
class Updates:
    current: int
    total: int
    results: Annotated[list[Release], Shown(empty="")]
    unknown: Annotated[list[str], Shown(label="", empty="")]


def _downloads():
    return kept_builds.inventory()["downloads"]


def _batch_key(call, rows, profiles):
    destinations = {}
    for name, profile in profiles.items():
        cfg = getattr(profile, "cfg", {})
        destinations[name] = (getattr(profile, "repo", None), cfg.get("resolver"),
                              cfg.get("resolver_params", {}))
    builds = sorted((row["name"], row["firmware"], row["release"]) for row in rows)
    return _hash([call.document_id, builds, destinations])


def _builds(call, rows):
    for row in rows:
        entry = _entry(call, "Download", row)
        if entry:
            yield entry, row


LIST_ERROR = "Cannot list downloads. Check storage and refresh."


@panel.query("firmware-files.downloads", label="Refresh downloads", menu=KEPT, context=DOCUMENT, load="open")
def inventory(call, request: Browse) -> Downloads:
    operator = call.access.role == "operator"
    try:
        data = kept_builds.inventory()
        builds = list(_builds(call, data["downloads"]))
    except OSError:
        return Downloads(LIST_ERROR, None, listed([], request.sift))
    warning = data.get("storage_warning", "")
    if not builds:
        warning = (warning + " No kept downloads.").strip()
    rows = [row for _, row in builds]
    offer = None
    if operator:
        offer = updates.offer(key=_batch_key(call, rows, kept_builds.profiles_for(rows)))
    shown = [Build(entry.key.split(".")[0], entry.item, _clean(row["firmware"]),
                   _clean(row["release"]), _clean(row["build"]), _clean(row["chip"]),
                   row["size"], entry.when, forget.offer(key=entry.key) if operator else None)
             for entry, row in builds]
    return Downloads(warning, offer, listed(shown, request.sift))


@panel.action("firmware-files.forget", ERASES, label="Remove", menu_path=(*KEPT, "Remove"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def forget(call, request: Pick) -> Gone:
    return _erase(call, request, flash_core.delete_download)


def _batch(call, request):
    try:
        rows = [row for _, row in _builds(call, _downloads())]
    except OSError as error:
        raise Refused("conflict", LIST_ERROR) from error
    profiles = kept_builds.profiles_for(rows)
    if _batch_key(call, rows, profiles) != request.key:
        raise Refused("stale", "Kept downloads changed. Refresh and review again.")
    return rows, profiles


def _update_subjects(call, request):
    _batch(call, request)
    return (Subject("updates", request.key),)


def _update_review(call, request):
    rows, _ = _batch(call, request)
    names = [f"{_clean(row['name'])} ({_clean(row['firmware']) or 'Firmware unknown.'})"
             for row in rows]
    return "\n".join([*names, "Ask GitHub for the latest release of each known firmware kept here. "
                      "This shares which releases you check."])


def _failure(why, firmware):
    if why.said or why.why in (releases.PROFILE, releases.NO_NETWORK):
        return "Release unknown. Check the connection and try again."
    return why.reason(firmware)


@panel.action("firmware-files.updates", SHARES, label="Check for updates",
              menu_path=(*MENU, "Firmware updates", "Check for updates"), context=DOCUMENT,
              subjects=_update_subjects, review=_update_review)
def updates(call, request: Batch) -> Updates:
    rows, profiles = _batch(call, request)
    answer = kept_builds.compare(rows, profiles=profiles, failure=_failure)
    results = [Release(_clean(row["firmware"]), list(map(_clean, row["kept"])),
                       _clean(row["said"]), row["current"]) for row in answer["firmwares"]]
    unknown = [f"{_clean(name)}. Firmware unknown." for name in answer["unknown"]]
    if not rows:
        unknown.append("No firmware kept.")
    return Updates(sum(result.current for result in results), len(results), results, unknown)
