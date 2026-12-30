"""Inspect drive downloads without recovering, fetching or reading image bodies."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, NamedTuple

from src.core import downloads, kept_files, local_paths, os_catalog
from src.core.backends import sd_backend as sd
from src.core.firmware import drive_images, fetch
from src.core.firmware.fetch import Purpose
from src.core.firmware.outcome import Refused
from src.core.flash_core import valid_sha256
from src.core.storage import paths

_STALE = Refused("The kept image changed or is missing. Refresh kept images.", "stale")
_BUSY = Refused("A kept image is busy. Close programs using it and refresh kept images.", "busy")
_UNREADABLE = (OSError, ValueError, OverflowError, paths.RootOutside, paths.HomeUnknown)
_COMPANIONS = ("signature", "checksums", "checksums signature")


@dataclass(frozen=True)
class Image:
    ref: str
    source: str
    firmware: str
    release: str
    name: str
    size: int
    fetched: str
    sha256: str
    use: Literal["current", "older"]


@dataclass(frozen=True)
class Inventory:
    images: tuple[Image, ...]
    total_bytes: int
    skipped: int
    busy: int


@dataclass(frozen=True)
class Removed:
    record_left: bool
    folder_left: bool


@dataclass(frozen=True)
class _Root:
    name: str
    purpose: Purpose
    firmware: str = ""
    suffix: str = ""


class _File(NamedTuple):
    device: int
    inode: int
    size: int
    modified: int
    changed: int


@dataclass(frozen=True)
class _Copy:
    image: Image
    store: _Root
    path: Path
    root_id: tuple[int, int]
    folder_id: tuple[int, int]
    file_id: _File
    record_id: _File | None


def _plain(name: str) -> bool:
    return fetch._plain_name(name) and local_paths.is_local_filename(name)


def _info(path: Path, parent: int | None = None) -> os.stat_result:
    info = path.lstat() if parent is None else os.lstat(path.name, dir_fd=parent)
    if (not info.st_ino or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Not a plain cache entry.")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise ValueError("Not private.")
    return info


def _directory(path: Path, parent: int | None = None) -> tuple[int, int]:
    info = _info(path, parent)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Not a folder.")
    return info.st_dev, info.st_ino


def _file(path: Path, parent: int | None = None) -> _File:
    info = _info(path, parent)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Not a single file.")
    return _File(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _matches(store: _Root, name: str, record: downloads.Record) -> bool:
    if not _plain(record.build):
        return False
    if store.purpose is Purpose.PI:
        return (record.firmware in sd.PI_IMAGE_PROFILES and sd.image_name(record.build) == name
                and (valid_sha256(record.archive) if record.build != name else not record.archive))
    return (record.firmware == store.firmware and record.build == name and not record.archive
            and store.suffix in (".img", ".iso") and name.lower().endswith(store.suffix))


def _inspect(store: _Root, root: Path, child: Path, current: bool) -> _Copy | None:
    """Read one locked snapshot. A companion has a valid key but takes no row."""
    root_id = _directory(root)
    folder = child if current else root
    folder_id = _directory(folder) if current else root_id
    record = record_id = None
    if current:
        names = sorted(os.listdir(folder))
        if (len(names) != 2 or names[1] != names[0] + ".meta"
                or not all(_plain(name) for name in names) or names[0].lower().endswith(".part")):
            raise ValueError("Incomplete pair.")
        path, meta = (folder / name for name in names)
        file_id, record_id = _file(path), _file(meta)
        if record_id.size > 64 * 1024:
            raise ValueError("Oversize record.")
        record = downloads._read_record(str(path))
        if (not record or not (date := downloads.kept_on(record)) or not record.address
                or not valid_sha256(record.sha256) or record.size != file_id.size or record.size <= 0
                or _file(meta) != record_id or _file(path) != file_id
                or sorted(os.listdir(folder)) != names):
            raise ValueError("Missing or changed record.")
        if drive_images._key("drive image", store.purpose, record.address, record) != folder.name:
            if store.purpose is Purpose.OS and any(
                    drive_images._key(role, store.purpose, record.address, record) == folder.name
                    for role in _COMPANIONS):
                return None
            raise ValueError("Wrong download key.")
        if not _matches(store, path.name, record):
            raise ValueError("Wrong image.")
        firmware = record.firmware
    else:
        path = child
        file_id = _file(path)
        date = datetime.fromtimestamp(file_id.modified // 1_000_000_000)
        firmware = store.firmware if store.purpose is Purpose.OS else ""
    if _directory(root) != root_id or (current and _directory(folder) != folder_id):
        raise ValueError("The folder changed.")
    identity = [store.purpose.name, store.name, root_id, folder_id, path.name,
                record, file_id, record_id]
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    image = Image(hashlib.sha256(encoded).hexdigest(), store.purpose.name, firmware,
                  record.release if record else "", path.name, file_id.size,
                  date.isoformat(sep=" ", timespec="seconds"), record.sha256 if record else "",
                  "current" if current else "older")
    return _Copy(image, store, path, root_id, folder_id, file_id, record_id)


def _scan() -> tuple[list[_Copy], int, int]:
    copies = []
    skipped = busy = 0
    stores = [_Root("sd_images", Purpose.PI), _Root("tails_images", Purpose.TAILS, "tails", ".img")]
    try:
        stores.extend(_Root("os_" + item.id, Purpose.OS, item.id, "." + item.image_type.lower())
                      for item in os_catalog.load_catalog())
    except _UNREADABLE:
        skipped += 1
    for store in stores:
        try:
            found = sd.cache_dir_if_there(store.name)
            if found is None:
                continue
            root = Path(found)
            _directory(root)
            names = os.listdir(root)
        except _UNREADABLE:
            skipped += 1
            continue
        for name in names:
            lower = name.lower()
            if lower in (".recovery", "os_work") or lower.startswith("cc-sd-"):
                continue
            try:
                if not _plain(name) or lower.endswith(".part"):
                    raise ValueError("Unsafe or unfinished entry.")
                child = root / name
                current = stat.S_ISDIR(_info(child).st_mode)
                if current and not re.fullmatch("[0-9a-f]{32}", name):
                    raise ValueError("Unknown folder.")
                folder = child if current else root
                with drive_images._locked_folder(str(folder), name, False, wait=False):
                    copy = _inspect(store, root, child, current)
                if copy is not None:
                    copies.append(copy)
            except BlockingIOError:
                busy += 1
            except _UNREADABLE:
                skipped += 1
    return copies, skipped, busy


def inventory() -> Inventory:
    copies, skipped, busy = _scan()
    rows = sorted((copy.image for copy in copies), key=lambda image: image.ref)
    rows.sort(key=lambda image: image.fetched, reverse=True)
    return Inventory(tuple(rows), sum(row.size for row in rows), skipped, busy)


def _find(ref: str) -> _Copy | Refused:
    copies, _, busy = _scan()
    matches = [copy for copy in copies if copy.image.ref == ref]
    if len(matches) != 1:
        return _BUSY if busy and not matches else _STALE
    return matches[0]


def selected(ref: str) -> Image | Refused:
    found = _find(ref)
    return found if isinstance(found, Refused) else found.image


def _discard(path: Path, parent_id: tuple[int, int], expected: tuple[int, ...],
             *, folder: bool = False) -> None:
    """Bind the operation to the checked directory on POSIX and the file handle on Windows."""
    identity = _directory if folder else _file
    if os.name == "nt":
        import _winapi
        import ctypes

        if _directory(path.parent) != parent_id:
            raise ValueError("The parent changed.")
        delete, share_read, reparse, backup = 0x10000, 1, 0x200000, 0x2000000
        handle = _winapi.CreateFile(str(path), delete, share_read, 0, _winapi.OPEN_EXISTING,
                                    reparse | backup, 0)
        try:
            if _directory(path.parent) != parent_id or identity(path) != expected:
                raise ValueError("The entry changed.")
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            file_disposition_info, remove_file = 4, ctypes.c_ubyte(1)
            if not kernel.SetFileInformationByHandle(ctypes.c_void_p(handle), file_disposition_info,
                                                      ctypes.byref(remove_file), 1):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _winapi.CloseHandle(handle)
    else:
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent = os.fstat(fd)
            if ((parent.st_dev, parent.st_ino) != parent_id or _directory(path.parent) != parent_id
                    or identity(path, fd) != expected):
                raise ValueError("The entry changed.")
            if folder:
                os.rmdir(path.name, dir_fd=fd)
            else:
                os.unlink(path.name, dir_fd=fd)
        finally:
            os.close(fd)


def remove(reviewed: Image) -> Removed | Refused:
    found = _find(reviewed.ref)
    if isinstance(found, Refused):
        return found
    folder = found.path.parent
    current = found.record_id is not None
    root = folder.parent if current else folder
    child = folder if current else found.path
    try:
        with drive_images._locked_folder(str(folder), reviewed.name, False, wait=False):
            if (sd.cache_dir_if_there(found.store.name) != str(root) or found.image != reviewed
                    or _inspect(found.store, root, child, current) != found):
                return _STALE
            _discard(found.path, found.folder_id, found.file_id)
            if found.record_id is None:
                return Removed(False, False)
            with drive_images._guard:
                drive_images._published.pop(str(found.path), None)
            try:
                meta = found.path.with_name(found.path.name + ".meta")
                _discard(meta, found.folder_id, found.record_id)
            except _UNREADABLE:
                return Removed(True, True)
            try:
                _discard(folder, found.root_id, found.folder_id, folder=True)
            except _UNREADABLE:
                return Removed(False, True)
            return Removed(False, False)
    except BlockingIOError:
        return _BUSY
    except (FileNotFoundError, NotADirectoryError, ValueError, OverflowError,
            paths.RootOutside, paths.HomeUnknown):
        return _STALE
    except OSError as error:
        if getattr(error, "winerror", None) == kept_files.IN_USE:
            return _BUSY
        return Refused("Could not delete the file. Check its permissions and refresh.", "failed")
