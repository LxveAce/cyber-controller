"""Checked, standalone copies of the survey database under the drive owner's lock."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Literal

from src.security import win_acl

from . import files, survey_schema

if TYPE_CHECKING:
    from .surveydb import Opened, Survey

_DAY_NS = 86_400_000_000_000
_NAME = re.compile(r"survey-([0-9]{20})-([0-9]{20})\.db")
_PART = re.compile(r"[0-9a-f]{32}\.part(?:-journal|-wal|-shm)?")
_SPACE = "Survey backup skipped. Free space equal to twice the database size is required."
_CLOCK = "This computer's clock is earlier than the date of the last survey backup."
_DAMAGED = "An earlier survey backup could not be verified. It was left in place."
_CLEANUP = "The unfinished survey backup could not be safely removed."
_KEPT = "An older survey backup holds drives the database no longer has. It was kept."

# The store's owner lock excludes other processes, but two callers could share that lock.
_lock = Lock()


@dataclass(frozen=True)
class Backup:
    state: Literal["made", "empty", "recent", "read_only", "unprotected", "space", "failed"]
    latest_ns: int | None
    say: tuple[str, ...]


@dataclass(frozen=True)
class _Copy:
    path: Path
    info: os.stat_result
    when: int


def _identity(info: os.stat_result, *, directory: bool = False,
              expected: os.stat_result | None = None) -> os.stat_result:
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("Unexpected reparse point")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("Expected a single-link file")
    if expected is not None and not os.path.samestat(info, expected):
        raise OSError("Storage changed during backup")
    return info


def _protect(path: Path, info: os.stat_result, *, directory: bool = False) -> None:
    _identity(path.lstat(), directory=directory, expected=info)
    if os.name == "nt":
        if not win_acl.owner_only(path, is_dir=directory).applied:
            raise PermissionError
    else:
        mode = 0o700 if directory else 0o600
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            _identity(os.fstat(fd), directory=directory, expected=info)
            os.fchmod(fd, mode)
            protected = os.fstat(fd)
            if protected.st_uid != os.geteuid() or stat.S_IMODE(protected.st_mode) != mode:
                raise PermissionError
        finally:
            os.close(fd)
    _identity(path.lstat(), directory=directory, expected=info)


class _Folder:
    def __init__(self, root: Path):
        self.path = root.resolve(strict=True) / "survey" / "backups"
        self.unfinished: list[Path] = []
        self.parents = {p: _identity(p.lstat(), directory=True)
                        for p in reversed(self.path.parents)}
        try:
            self.parents[self.path] = _identity(self.path.lstat(), directory=True)
        except FileNotFoundError:
            # Empty and read-only stores need no backup directory.
            return

    def check(self) -> None:
        for path, info in self.parents.items():
            _identity(path.lstat(), directory=True, expected=info)

    def free_bytes(self) -> int:
        self.check()
        volume = self.path if self.path in self.parents else self.path.parent
        return shutil.disk_usage(volume).free

    def prepare(self) -> None:
        self.check()
        if self.path not in self.parents:
            self.path.mkdir(mode=0o700)
            self.parents[self.path] = _identity(self.path.lstat(), directory=True)
        _protect(self.path, self.parents[self.path], directory=True)
        self.check()

    def inventory(self, say: list[str]) -> tuple[int, list[_Copy]]:
        if self.path not in self.parents:
            return 0, []
        highest = 0
        known = []
        for path in sorted(self.path.iterdir(), key=lambda p: p.name):
            if _PART.fullmatch(path.name):
                self.unfinished.append(path)
                continue
            match = _NAME.fullmatch(path.name)
            if not match:
                continue
            highest = int(match[1])
            try:
                info = _read_header(path)
            except OSError:
                if _DAMAGED not in say:
                    say.append(_DAMAGED)
            else:
                known.append(_Copy(path, info, int(match[2])))
        self.check()
        return highest, known

    def clear_unfinished(self, say: list[str]) -> None:
        for path in self.unfinished:
            try:
                info = _identity(path.lstat())
                self.check()
                _identity(path.lstat(), expected=info)
                files.remove_file(path, reason="An interrupted survey backup left this file")
            except OSError:
                if _CLEANUP not in say:
                    say.append(_CLEANUP)


def _supported(application_id: int, version: int) -> bool:
    from .surveydb import SurveyUnavailable, _is_ours

    try:
        return version > 0 and _is_ours(application_id, version)
    except SurveyUnavailable:
        return False


def _read_header(path: Path, expected: os.stat_result | None = None) -> os.stat_result:
    info = _identity(path.lstat(), expected=expected)
    with path.open("rb", buffering=0) as file:
        _identity(os.fstat(file.fileno()), expected=info)
        header = file.read(100)
    _identity(path.lstat(), expected=info)
    if len(header) != 100 or not header.startswith(b"SQLite format 3\0"):
        raise OSError("Invalid database header")
    size = int.from_bytes(header[16:18])
    if size == 1:
        size = 65536
    if not 512 <= size <= 65536 or size & (size - 1) or info.st_size % size:
        raise OSError("Invalid database size")
    # SQLite's page count is current only when the two change counters agree.
    if header[24:28] == header[92:96] and int.from_bytes(header[28:32]) * size > info.st_size:
        raise OSError("Truncated database")
    if not _supported(int.from_bytes(header[68:72]), int.from_bytes(header[60:64])):
        raise OSError("Unsupported survey backup")
    return info


def _open(path: Path, mode: str) -> sqlite3.Connection:
    from .surveydb import _uri

    return sqlite3.connect(_uri(path, mode), uri=True, timeout=0.25, isolation_level=None)


def _require_version(db: sqlite3.Connection, expected: int) -> None:
    application = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not _supported(application, version) or version != expected:
        raise ValueError("Unexpected survey version")


def _empty(db: sqlite3.Connection) -> bool:
    return not any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                   for table in ("session", "removal", "import_receipt"))


def _check_journals(path: Path, *, standalone: bool = False) -> None:
    for suffix in ("-journal", "-wal", "-shm"):
        sibling = path.with_name(path.name + suffix)
        try:
            info = sibling.lstat()
        except FileNotFoundError:
            continue
        if standalone:
            raise OSError("Unexpected journal beside backup")
        _identity(info)


def _copy(source: sqlite3.Connection, part: Path, info: os.stat_result) -> None:
    retries = 0

    def progress(status: int, remaining: int, total: int) -> None:
        nonlocal retries
        if (status & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            retries += 1
            if retries > 8:
                raise sqlite3.OperationalError("Survey database is busy")

    _check_journals(part, standalone=True)
    with closing(_open(part, "rw")) as destination:
        _identity(part.lstat(), expected=info)
        source.backup(destination, pages=64, progress=progress, sleep=0.05)
        if destination.execute("PRAGMA journal_mode = DELETE").fetchone() != ("delete",):
            raise sqlite3.OperationalError("Could not finish the survey backup")


def _verify(part: Path, info: os.stat_result, version: int) -> None:
    _identity(part.lstat(), expected=info)
    _check_journals(part, standalone=True)
    with closing(_open(part, "ro")) as db:
        _require_version(db, version)
        if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise ValueError("The survey backup still needs a journal")
        if db.execute("PRAGMA quick_check").fetchmany(2) != [("ok",)]:
            raise ValueError("Survey backup did not pass its check")
    _check_journals(part, standalone=True)
    with part.open("r+b") as file:
        _identity(os.fstat(file.fileno()), expected=info)
        os.fsync(file.fileno())


def _drive_ids(place: _Folder, copy: _Copy, query: str) -> set[str] | None:
    try:
        place.check()
        _identity(copy.path.lstat(), expected=copy.info)
        _check_journals(copy.path, standalone=True)
        with closing(_open(copy.path, "ro&immutable=1")) as db:
            return {drive for drive, in db.execute(query)}
    except (OSError, sqlite3.Error):
        return None


def _prune(place: _Folder, known: list[_Copy], say: list[str]) -> None:
    if len(known) <= 3:
        return
    try:
        # Losing a newer copy during publication must not cost an older one too.
        for copy in reversed(known):
            place.check()
            _read_header(copy.path, copy.info)
    except OSError:
        if _DAMAGED not in say:
            say.append(_DAMAGED)
        return

    unreadable = None
    for i, copy in enumerate(known[:-3]):
        if copy is unreadable:
            continue
        following = known[i + 1]
        listed = _drive_ids(
            place, copy, "SELECT id FROM session WHERE origin <> 'import' OR state = 'stopped'")
        accounted = _drive_ids(
            place, following, "SELECT id FROM session UNION ALL SELECT session FROM removal")
        if listed is None or accounted is None:
            if _DAMAGED not in say:
                say.append(_DAMAGED)
            if accounted is None:
                unreadable = following
            continue
        if not listed.issubset(accounted):
            if _KEPT not in say:
                say.append(_KEPT)
            continue
        try:
            place.check()
            _identity(following.path.lstat(), expected=following.info)
            _identity(copy.path.lstat(), expected=copy.info)
            files.remove_file(copy.path, reason="The next backup accounts for these drives")
        except OSError:
            say.append("Survey backup made. Some older backups could not be removed safely.")
            return


def _discard(place: _Folder, part: Path, info: os.stat_result, say: list[str]) -> None:
    try:
        place.check()
        _identity(part.lstat(), expected=info)
        files.remove_file(part, reason="The survey backup did not finish")
        _check_journals(part, standalone=True)
    except OSError:
        say.append(_CLEANUP)


def at_start(store: Survey, *, now_ns: int) -> Backup:
    """Run once after recovery. The caller keeps rollback writers paused until this returns."""
    with _lock:
        return _backup(store.folder, now_ns, survey_schema.SCHEMA, store.opened)


def before_schema(folder: Path, *, version: int, now_ns: int) -> Backup:
    """Hold the private store's lock and pause writers through migration. Only made permits it."""
    with _lock:
        return _backup(folder, now_ns, version, None)


