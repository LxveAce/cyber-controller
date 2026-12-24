"""Session manifests, append-only streams and checkpoint snapshots."""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from itertools import count, islice
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from threading import RLock

from src.core import install
from src.core.field import files
from src.core.field.codec import Page, filename, integer, pattern
from src.core.field.drive import DriveSession
from src.core.field.source import FileKind, SourceFile


_APPEND = {"observations", "track", "mesh_packets", "alerts"}
_SNAPSHOTS = {"aircraft", "mesh_nodes"}
_session_id = pattern(r"[0-9]{8}-[0-9]{6}(?:-[0-9]+)?")


def _child(parent: Path, name: str) -> Path:
    path = parent / name
    if path.is_symlink() or path.is_junction():
        raise ValueError("unexpected link in session storage")
    return path


def _attachment(folder: Path, name: str) -> Path:
    filename(name)
    if name.endswith((" ", ".")) or any(c in name for c in '<>"|?*'):
        raise ValueError("invalid file name")
    if PureWindowsPath(name).is_reserved():
        raise ValueError("invalid file name")
    return _child(folder, name)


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


def _placed(line: bytes) -> bool:
    try:
        row = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    return isinstance(row, dict) and row.get("lat") is not None and row.get("rssi") is not None


def _read_page(path: Path, cursor: int, limit: int) -> Page:
    rows = []
    dropped = 0
    if not path.exists():
        return Page([], cursor, 0)
    with path.open("rb") as source:
        for line in islice(source, cursor, None):
            cursor += 1
            try:
                row = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                row = None
            if not line.endswith(b"\n") or not isinstance(row, dict):
                dropped += 1
                continue
            rows.append(row)
            if len(rows) == limit:
                break
    return Page(rows, cursor, dropped)


class SessionStore:
    def __init__(self, root: Path, *, app_version: str = ""):
        self.root = Path(root)
        self.app_version = app_version
        self._io = RLock()

    @property
    def _sessions(self) -> Path:
        return _child(self.root, "sessions")

    def session_dir(self, id: str) -> Path:
        folder = _child(self._sessions, _session_id(id))
        if not _child(folder, "session.json").is_file():
            raise FileNotFoundError("unknown session")
        return folder

    def create(self, origin: str, name: str) -> DriveSession:
        now = time.time()
        stem = datetime.fromtimestamp(now, UTC).strftime("%Y%m%d-%H%M%S")
        session = DriveSession.from_json(dict(
            id=stem, name=name, origin=origin, state="waiting", started_at=now,
            stopped_at=None, row_policy="representative", sources=[], counts={},
            parts=[], files=[], warnings=[], app_version=self.app_version,
        ))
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
        files.atomic_write(folder / "session.json", _line(session.to_json()).encode())
        return session

    def load(self, id: str) -> DriveSession:
        with self._io:
            data = (self.session_dir(id) / "session.json").read_bytes()
        session = DriveSession.from_json(json.loads(data))
        if session.id != id:
            raise ValueError("session id mismatch")
        return session

    def save(self, session: DriveSession) -> None:
        session = DriveSession.from_json(session.to_json())
        data = _line(session.to_json()).encode()
        with self._io:
            files.atomic_write(self.session_dir(session.id) / "session.json", data)

    def list(self) -> list[DriveSession]:
        sessions = self._sessions
        if not sessions.is_dir():
            return []
        result = []
        for folder in sessions.iterdir():
            try:
                session = self.load(folder.name)
            except (FileNotFoundError, ValueError, RecursionError):
                continue
            if session.origin != "import" or session.state == "stopped":
                result.append(session)
        return sorted(result, key=lambda s: s.started_at, reverse=True)

    def open_incomplete(self) -> list[str]:
        return [s.id for s in self.list() if s.state in ("waiting", "running", "stopping")]

    def _stream(self, id: str, stream: str, allowed: set[str]) -> Path:
        if stream not in allowed:
            raise ValueError("invalid session stream")
        return _child(self.session_dir(id), f"{stream}.jsonl")

    def append(self, id: str, stream: str, rows: list[dict]) -> int:
        lines = [_line(row) for row in rows]
        with self._io:
            path = self._stream(id, stream, _APPEND)
            if not lines:
                return 0
            if _torn_tail(path):
                lines[0] = "\n" + lines[0]
            return files.append_lines(path, lines)

    def write_snapshot(self, id: str, stream: str, rows: list[dict]) -> int:
        data = "".join(_line(row) + "\n" for row in rows).encode()
        with self._io:
            files.atomic_write(self._stream(id, stream, _SNAPSHOTS), data)
        return len(rows)

    def read(self, id: str, stream: str, cursor: int, limit: int) -> Page:
        integer(cursor)
        integer(limit, low=1)
        with self._io:
            path = self._stream(id, stream, _APPEND | _SNAPSHOTS)
            return _read_page(path, cursor, limit)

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

    def read_file(self, id: str, group: str, name: str) -> bytes:
        with self._io:
            session = self.load(id)
            if session.state not in ("stopped", "incomplete"):
                raise ValueError("finish recording before opening a file")
            return self._saved_file(session, group, name).read_bytes()

    def delete_file(self, id: str, group: str, name: str, *, confirm: bool = False) -> None:
        if confirm is not True:
            raise ValueError("file removal needs confirmation")
        with self._io:
            session = self.load(id)
            if session.state not in ("stopped", "incomplete"):
                raise ValueError("finish recording before removing a file")
            path = self._saved_file(session, group, name)
            if group == "parts":
                dropped = self._drop_part_rows(session, name)
                counts = dict(session.counts, rows=max(0, session.counts.get("rows", 0) - dropped))
                updated = replace(session, counts=counts,
                                  parts=tuple(part for part in session.parts if part.filename != name))
            else:
                updated = replace(session, files=tuple(source for source in session.files if source.name != name))
            files.remove_file(path, reason="confirmed removal of saved drive file")
            self.save(updated)

    def _drop_part_rows(self, session: DriveSession, name: str) -> int:
        """Remove a part's rows from the observation stream and return how many went.

        Every reader finds a part's rows by position: a recorder part holds the next
        ``rows`` lines after the parts before it, and a WiGLE part the next ``rows`` placed
        lines after the WiGLE parts before it.
        """
        removed = next(part for part in session.parts if part.filename == name)
        wigle = removed.kind == FileKind.WIGLE
        start = 0
        for part in session.parts:
            if part is removed:
                break
            if (part.kind == FileKind.WIGLE) == wigle:
                start += part.rows
        source = self._stream(session.id, "observations", _APPEND)
        if not removed.rows or not source.exists():
            return 0
        temp = NamedTemporaryFile(dir=source.parent, delete=False)
        dropped = position = 0
        try:
            with temp, source.open("rb") as lines:
                for line in lines:
                    counted = not wigle or _placed(line)
                    if counted and start <= position < start + removed.rows:
                        dropped += 1
                    else:
                        temp.write(line)
                    position += counted
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, source)
        except BaseException:
            Path(temp.name).unlink(missing_ok=True)
            raise
        return dropped

    def delete(self, id: str, *, confirm: bool = False) -> None:
        if confirm is not True:
            raise ValueError("session removal needs confirmation")
        with self._io:
            self.load(id)
            files.remove_tree(self.session_dir(id), reason="confirmed session removal")

    def cancel_all(self) -> None:
        pass

    def close(self) -> None:
        pass


def build(ctx) -> SessionStore:
    return SessionStore(install.drive_dir(), app_version=ctx.app_version)
