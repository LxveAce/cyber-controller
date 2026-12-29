"""Originals and reproducible exports kept beside a drive's rows."""

import hashlib
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from src.core import kept_files
from src.core.field import codec, files
from src.core.field.source import SourceFile, sha256_digest

UNLISTED = "A file here is not in this drive's records."
_TEMP = re.compile(r"\.cc-session-[0-9a-f]{64}\.part")
_BLOCK = 1024 * 1024


@dataclass(frozen=True)
class Published:
    size: int
    sha256: str


@dataclass(frozen=True)
class FolderLook:
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    unlisted: tuple[str, ...]


class SessionFileMissing(FileNotFoundError):
    def __init__(self, name: str):
        super().__init__(f"{name} is missing from this drive's folder. Its rows are not affected.")


class SessionFileChanged(OSError):
    def __init__(self, name: str):
        super().__init__(f"{name} has changed since it was imported and was not opened.")


class DerivedDiffers(OSError):
    pass


def _name(name: str) -> None:
    codec.filename(name)
    if (name.endswith((" ", ".")) or any(c in name for c in '<>"|?*')
            or kept_files.is_device_name(name)):
        raise ValueError("invalid file name")


def _group(folder: Path, *allowed: str) -> None:
    if folder.name not in allowed:
        raise ValueError("unexpected session folder")
    for path in (folder.parent, folder):
        if path.is_symlink() or path.is_junction():
            raise ValueError("unexpected link in session storage")


def _info(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _regular(info: os.stat_result | None) -> bool:
    return info is not None and stat.S_ISREG(info.st_mode)


def _measure(path: Path) -> Published:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as stream:
        while block := stream.read(_BLOCK):
            digest.update(block)
            size += len(block)
    return Published(size, digest.hexdigest())


def _discard(temp: Path) -> bool:
    if _TEMP.fullmatch(temp.name) and _regular(_info(temp)):
        temp.unlink()
        return True
    return False


@contextmanager
def _staged(folder: Path, data: bytes) -> Iterator[tuple[Path, Published]]:
    temp = folder / f".cc-session-{secrets.token_hex(32)}.part"
    if not _TEMP.fullmatch(temp.name):
        raise ValueError("invalid temporary name")
    # A collision belongs to another write and must stay outside cleanup.
    handle = open(temp, "xb", opener=lambda p, flags: os.open(p, flags, 0o600))
    try:
        with handle as stream:
            if stream.write(data) != len(data):
                raise OSError("incomplete file write")
            stream.flush()
            os.fsync(stream.fileno())
        if not _regular(_info(temp)):
            raise OSError("expected a temporary file")
        measured = _measure(temp)
        if measured != Published(len(data), hashlib.sha256(data).hexdigest()):
            raise OSError("file did not match after saving")
        yield temp, measured
    except BaseException:
        with suppress(OSError):
            _discard(temp)
        raise


def publish(folder: Path, name: str, data: bytes) -> Published:
    _name(name)
    _group(folder, "originals")
    final = folder / name
    with _staged(folder, data) as (temp, measured):
        try:
            files.promote(temp, final)
        except FileExistsError:
            info = _info(final)
            if not _regular(info) or info.st_size != measured.size or _measure(final) != measured:
                raise
            _discard(temp)
    files.sync_folder(folder)
    info = _info(final)
    if not _regular(info) or info.st_size != measured.size:
        raise OSError("original unavailable after saving")
    return measured


def restore(folder: Path, file: SourceFile, data: bytes) -> None:
    _name(file.name)
    if len(data) != file.bytes or hashlib.sha256(data).hexdigest() != file.sha256.lower():
        raise ValueError("file does not match this original")
    publish(folder, file.name, data)


def open_original(folder: Path, file: SourceFile) -> bytes:
    _name(file.name)
    _group(folder, "originals")
    path = folder / file.name
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size != file.bytes:
            raise SessionFileChanged(file.name)
        with open(path, "rb") as stream:
            data = stream.read(file.bytes + 1)
    except FileNotFoundError:
        raise SessionFileMissing(file.name) from None
    if len(data) != file.bytes or hashlib.sha256(data).hexdigest() != file.sha256.lower():
        raise SessionFileChanged(file.name)
    return data


def _export_exists(path: Path) -> bool:
    info = _info(path)
    if info is None:
        return False
    if not _regular(info):
        raise ValueError("expected an export file")
    return True


def derived(folder: Path, name: str, make: Callable[[], bytes], *,
            sha256: str | None = None) -> Path:
    _name(name)
    _group(folder, "exports")
    expected = None if sha256 is None else sha256_digest(sha256).lower()
    final = folder / name
    if _export_exists(final) and (expected is None or _measure(final).sha256 == expected):
        return final
    data = make()
    if expected is not None and hashlib.sha256(data).hexdigest() != expected:
        raise DerivedDiffers("The rebuilt file does not match the queued file.")
    with _staged(folder, data) as (temp, _):
        _export_exists(final)
        os.replace(temp, final)
    files.sync_folder(folder)
    return final


def look(folder: Path, listed: Sequence[SourceFile]) -> FolderLook:
    _group(folder, "originals")
    try:
        names = {path.name for path in folder.iterdir()}
    except FileNotFoundError:
        return FolderLook(tuple(file.name for file in listed), (), ())
    missing, changed = [], []
    for file in listed:
        try:
            _name(file.name)
        except ValueError:
            changed.append(file.name)
            continue
        info = _info(folder / file.name) if file.name in names else None
        if info is None:
            missing.append(file.name)
        elif not _regular(info) or info.st_size != file.bytes:
            changed.append(file.name)
    unlisted = tuple(sorted(
        name for name in names.difference(file.name for file in listed)
        if not _TEMP.fullmatch(name) and not kept_files.is_device_name(name)
        and _regular(_info(folder / name))
    ))
    return FolderLook(tuple(missing), tuple(changed), unlisted)


def tidy(folder: Path, listed: Sequence[SourceFile] = ()) -> int:
    _group(folder, "originals", "exports")
    if listed and folder.name == "exports":
        raise ValueError("exports cannot have listed originals")
    try:
        temps = [path for path in folder.iterdir() if _TEMP.fullmatch(path.name)]
    except FileNotFoundError:
        return 0
    missing: dict[int, list[SourceFile]] = {}
    for file in listed:
        try:
            _name(file.name)
        except ValueError:
            continue
        if _info(folder / file.name) is None:
            missing.setdefault(file.bytes, []).append(file)
    removed = 0
    for temp in temps:
        info = _info(temp)
        if not _regular(info):
            continue
        candidates = missing.get(info.st_size)
        if candidates:
            measured = _measure(temp)
            match = next((f for f in candidates if f.sha256.lower() == measured.sha256
                          and f.bytes == measured.size), None)
            if match is not None:
                try:
                    files.promote(temp, folder / match.name)
                except FileExistsError:
                    pass
                else:
                    files.sync_folder(folder)
                    candidates.remove(match)
                    continue
        if _discard(temp):
            removed += 1
    return removed