def _backup(folder: Path, now: int, version: int, opened: Opened | None) -> Backup:
    say: list[str] = []
    latest = None
    try:
        place = _Folder(folder)
        highest, known = place.inventory(say)
        if known:
            latest = known[-1].when
    except OSError:
        place = None
        say.append("The survey backup folder could not be read safely.")
    if opened is not None and opened.read_only:
        return Backup("read_only", latest, (*say, "Survey backup skipped. The store is read-only."))
    if opened is not None and not opened.private:
        say.append("Survey backup skipped. The drive folder could not be kept to your account.")
        return Backup("unprotected", latest, tuple(say))
    if place is None:
        return Backup("failed", latest, tuple(say))

    place.clear_unfinished(say)
    part_info = None
    failure = "The survey database could not be read or its version did not match."
    try:
        path = place.path.parent / "survey.db"
        original = _identity(path.lstat())
        _check_journals(path)
        with closing(_open(path, "ro")) as source:
            source.execute("PRAGMA query_only = ON")
            # Without a pinned read, a commit between steps can restart the copy.
            source.execute("BEGIN")
            _require_version(source, version)
            _identity(path.lstat(), expected=original)
            if opened is not None and _empty(source):
                if latest is not None:
                    say.append("The survey database is empty. An earlier survey backup exists.")
                return Backup("empty", latest, tuple(say))
            if latest is not None:
                if latest > now:
                    say.append(_CLOCK)
                elif opened is not None and now - latest <= _DAY_NS:
                    return Backup("recent", latest, tuple(say))

            pages = source.execute("PRAGMA page_count").fetchone()[0]
            size = source.execute("PRAGMA page_size").fetchone()[0]
            failure = "Survey backup failed. Free space could not be checked."
            if place.free_bytes() < 2 * pages * size:
                return Backup("space", latest, (*say, _SPACE))

            failure = "Survey backup failed. A private backup file could not be prepared."
            final = place.path / f"survey-{highest + 1:020d}-{now:020d}.db"
            if not _NAME.fullmatch(final.name):
                raise ValueError("Survey backup name out of range")
            place.prepare()
            part = place.path / f"{secrets.token_hex(16)}.part"
            fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            try:
                part_info = _identity(os.fstat(fd))
            except OSError:
                say.append(_CLEANUP)
                raise
            finally:
                os.close(fd)
            place.check()
            _protect(part, part_info)
            place.check()
            failure = "Survey backup failed. The database could not be copied."
            _copy(source, part, part_info)
            _identity(path.lstat(), expected=original)

        failure = "Survey backup failed. The new copy could not be verified or synced."
        place.check()
        _verify(part, part_info, version)
        failure = "The new survey backup could not be confirmed."
        place.check()
        _identity(path.lstat(), expected=original)
        _check_journals(final, standalone=True)
        _identity(part.lstat(), expected=part_info)
        files.promote(part, final)
        published = part_info
        part_info = None
        place.check()
        _identity(final.lstat(), expected=published)
        files.sync_folder(place.path)
        place.check()
        _read_header(final, published)
    except (OSError, ValueError, sqlite3.Error):
        say.append(failure)
        if part_info is not None:
            _discard(place, part, part_info, say)
        return Backup("failed", latest, tuple(say))
    known.append(_Copy(final, published, now))
    _prune(place, known, say)
    return Backup("made", now, tuple(say))
