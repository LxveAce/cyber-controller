"""Session manifests, append-only streams and checkpoint snapshots."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Collection, Generator, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from itertools import count, islice
from pathlib import Path, PureWindowsPath
from stat import S_ISREG
from threading import RLock
from typing import NamedTuple

from src.core import install, kept_files
from src.core.field import files, streams
from src.core.field.codec import Page, filename, integer, pattern
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.source import FileKind, SourceFile

from . import session_files

_BACKUP = re.compile(r"([a-z_]+)\.([1-9][0-9]*)\.bak", re.IGNORECASE | re.ASCII)
_PART = re.compile(r"part-([0-9]{5,})\.jsonl")
_session_id = pattern(r"[0-9]{8}-[0-9]{6}(?:-[0-9]+)?")


def _appendable() -> set[str]:
    return {entry.name for entry in streams.declared()
            if isinstance(entry, streams.Stream) and not entry.private}


def _recording_files() -> set[str]:
    names = {entry.name for entry in streams.declared() if isinstance(entry, streams.Stream)}
    return {"journal.json", *(f"{name}.jsonl" for name in names | streams.snapshots().keys())}


def _child(parent: Path, name: str) -> Path:
    path = parent / name
    if path.is_symlink() or path.is_junction():
        raise ValueError("unexpected link in session storage")
    return path


def _attachment(folder: Path, name: str) -> Path:
    filename(name)
    if name.endswith((" ", ".")) or any(c in name for c in '<>"|?*'):
        raise ValueError("invalid file name")
    if PureWindowsPath(name).is_reserved() or kept_files.is_device_name(name):
        raise ValueError("invalid file name")
    return _child(folder, name)


def listed_file(session: DriveSession, group: str, name: str) -> SourceFile | DrivePart:
    if session.state not in ("stopped", "incomplete"):
        raise ValueError("finish recording before opening a file")
    part = None
    if group == "parts":
        part = next((p for p in session.parts if p.filename == name), None)
        if not part or part.state == "active":
            raise FileNotFoundError("unknown session file")
        if part.kind == FileKind.CC_JSON or session.origin != "import":
            return part
    elif group != "originals":
        raise FileNotFoundError("unknown session file")
    file = next((source for source in session.files if source.name == name), None)
    if not file:
        raise FileNotFoundError("unknown session file")
    if part and (part.kind != file.kind or part.bytes != file.bytes
                 or not part.sha256 or part.sha256.lower() != file.sha256.lower()):
        raise session_files.SessionFileChanged(name)
    return file


def verified_part(part: DrivePart, data: bytes) -> bytes:
    if (len(data) != part.bytes or not part.sha256
            or sha256(data).hexdigest() != part.sha256.lower()):
        raise session_files.SessionFileChanged(part.filename)
    return data


def read_original(folder: Path, file: SourceFile, *, exact: bool = True) -> bytes:
    originals = _child(folder, "originals")
    path = _attachment(originals, file.name)
    if not exact:
        # The download asks for the current contents, even after a local edit.
        return path.read_bytes()
    try:
        if path.lstat().st_nlink != 1:
            raise session_files.SessionFileChanged(file.name)
    except FileNotFoundError:
        raise session_files.SessionFileMissing(file.name) from None
    return session_files.open_original(originals, file)


def _line(row: dict) -> str:
    if not isinstance(row, dict):
        raise ValueError("expected a row")
    return json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _torn_tail(path: Path) -> bool:
    if not path.exists() or not path.stat().st_size:
        return False
    with path.open("rb") as stream:
        stream.seek(-1, 2)
        return stream.read(1) != b"\n"


class Snapshot(NamedTuple):
    rows: list[tuple[str | tuple[str, str], dict]]
    damaged: int
    data: bytes


def _decode_line(line: bytes) -> dict | None:
    if not line.endswith(b"\n"):
        return None
    try:
        row = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) else None


def _read_page(path: Path, cursor: int, limit: int) -> Page:
    rows = []
    dropped = 0
    if not path.exists():
        return Page([], cursor, 0)
    with path.open("rb") as source:
        for line in islice(source, cursor, None):
            cursor += 1
            row = _decode_line(line)
            if row is None:
                dropped += 1
                continue
            rows.append(row)
            if len(rows) == limit:
                break
    return Page(rows, cursor, dropped)


def _scan(path: Path, needles: tuple[bytes, ...]) -> Generator[tuple[int, dict | None], None, int]:
    passed = 0
    try:
        source = path.open("rb")
    except FileNotFoundError:
        return passed
    with source:
        for passed, line in enumerate(source, 1):
            folded = line.upper()
            for needle in needles:
                if needle in folded:
                    yield passed - 1, _decode_line(line)
                    break
    return passed


class ManifestNotSaved(OSError):
    """The saved file is gone but the recording still names it."""


class SessionStore:
    def __init__(self, root: Path, *, app_version: str = ""):
        self.root = Path(root)
        self.app_version = app_version
        self._io = RLock()

    @property
    def _sessions(self) -> Path:
        return _child(self.root, "sessions")

    def folder(self, id: str) -> Path:
        return _child(self._sessions, _session_id(id))

    def session_dir(self, id: str) -> Path:
        folder = self.folder(id)
        if not _child(folder, "session.json").is_file():
            raise FileNotFoundError("unknown session")
        return folder

    def _waiting(self, stem, origin, name, now):
        return DriveSession.from_json(dict(
            id=stem, name=name, origin=origin, state="waiting", started_at=now,
            stopped_at=None, row_policy="representative", sources=[], counts={},
            parts=[], files=[], warnings=[], app_version=self.app_version,
        ))

    def hold(self, origin: str, name: str) -> DriveSession:
        now = time.time()
        stem = datetime.fromtimestamp(now, UTC).strftime("%Y%m%d-%H%M%S")
        session = self._waiting(stem, origin, name, now)
        sessions = self._sessions
        sessions.mkdir(parents=True, exist_ok=True)
        for suffix in count():
            folder = sessions / (f"{stem}-{suffix}" if suffix else stem)
            try:
                folder.mkdir()
            except FileExistsError:
                continue
            break
        session = replace(session, id=folder.name)
        (folder / "originals").mkdir()
        (folder / "exports").mkdir()
        return session

    def release(self, id: str) -> None:
        try:
            with self._io:
                folder = self.folder(id)
                for path in (_child(folder, "originals"), _child(folder, "exports"), folder):
                    path.rmdir()
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Could not release the drive folder.", exc_info=True)

    def create(self, origin: str, name: str) -> DriveSession:
        session = self.hold(origin, name)
        self.publish(session)
        return session

    def load(self, id: str) -> DriveSession:
        with self._io:
            data = (self.session_dir(id) / "session.json").read_bytes()
        session = DriveSession.from_json(json.loads(data))
        if session.id != id:
            raise ValueError("session id mismatch")
        return session

    def save(self, session: DriveSession) -> None:
        with self._io:
            self.session_dir(session.id)
            self.publish(session)

    def publish(self, session: DriveSession) -> None:
        session = DriveSession.from_json(session.to_json())
        data = _line(session.to_json()).encode()
        with self._io:
            files.atomic_write(_child(self.folder(session.id), "session.json"), data)

    @contextmanager
    def claim(self, id):
        # A manifest is replaced during saves. Lock a stable file outside the
        # recording instead, so even a crash before publication releases it.
        locks = _child(self.root, ".drive-locks")
        locks.mkdir(exist_ok=True)
        with _child(locks, _session_id(id)).open("a+b") as lock:
            held = kept_files._lock_once(lock.fileno())
            if held is None:
                raise OSError("Could not lock the recording.")
            if not held:
                raise ValueError("This drive is already in use.")
            yield

    @contextmanager
    def writer_locked(self) -> Iterator[None]:
        """Keep every write through this store out while a folder's last check and copy run."""
        with self._io:
            yield

    def recording_parts(self, id):
        for path in self.folder(id).iterdir():
            match = _PART.fullmatch(path.name)
            if match and not path.is_symlink() and path.is_file():
                yield integer(int(match[1])), path

    def _restore_manifest(self, id):
        folder = self.folder(id)
        recording = _recording_files()
        if not any(
            not p.is_symlink() and p.is_file() and p.stat().st_size
            for p in folder.iterdir() if p.name in recording or _PART.fullmatch(p.name)
        ):
            raise FileNotFoundError("no recording")
        started = datetime.strptime(id[:15], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
        session = self._waiting(id, "live", "", started.timestamp())
        path = _child(folder, "session.json")
        if path.is_file():
            damaged = _child(folder, "session.damaged.json")
            data = path.read_bytes()
            if not damaged.exists():
                files.atomic_write(damaged, data)
            elif damaged.read_bytes() != data:
                raise FileExistsError("Another damaged session file is already saved.")
        self.publish(session)
        return session

    def _load_for_recovery(self, id, recover=None):
        try:
            session = self.load(id)
        except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
            folder = self.folder(id)
            recording = _recording_files()
            if not folder.is_dir() or not any(
                p.name in recording or _PART.fullmatch(p.name) for p in folder.iterdir()
            ):
                raise
        else:
            if session.origin == "import" or session.state not in ("waiting", "running", "stopping"):
                return session
        # The owner may have stopped between the scan and taking the lock.
        with self.claim(id):
            try:
                session = self.load(id)
            except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
                session = self._restore_manifest(id)
            return recover(self, id) if recover else session

    def recover_interrupted(self, recover):
        self._list(lambda id: self._load_for_recovery(id, recover))

    def list(self) -> list[DriveSession]:
        return self._list(self.load)

    def catalogue(self) -> tuple[list[DriveSession], dict[str, str]]:
        unreadable = {}
        return self._list(self.load, unreadable), unreadable

    def _list(self, load, unreadable=None) -> list[DriveSession]:
        sessions = self._sessions
        if not sessions.is_dir():
            return []
        result = []
        for folder in sessions.iterdir():
            try:
                session = load(folder.name)
            except FileNotFoundError:
                continue
            except (ValueError, RecursionError):
                if unreadable is not None:
                    try:
                        self.session_dir(folder.name)
                    except (ValueError, FileNotFoundError):
                        continue
                    except OSError:
                        unreadable[folder.name] = "not opened now"
                    else:
                        unreadable[folder.name] = "damaged"
                continue
            except OSError:
                if unreadable is not None:
                    unreadable[folder.name] = "not opened now"
                logging.getLogger(__name__).warning(
                    "Could not open or save drive %s. Will try again at the next start.",
                    folder.name, exc_info=True)
                continue
            if session.origin != "import" or session.state == "stopped":
                result.append(session)
        return sorted(result, key=lambda s: s.started_at, reverse=True)

    def open_incomplete(self, *, restore_held=False) -> list[str]:
        sessions = self._list(self._load_for_recovery if restore_held else self.load)
        return [s.id for s in sessions if s.state in ("waiting", "running", "stopping")]

    def _stream(self, id: str, stream: str, allowed: Collection[str]) -> Path:
        if stream not in allowed:
            raise ValueError("invalid session stream")
        return _child(self.session_dir(id), f"{stream}.jsonl")

    def track_path(self, id: str) -> Path:
        """Resolve the append-only stream for a reader taking its own bounded prefix."""
        return self._stream(id, "track", _appendable())

    def append(self, id: str, stream: str, rows: list[dict]) -> int:
        lines = [_line(row) for row in rows]
        with self._io:
            path = self._stream(id, stream, _appendable())
            if not lines:
                return 0
            if _torn_tail(path):
                lines[0] = "\n" + lines[0]
            return files.append_lines(path, lines)

    def snapshot_data(self, id: str, stream: str) -> bytes:
        with self._io:
            path = self._stream(id, stream, streams.snapshots())
            try:
                return path.read_bytes()
            except FileNotFoundError:
                return b""

    def read_snapshot(self, id: str, stream: str) -> Snapshot:
        data = self.snapshot_data(id, stream)
        table = streams.snapshots()[stream]
        rows = []
        damaged = 0
        for line in BytesIO(data):
            row = _decode_line(line)
            if row is None:
                damaged += 1
                continue
            try:
                if table.record is not None:
                    table.record.from_json(row)
                key = table.key(row)
                if key is None:
                    raise ValueError("missing snapshot key")
                # A later save must also be able to write fields the reader ignores.
                _line(row).encode()
            except (ValueError, RecursionError):
                damaged += 1
                continue
            rows.append((key, row))
        return Snapshot(rows, damaged, data)

    def keep_snapshot(self, id: str, stream: str, data: bytes) -> None:
        with self._io:
            if stream == "journal":
                folder = self.session_dir(id)
            else:
                folder = self._stream(id, stream, streams.snapshots()).parent
            taken = set()
            for path in folder.iterdir():
                match = _BACKUP.fullmatch(path.name)
                if not match or match[1].lower() != stream:
                    continue
                taken.add(match[2])
                try:
                    if not path.is_symlink() and path.is_file() and path.read_bytes() == data:
                        return
                except OSError:
                    # An unreadable copy still owns its number.
                    continue
            number = next(n for n in count(1) if str(n) not in taken)
            files.atomic_write(folder / f"{stream}.{number}.bak", data)

    def kept_snapshots(self, id: str, *, newer_than: int | None = None) -> bool:
        with self._io:
            snapshots = streams.snapshots()
            for path in self.session_dir(id).iterdir():
                match = _BACKUP.fullmatch(path.name)
                if not match or match[1].lower() not in snapshots:
                    continue
                if not path.is_symlink() and path.is_file():
                    if newer_than is None or path.stat().st_mtime_ns > newer_than:
                        return True
            return False

    def write_snapshot(self, id: str, stream: str, rows: list[dict]) -> int:
        data = "".join(_line(row) + "\n" for row in rows).encode()
        with self._io:
            files.atomic_write(self._stream(id, stream, streams.snapshots()), data)
        return len(rows)

    def read(self, id: str, stream: str, cursor: int, limit: int) -> Page:
        integer(cursor)
        integer(limit, low=1)
        with self._io:
            path = self._stream(id, stream, _appendable() | streams.snapshots().keys())
            return _read_page(path, cursor, limit)

    def lines_with(self, id: str, stream: str, needles: Collection[bytes]
                   ) -> Generator[tuple[int, dict | None], None, int]:
        """Each line of a stream that holds one of *needles*, in small or capital letters: its place
        from 0 and its row, None where the line is no whole row. Returns the lines passed. For a drive that is no longer
        recording: it takes no lock, so a stop's last save never waits behind it."""
        needles = tuple(needle.upper() for needle in needles)
        if not needles or not all(needles):
            raise ValueError("expected text to look for")
        return _scan(self._stream(id, stream, _appendable()), needles)

    def add_original(self, id: str, name: str, data: bytes) -> SourceFile:
        with self._io:
            path = _attachment(_child(self.session_dir(id), "originals"), name)
            if path.exists():
                raise FileExistsError("original already stored")
            files.atomic_write(path, data)
        return SourceFile(
            name=name, kind=FileKind.UNKNOWN, sha256=sha256(data).hexdigest(),
            bytes=len(data), schema="", preamble={}, imported_at=time.time(),
            origin="upload", host_label="", rows_ok=0, rows_bad=0, notes=(),
        )

    def write_export(self, id: str, name: str, data: bytes) -> None:
        with self._io:
            path = _attachment(_child(self.session_dir(id), "exports"), name)
            files.atomic_write(path, data)

    def _saved_file(self, session: DriveSession, group: str, name: str) -> Path:
        if group == "parts" and any(part.filename == name and part.state != "active" for part in session.parts):
            return _attachment(self.session_dir(session.id), name)
        if group == "originals" and any(source.name == name for source in session.files):
            return _attachment(_child(self.session_dir(session.id), "originals"), name)
        raise FileNotFoundError("unknown session file")

    def read_file(self, id: str, group: str, name: str, *, exact=False) -> bytes:
        with self._io:
            return self._read_listed(self.load(id), group, name, exact)

    def _read_listed(self, session: DriveSession, group: str, name: str, exact: bool) -> bytes:
        item = listed_file(session, group, name)
        folder = self.session_dir(session.id)
        if isinstance(item, SourceFile):
            return read_original(folder, item, exact=exact or group == "parts")
        with _attachment(folder, name).open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Incomplete drive part.")
            # Recovery can read a shortened part without claiming an exact copy.
            if not exact:
                return stream.read()
            if info.st_size != item.bytes:
                raise session_files.SessionFileChanged(name)
            data = stream.read(item.bytes + 1)
        return verified_part(item, data)

    def part_rows(self, id: str, part: DrivePart) -> list[dict]:
        incomplete = "Incomplete drive part."
        if (part.kind != FileKind.CC_JSON or part.state != "complete"
                or part.filename != f"part-{part.index:05d}.jsonl"):
            raise ValueError(incomplete)
        data = self.read_file(id, "parts", part.filename)
        try:
            verified_part(part, data)
        except session_files.SessionFileChanged as error:
            raise ValueError(incomplete) from error
        rows = []
        for line in BytesIO(data):
            row = _decode_line(line)
            if row is None:
                raise ValueError(incomplete)
            rows.append(row)
        if len(rows) != part.rows:
            raise ValueError(incomplete)
        return rows

    def delete_file(self, id: str, group: str, name: str, *, confirm: bool = False) -> None:
        if confirm is not True:
            raise ValueError("file removal needs confirmation")
        with self._io:
            session = self.load(id)
            if session.state not in ("stopped", "incomplete"):
                raise ValueError("finish recording before removing a file")
            path = self._saved_file(session, group, name)
            if group == "parts":
                parts = tuple(part for part in session.parts if part.filename != name)
                updated = replace(session, parts=parts, next_part=session.next_index())
            else:
                updated = replace(session, files=tuple(source for source in session.files if source.name != name))
            try:
                files.remove_file(path, reason="confirmed removal of saved drive file")
            except FileNotFoundError:
                # A previous attempt may have removed the file before a failed save.
                pass
            try:
                self.save(updated)
            except OSError as error:
                raise ManifestNotSaved from error

    def delete(self, id: str, *, confirm: bool = False) -> None:
        if confirm is not True:
            raise ValueError("session removal needs confirmation")
        with self._io:
            folder = self.session_dir(id)
            reason = "confirmed session removal"
            # Leave the manifest visible until every other entry is gone, even on retry.
            with os.scandir(folder) as contents:
                entries = sorted(contents, key=lambda entry: entry.name)
            for entry in entries:
                child = folder / entry.name
                if entry.name == "session.json":
                    continue
                if child.is_junction():
                    child.rmdir()
                elif entry.is_dir(follow_symlinks=False):
                    files.remove_tree(child, reason=reason)
                else:
                    files.remove_file(child, reason=reason)
            files.remove_tree(folder, reason=reason)

    def cancel_all(self) -> None:
        pass

    def close(self) -> None:
        pass


def build(ctx) -> SessionStore:
    return SessionStore(install.drive_dir(), app_version=ctx.app_version)
