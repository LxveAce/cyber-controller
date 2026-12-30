"""The survey database: every drive in one file, with one writer.

The store holds the one connection that writes and gives each reading thread its own. A caller
asks the questions below and never writes SQL.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import count, groupby, islice
from pathlib import Path
from threading import Lock, local
from typing import Literal
from urllib.parse import quote
from weakref import WeakSet

from src.core.field import streams, survey_rows, survey_schema
from src.core.field.codec import Page, Record, epoch, integer
from src.core.field.drive import DrivePart, DriveSession, DriveWarning
from src.core.field.lines import Line
from src.core.field.observation import Observation
from src.core.field.source import FileKind, SourceFile, SourceRef
from src.core.field.streams import OBSERVATIONS, Row, Stream, Table
from src.core.field.survey_rows import Batch, Columns, Flushed, ReadyRow
from src.security import file_lock, win_acl

log = logging.getLogger(__name__)

_SAY = {
    "missing_folder": "Drive storage is unavailable.",
    "library": "This build's database library ({version}) cannot hold recordings. "
               "Missing: {missing}.",
    "newer_schema": "This drive folder's database was made by a newer Cyber Controller. "
                    "Update the app to open it.",
    "not_a_survey": "The file survey.db in the drive folder is not this app's database. "
                    "It was not changed.",
    "damaged": "The drive folder's database is damaged and was not opened. It was not changed.",
}
_IN_USE = "Another Cyber Controller is using this drive folder."
_NO_LOCK = "This drive folder cannot be locked, so it can only be read."
_FOLDER_READ_ONLY = "The drive folder is read-only."
_SLOW = "This drive folder cannot use fast saving. Pages may pause while a drive records."
_NOT_PRIVATE = ("This drive folder could not be kept to your account. "
                "Other accounts on this computer may be able to read recordings.")

# What the lock call says where another holder has the file. Any other error is a folder that
# cannot be locked.
_HELD = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}

_SETTINGS = (
    "PRAGMA busy_timeout = 5000",
    "PRAGMA foreign_keys = ON",
    "PRAGMA synchronous = FULL",
    "PRAGMA fullfsync = ON",
    "PRAGMA secure_delete = ON",
)
_COLUMNS = ("id, name, origin, state, started_at, stopped_at, row_policy, app_version, manifest,"
            " next_part")

# The states of a drive that something is still recording. Only these have an open part.
_RECORDING = ("waiting", "running", "stopping")
_INTERRUPTED = "Recording interrupted. Some rows may be missing."
_INTERRUPTED_AFTER = ("Recording interrupted. The last save was at {time}."
                      " Anything heard after that is missing.")
_NOT_KEPT = "a row of the file cannot be kept"
_NOT_WHOLE = "a file of this import is not whole"
_CHUNK = 4096
_MOST_APPENDED = 4096
_MOST_ASKED = 50_000
_MOST_DIFFERENCES = 100
_LAST = 2**63 - 1


class SurveyUnavailable(Exception):
    """The database was not opened. ``say`` is the sentence a page shows."""

    def __init__(self, reason: str, **found: str):
        self.reason, self.say = reason, _SAY[reason].format(**found)
        super().__init__(self.say)


class SurveyReadOnly(Exception):
    """A change was asked of a store that opened for reading."""


@dataclass(frozen=True)
class Opened:
    """What opening found. ``read_only`` is empty where the store may write."""

    journal: Literal["wal", "rollback"]
    sqlite: str
    read_only: str
    private: bool
    say: tuple[str, ...]
    interrupted: tuple[str, ...] = ()


class _Reader:
    """One thread's connection. It closes with its thread, so a server that answers each request
    on a new thread keeps none behind."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.busy = Lock()
        connection.execute("PRAGMA query_only = ON")

    def __del__(self):
        self.connection.close()


def _code(exc: sqlite3.Error) -> int:
    return getattr(exc, "sqlite_errorcode", 0) & 0xFF


def _refuses_writes(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or exc.errno == errno.EROFS


@contextmanager
def _as_os_error() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:
        raise OSError(f"The survey database did not answer: {exc}") from exc


def _uri(path: Path, mode: str) -> str:
    # Path.as_uri puts a network share's host where SQLite accepts no host.
    text = path.absolute().as_posix()
    return f"file://{'' if text.startswith('/') else '/'}{quote(text, safe='/:')}?mode={mode}"


def _is_ours(application_id: int, version: int) -> bool:
    """Whether the two numbers are a survey's. Raises SurveyUnavailable for a newer one."""
    if application_id != survey_schema.APPLICATION_ID:
        return False
    if version > survey_schema.SCHEMA:
        raise SurveyUnavailable("newer_schema")
    return True


def _holds_schema(connection: sqlite3.Connection) -> bool:
    """Whether this is a survey database, False for one nobody has used. Raises
    SurveyUnavailable."""
    tables, application_id, version = (connection.execute(ask).fetchone()[0] for ask in (
        "SELECT count(*) FROM sqlite_master", "PRAGMA application_id", "PRAGMA user_version"))
    if _is_ours(application_id, version):
        return tables > 0
    if tables or application_id or version:
        raise SurveyUnavailable("not_a_survey")
    return False


def _connect(target: str) -> tuple[sqlite3.Connection, bool]:
    """A connection with the store's settings, and whether the schema is there."""
    connection = sqlite3.connect(target, uri=True, isolation_level=None, check_same_thread=False)
    # Text that is not UTF-8 is refused by whoever reads the drive it belongs to. SQLite would end
    # the whole question, and quote the text.
    connection.text_factory = lambda text: text.decode(errors="surrogateescape")
    try:
        for setting in _SETTINGS:
            connection.execute(setting)
        return connection, _holds_schema(connection)
    except BaseException as exc:
        connection.close()
        if isinstance(exc, sqlite3.Error):
            if _code(exc) == sqlite3.SQLITE_NOTADB:
                raise SurveyUnavailable("not_a_survey") from exc
            if _code(exc) == sqlite3.SQLITE_CORRUPT:
                raise SurveyUnavailable("damaged") from exc
        raise


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _manifest(drive: DriveSession) -> str:
    data = drive.to_json()
    return _json({key: data[key] for key in ("sources", "counts", "files", "warnings")})


def _drive(row: Sequence, parts: Sequence[dict]) -> DriveSession:
    if not all(survey_rows.is_text(value) for value in row if isinstance(value, str)):
        raise ValueError("the drive's text is not UTF-8")
    values = dict(zip(_COLUMNS.split(", "), row, strict=True))
    try:
        manifest = json.loads(values["manifest"])
    except RecursionError as exc:
        raise ValueError("the drive's manifest is nested too deeply") from exc
    if not isinstance(manifest, dict):
        raise ValueError("the drive's manifest is not an object")
    return DriveSession.from_json({**manifest, **values, "parts": parts})


def _load(connection: sqlite3.Connection, id: str) -> DriveSession:
    row = connection.execute(f"SELECT {_COLUMNS} FROM session WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise FileNotFoundError("unknown session")
    return _drive(row, _parts(connection, id).get(id, []))


def _parts(connection: sqlite3.Connection, id: str | None = None) -> dict[str, list[dict]]:
    """The parts of one drive, or of every drive, by index."""
    names = ["idx" if part.name == "index" else part.name for part in fields(DrivePart)]
    found: dict[str, list[dict]] = {}
    for drive, *values in connection.execute(
            f"SELECT s.id, {', '.join('p.' + name for name in names)}"
            " FROM part p JOIN session s ON s.n = p.session WHERE ? IS NULL OR s.id = ?"
            " ORDER BY p.session, p.idx", (id, id)):
        part = dict(zip((part.name for part in fields(DrivePart)), values, strict=True))
        found.setdefault(drive, []).append(part)
    return found


def _number_of(connection: sqlite3.Connection, id: str) -> int:
    row = connection.execute("SELECT n FROM session WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise FileNotFoundError("unknown session")
    return row[0]


def _keep_private(folder: Path) -> bool:
    if os.name == "nt":
        return win_acl.owner_only(folder, is_dir=True).applied
    try:
        if folder.stat().st_mode & 0o077:
            folder.chmod(0o700)
        # Some drives take the call and keep no mode.
        return not folder.stat().st_mode & 0o077
    except OSError:
        log.warning("The survey folder could not be kept to this account.", exc_info=True)
        return False


def open_survey(folder: Path, *, app_version: str) -> Survey:
    """Open the drive folder's database, making it on first use. The folder itself is never made.

    Raises SurveyUnavailable, or OSError where the disk refuses.
    """
    proof = survey_schema.prove()
    if proof.missing:
        raise SurveyUnavailable("library", version=proof.version, missing=", ".join(proof.missing))
    folder = Path(folder)
    if not folder.is_dir():
        raise SurveyUnavailable("missing_folder")
    survey = folder / "survey"
    read_only, private, lock = "", False, None
    try:
        survey.mkdir(mode=0o700, exist_ok=True)
    except FileNotFoundError as exc:
        raise SurveyUnavailable("missing_folder") from exc
    except OSError as exc:
        if not _refuses_writes(exc):
            raise
        read_only = _FOLDER_READ_ONLY
    else:
        private = _keep_private(survey)
        try:
            lock = file_lock.hold(survey / "owner.lock")
        except FileNotFoundError as exc:
            raise SurveyUnavailable("missing_folder") from exc
        except OSError as exc:
            if exc.filename is None:
                read_only = _IN_USE if exc.errno in _HELD else _NO_LOCK
            elif _refuses_writes(exc):
                read_only = _FOLDER_READ_ONLY
            else:
                raise
    store = Survey(folder, app_version, lock)
    try:
        journal, read_only = store._start(read_only)
        interrupted = () if read_only else store._close_interrupted()
    except BaseException:
        store.close()
        raise
    say = []
    if journal != "wal" and not read_only:
        say.append(_SLOW)
    if not private:
        say.append(_NOT_PRIVATE)
    store.opened = Opened("wal" if journal == "wal" else "rollback", proof.version, read_only,
                          private, tuple(say), interrupted)
    return store


_PLACED = "at, layer, lat, lon, my, cell"
_REPLACED = ", ".join(f"{name} = excluded.{name}"
                      for name in f"rank, {_PLACED}, body, heard".split(", "))


def _file_part(index: int, file: SourceFile, rows: int, state: str) -> DrivePart:
    return DrivePart(index, file.name, file.kind, rows, file.bytes, file.sha256, state,
                     file.imported_at)


class _Drive:
    """One drive inside a write the caller has open."""

    def __init__(self, connection: sqlite3.Connection, id: str):
        self.n = _number_of(connection, id)
        self._connection = connection
        self._streams = dict(connection.execute("SELECT name, n FROM stream"))

    def remove(self, id: str, *, at: float, files_left: Sequence[str] = ()) -> int:
        connection = self._connection
        rows, = connection.execute(
            "SELECT count(*) FROM event WHERE session = ?", (self.n,)).fetchone()
        removal = connection.execute(
            "INSERT INTO removal (session, part, kind, rows, at, open, files_left)"
            " VALUES (?, NULL, 'removed', ?, ?, 1, ?)", (id, rows, at, _json(list(files_left))))
        # The event trigger needs both the open removal and the session that names it.
        for table in ("state", "candidate", "event", "damaged_line", "head", "part"):
            connection.execute(f"DELETE FROM {table} WHERE session = ?", (self.n,))
        connection.execute("DELETE FROM session WHERE n = ?", (self.n,))
        connection.execute("UPDATE removal SET open = 0 WHERE id = ?", (removal.lastrowid,))
        return rows

    def drop_import(self, id: str) -> int:
        kept = _load(self._connection, id)
        if (kept.origin, kept.state) != ("import", "waiting"):
            raise ValueError("only an import that has not finished is given up")
        files = [f"originals/{file.name}" for file in kept.files]
        return self.remove(id, at=time.time(), files_left=files)

    def _stream(self, entry: Stream | Table) -> int:
        if entry.name not in self._streams:
            shape = "event" if isinstance(entry, Stream) else "state"
            self._streams[entry.name] = self._connection.execute(
                "INSERT INTO stream (name, shape) VALUES (?, ?)", (entry.name, shape)).lastrowid
        return self._streams[entry.name]

    def _head(self, stream: int) -> int:
        return self._connection.execute(
            "SELECT coalesce(max(last_ord), 0) FROM head WHERE session = ? AND stream = ?",
            (self.n, stream)).fetchone()[0]

    def _keep_head(self, stream: int, last: int) -> None:
        self._connection.execute(
            "INSERT INTO head (session, stream, last_ord) VALUES (?, ?, ?)"
            " ON CONFLICT (session, stream) DO UPDATE SET last_ord = excluded.last_ord",
            (self.n, stream, last))

    def settle(self, entry: Stream, rows: Sequence[ReadyRow], part: int | None = None) -> int:
        """Keep the rows for good, each under the next number of its stream. Gives how many were
        too long with that number, which none of them takes."""
        if not rows:
            return 0
        stream = self._stream(entry)
        first, given = self._head(stream) + 1, len(rows)
        fitting: list[ReadyRow] = []
        for row in rows:
            if row.fits(first + len(fitting)):
                fitting.append(row)
        rows = fitting
        self._connection.executemany(
            f"INSERT INTO event (session, stream, ord, part, key, {_PLACED}, body, heard)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ((self.n, stream, number, part, *row.columns, row.line(number), row.heard)
             for number, row in enumerate(rows, first)))
        self._keep_head(stream, first + len(rows) - 1)
        latest: dict[Table, list] = {}
        for number, row in enumerate(rows, first):
            for table, columns in row.latest:
                columns = columns._replace(key=columns.key or str(number))
                latest.setdefault(table, []).append((columns, None, self._connection.execute(
                    "SELECT id FROM event WHERE session = ? AND stream = ? AND ord = ?",
                    (self.n, stream, number)).fetchone()[0]))
        for table, last in latest.items():
            self.put(table, last)
        return given - len(rows)

    def put(self, table: Table, rows: Sequence[tuple[Columns, str | None, int | None]]) -> None:
        """Put each row, a line of its own or the kept row it points at, in its key's place."""
        if not rows:
            return
        stream = self._stream(table)
        first = last = self._head(stream)
        for columns, body, ref in rows:
            values = (*columns[1:], body, ref, self.n, stream, columns.key)
            if not self._connection.execute(
                    f"UPDATE state SET ({_PLACED}, body, ref) = (?, ?, ?, ?, ?, ?, ?, ?)"
                    " WHERE session = ? AND stream = ? AND key = ?", values).rowcount:
                last += 1
                self._connection.execute(
                    f"INSERT INTO state ({_PLACED}, body, ref, session, stream, key, pos)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (*values, last))
        if last != first:
            self._keep_head(stream, last)

    def drop(self, table: Table, keys: Sequence[str]) -> None:
        self._connection.executemany(
            "DELETE FROM state WHERE session = ? AND stream = ? AND key = ?",
            [(self.n, self._stream(table), key) for key in keys])

    def open_parts(self) -> dict[int, str]:
        """The kind of each open part by its index."""
        return dict(self._connection.execute(
            "SELECT idx, kind FROM part WHERE session = ? AND state = 'active' ORDER BY idx",
            (self.n,)))

    def write_part(self, ready: survey_rows.ReadyPart, ended: bool) -> int:
        """Write a part of this drive, and close it where the save does or the drive has ended.
        Gives how many of its rows were not kept."""
        part, open = ready.part, self.open_parts()
        if part.index not in open:
            self._open_part(part, open)
        entry = survey_rows.selecting()
        held = (self.n, self._stream(entry), part.index)
        lost = self.settle(entry, ready.rows, part.index)
        self._connection.executemany(
            "DELETE FROM candidate WHERE session = ? AND stream = ? AND part = ? AND key = ?"
            " AND slot = ?", [(*held, key, slot) for key, slot in ready.gone])
        if closes := part.closes or ("complete" if ended else None):
            return lost + self.close_part(part.index, closes, ready.choices)
        choices = [one for one in ready.choices if one[1].can_wait()]
        self._connection.executemany(
            f"INSERT INTO candidate (session, stream, part, key, slot, rank, {_PLACED}, body,"
            " heard) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            f" ON CONFLICT (session, stream, part, key, slot) DO UPDATE SET {_REPLACED}",
            ((*held, choice.key, choice.slot, survey_rows.rank_of(row.given),
              *row.columns[1:], survey_rows.choice_line(row), row.heard)
             for choice, row in choices))
        self._connection.execute(
            "UPDATE part SET (rows, bytes) = (SELECT count(*), coalesce(sum(size), 0) FROM ("
            "SELECT length(CAST(body AS BLOB)) + 1 AS size FROM event"
            " WHERE session = ?1 AND stream = ?2 AND part = ?3 UNION ALL"
            " SELECT length(CAST(body AS BLOB)) + 1 FROM candidate"
            " WHERE session = ?1 AND stream = ?2 AND part = ?3))"
            " WHERE session = ?1 AND idx = ?3", held)
        return lost + len(ready.choices) - len(choices)

    def _open_part(self, part: survey_rows.PartWrite, open: dict[int, str]) -> None:
        next_part, = self._connection.execute(
            "SELECT next_part FROM session WHERE n = ?", (self.n,)).fetchone()
        if open or part.index != next_part:
            raise ValueError("a part is the open one, or the next once that has closed")
        if part.created_at is None:
            raise ValueError("a new part needs the time it was made")
        self._add_part(DrivePart(part.index, f"part-{part.index:05d}.jsonl", FileKind.CC_JSON,
                                 0, 0, None, "active", part.created_at))

    def _add_part(self, part: DrivePart) -> None:
        self._connection.execute(
            "INSERT INTO part (session, idx, filename, kind, rows, bytes, sha256, state,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.n, *part.to_json().values()))
        self._connection.execute("UPDATE session SET next_part = ? WHERE n = ?",
                                 (part.index + 1, self.n))

    def refuse_rows_beside_files(self) -> None:
        """The last number given says how many rows of an import's files are kept, so a row from
        elsewhere would hide one that was never sent."""
        kind = self._connection.execute(
            "SELECT origin, row_policy FROM session WHERE n = ?", (self.n,)).fetchone()
        if kind == ("import", "full"):
            raise ValueError("an import takes observations only from its files")

    def import_rows(self, drive: DriveSession, name: str, offset: int,
                    rows: Sequence[tuple[bool, ReadyRow]]) -> None:
        """Keep the next rows of an attached WiGLE file. Each comes with whether it is placed, and
        only a placed one belongs to the file's part."""
        if (drive.origin, drive.state, drive.row_policy) != ("import", "waiting", "full"):
            raise ValueError("a file's rows go into a waiting import that keeps every row")
        files = [file for file in drive.files if file.kind == FileKind.WIGLE]
        index = next((n for n, file in enumerate(files, 1) if file.name == name), None)
        if index is None:
            raise ValueError("no WiGLE file of that name is attached")
        file = files[index - 1]
        part = _file_part(index, file, 0, "active")
        kept = [replace(one, rows=0) for one in drive.parts if one.state == "active"]
        if kept != ([part] if offset else []) or not offset and index != drive.next_part:
            raise ValueError("a file's rows follow those of the file before it")
        before = sum(file.rows_ok for file in files[:index - 1]) + offset
        if self._head(self._stream(OBSERVATIONS)) != before:
            raise ValueError("rows are missing before these, or these are kept already")
        end = offset + len(rows)
        if end > file.rows_ok or not rows and file.rows_ok:
            raise ValueError("the file has another number of rows")
        if not offset:
            self._add_part(part)
        for is_placed, run in groupby(rows, key=lambda row: row[0]):
            if self.settle(OBSERVATIONS, [row for _, row in run], index if is_placed else None):
                raise ValueError(_NOT_KEPT)
        self._connection.execute(
            "UPDATE part SET rows = rows + ?, state = ? WHERE session = ? AND idx = ?",
            (sum(is_placed for is_placed, _ in rows),
             "complete" if end == file.rows_ok else "active", self.n, index))

    def require_whole_import(self, id: str) -> None:
        kept = _load(self._connection, id)
        if (kept.origin, kept.state, kept.row_policy) != ("import", "waiting", "full"):
            return
        files = [file for file in kept.files if file.kind == FileKind.WIGLE]
        if len(kept.parts) != len(files):
            raise ValueError(_NOT_WHOLE)
        for index, (part, file) in enumerate(zip(kept.parts, files, strict=True), 1):
            if part != _file_part(index, file, part.rows, "complete"):
                raise ValueError(_NOT_WHOLE)

    def close_part(self, index: int, state: str,
                   choices: Sequence[tuple[survey_rows.Choice, ReadyRow]] = ()) -> int:
        """Keep the part's choices for good, in the order they were heard, and count it. A choice
        made in this save with no room for its number leaves its slot as it was. Gives how many
        were not kept."""
        entry = survey_rows.selecting()
        held = (self.n, self._stream(entry), index)
        made = [(choice.key, choice.slot, row.columns.at, survey_rows.rank_of(row.given), row)
                for choice, row in choices]
        slots: dict[tuple[str, int], list] = {}
        for key, slot, at, rank, row in [
                (*order, survey_rows.sealed(entry, body, heard))
                for *order, body, heard in self._connection.execute(
                    "SELECT key, slot, at, rank, CAST(body AS BLOB), heard FROM candidate"
                    " WHERE session = ? AND stream = ? AND part = ?", held)] + made:
            # The database holds no number past 64 bits, and the line has it whole.
            arrival = row.given if type(row.given) is int else rank
            slots.setdefault((key, slot), []).append(((at, arrival, key, slot), row))
        first, lost, again = self._head(held[1]) + 1, 0, True
        while again:
            again, rows = False, []
            for kept in sorted(filter(None, slots.values()), key=lambda kept: kept[-1][0]):
                if kept[-1][1].fits(first + len(rows)):
                    rows.append(kept[-1][1])
                    continue
                kept.pop()
                lost += 1
                # What the slot held before has a place of its own in the order.
                if again := bool(kept):
                    break
        self.settle(entry, rows, index)
        self._connection.execute(
            "DELETE FROM candidate WHERE session = ? AND stream = ? AND part = ?", held)
        self._connection.execute(
            "UPDATE part SET state = ?, rows = ?, bytes = ?, sha256 = ?"
            " WHERE session = ? AND idx = ?",
            (state, *_measured(self._connection, *held), self.n, index))
        return lost

    def has_ended(self) -> bool:
        state, = self._connection.execute(
            "SELECT state FROM session WHERE n = ?", (self.n,)).fetchone()
        return state not in _RECORDING

    def close_unless_recording(self) -> None:
        """A drive that has ended keeps no choice that could still be replaced."""
        if self.has_ended():
            for index in self.open_parts():
                self.close_part(index, "complete")

    def change(self, id: str, **values) -> None:
        """Set the drive's columns, and in its manifest only what is given of it. The rest of the
        manifest may have changed since the caller last read it."""
        drive = _load(self._connection, id)
        text, = self._connection.execute(
            "SELECT manifest FROM session WHERE n = ?", (self.n,)).fetchone()
        known = {name: value for name, value in values.items()
                 if name not in ("saved_at", "last_batch")}
        data = DriveSession.from_json(replace(drive, **known).to_json()).to_json()
        given = {name: data[name] for name in ("counts", "warnings") if name in values}
        columns = {name: value for name, value in values.items() if name not in given}
        columns["manifest"] = _json({**json.loads(text), **given})
        self._connection.execute(
            f"UPDATE session SET {''.join(f'{name} = ?, ' for name in columns)}"
            "revision = revision + 1 WHERE n = ?", (*columns.values(), self.n))


def _measured(connection: sqlite3.Connection, session: int, stream: int,
              part: int) -> tuple[int, int, str]:
    """A part's rows, bytes and digest, as a file of its lines would have them."""
    rows = size = 0
    digest = sha256()
    for body, in connection.execute(
            "SELECT CAST(body AS BLOB) FROM event WHERE session = ? AND stream = ? AND part = ?"
            " ORDER BY ord", (session, stream, part)):
        rows, size = rows + 1, size + len(body) + 1
        digest.update(body + b"\n")
    return rows, size, digest.hexdigest()


def _kept_lines(connection: sqlite3.Connection, source: Stream | Table, session: int, stream: int,
                after: int, last: int, limit: int, part: int | None = None) -> sqlite3.Cursor:
    """Number, line, heard, damaged bytes and whether those ended, in order. A held part's rows
    are left out, and they are not damage."""
    if isinstance(source, Table):
        row = ("SELECT k.pos AS number, CAST(coalesce(k.body, e.body) AS BLOB),"
               " CAST(e.heard AS BLOB), NULL, 1 FROM state k LEFT JOIN event e ON e.id = k.ref"
               " WHERE k.session = ?1 AND k.stream = ?2 AND k.pos > ?3 AND k.pos <= ?4")
    else:
        row = ("SELECT e.ord AS number, CAST(e.body AS BLOB), CAST(e.heard AS BLOB), NULL, 1"
               " FROM event e"
               " WHERE e.session = ?1 AND e.stream = ?2 AND e.ord > ?3 AND e.ord <= ?4")
        if part is not None:
            row += " AND e.part = ?6"
    row += (" AND NOT EXISTS (SELECT 1 FROM part p"
            " WHERE p.session = e.session AND p.idx = e.part AND p.held = 1)")
    if part is None:
        row += (" UNION ALL SELECT ord, NULL, NULL, raw, ended FROM damaged_line"
                " WHERE session = ?1 AND stream = ?2 AND ord > ?3 AND ord <= ?4")
    values = (session, stream, after, last, limit)
    return connection.execute(f"{row} ORDER BY number LIMIT ?5",
                              values if part is None else (*values, part))


def _line(number: int, body: bytes, _heard: str, raw: bytes | None, ended: int) -> Line:
    try:
        return Line(number, body.decode()) if raw is None else Line(number, None, raw, ended == 1)
    except UnicodeDecodeError:
        return Line(number, None, body)


def _place(connection: sqlite3.Connection, id: str, source: Stream | Table) -> tuple[int, int, int]:
    """The drive, the stream and the last number given in it. A stream nothing was written to
    has the number 0, which no row has."""
    if source not in streams.declared():
        raise ValueError("not a declared stream or table")
    session = _number_of(connection, id)
    row = connection.execute(
        "SELECT s.n, coalesce(h.last_ord, 0) FROM stream s"
        " LEFT JOIN head h ON h.stream = s.n AND h.session = ? WHERE s.name = ?",
        (session, source.name)).fetchone()
    return session, *(row or (0, 0))


def _differing(where: str, want: Columns, kept: Sequence) -> Iterator[str]:
    return (f"{where}: {name}" for name, one, other in zip(Columns._fields, want, kept, strict=True)
            if one != other)


def _differences(connection: sqlite3.Connection, session: int) -> Iterator[str]:
    """What does not agree, by position alone: never a value, a key or a line."""
    entries = {entry.name: entry for entry in streams.declared()}
    found = [(entries[name], stream) for stream, name in connection.execute(
        "SELECT n, name FROM stream") if name in entries]
    # Tables come last, when the last row of each key is known.
    found.sort(key=lambda one: isinstance(one[0], Table))
    last: dict[str, dict[str, int]] = {}
    for entry, stream in found:
        differ = _stream_differences if isinstance(entry, Stream) else _table_differences
        yield from differ(connection, session, entry, stream, last)
        head, highest = connection.execute(
            "SELECT coalesce((SELECT last_ord FROM head WHERE session = ?1 AND stream = ?2), 0),"
            " max(coalesce((SELECT max(ord) FROM event WHERE session = ?1 AND stream = ?2), 0),"
            " coalesce((SELECT max(ord) FROM damaged_line WHERE session = ?1 AND stream = ?2), 0),"
            " coalesce((SELECT max(pos) FROM state WHERE session = ?1 AND stream = ?2), 0))",
            (session, stream)).fetchone()
        if head < highest:
            yield f"{entry.name}: last row number"
    # An imported file can have a part in a database that never had an observation.
    streams_kept = {entry.name: stream for entry, stream in found}
    yield from _part_differences(connection, session,
                                 streams_kept.get(survey_rows.selecting().name, 0))


def _stream_differences(connection: sqlite3.Connection, session: int, entry: Stream, stream: int,
                        last: dict[str, dict[str, int]]) -> Iterator[str]:
    columns = ", ".join(Columns._fields)
    tables = survey_rows.latest_tables(entry)
    for id, number, body, *kept in connection.execute(
            f"SELECT id, ord, CAST(body AS BLOB), {columns} FROM event"
            " WHERE session = ? AND stream = ? ORDER BY ord", (session, stream)):
        where = f"{entry.name} row {number}"
        if (row := survey_rows.object_of(body)) is None:
            yield f"{where}: line"
            continue
        if entry.numbered is not None and row.get(entry.numbered) != number:
            yield f"{where}: number"
        yield from _differing(where, survey_rows.columns_of(entry, row), kept)
        for table in tables:
            key = survey_rows.columns_of(table, row, number).key
            last.setdefault(table.name, {})[key] = id
    if not entry.selects:
        return
    choices = connection.execute(
        f"SELECT part, CAST(body AS BLOB), rank, {columns} FROM candidate"
        " WHERE session = ? AND stream = ? ORDER BY part, key, slot", (session, stream))
    for position, (part, body, rank, *kept) in enumerate(choices, 1):
        where = f"part {part} choice {position}"
        if (row := survey_rows.object_of(body)) is None:
            yield f"{where}: line"
            continue
        if entry.numbered is not None and survey_rows.rank_of(row.get(entry.numbered)) != rank:
            yield f"{where}: rank"
        want = survey_rows.columns_of(entry, row)
        # The recorder names a device that the declaration has no key for.
        yield from _differing(where, want if want.key else want._replace(key=kept[0]), kept)


def _part_differences(connection: sqlite3.Connection, session: int, stream: int) -> Iterator[str]:
    parts = connection.execute(
        "SELECT idx, kind, filename, rows, bytes, sha256 FROM part"
        " WHERE session = ? AND state <> 'active' ORDER BY idx", (session,)).fetchall()
    imported = any(kind != FileKind.CC_JSON for _, kind, *_ in parts)
    listed = _listed(connection, session) if imported else ()
    for index, kind, filename, *kept in parts:
        if kind == FileKind.CC_JSON:
            found = _measured(connection, session, stream, index)
            for name, one, other in zip(("rows", "bytes", "sha256"), found, kept, strict=True):
                if one != other:
                    yield f"part {index}: {name}"
            continue
        rows, size, digest = kept
        placed, = connection.execute(
            "SELECT count(*) FROM event WHERE session = ? AND stream = ? AND part = ?",
            (session, stream, index)).fetchone()
        if placed != rows:
            yield f"part {index}: rows"
        # An old folder's manifest may give a part no digest, which then names no file.
        if digest is not None and (filename, kind, size, digest) not in listed:
            yield f"part {index}: original"


def _listed(connection: sqlite3.Connection, session: int) -> set[tuple]:
    """The files the drive lists, as an imported part names its own."""
    row = connection.execute(f"SELECT {_COLUMNS} FROM session WHERE n = ?", (session,)).fetchone()
    # Without its parts, since one that no reader takes is a difference to be named.
    return {(file.name, file.kind, file.bytes, file.sha256) for file in _drive(row, ()).files}


def _table_differences(connection: sqlite3.Connection, session: int, table: Table, stream: int,
                       last: dict[str, dict[str, int]]) -> Iterator[str]:
    latest = last.get(table.name, {})
    for position, body, number, ref, *kept in connection.execute(
            "SELECT k.pos, CAST(coalesce(k.body, e.body) AS BLOB), e.ord, k.ref,"
            f" {', '.join('k.' + name for name in Columns._fields)}"
            " FROM state k LEFT JOIN event e ON e.id = k.ref"
            " WHERE k.session = ? AND k.stream = ? ORDER BY k.pos", (session, stream)):
        where = f"{table.name} row {position}"
        if (row := survey_rows.object_of(body)) is None:
            yield f"{where}: line"
            continue
        want = survey_rows.columns_of(table, row, number)
        if table.of is not None and ref != latest.pop(want.key, None):
            yield f"{where}: last row of its key"
        yield from _differing(where, want, kept)
    if latest:
        yield f"{table.name}: keys without a row: {len(latest)}"


class Survey:
    """Made by :func:`open_survey`. No sqlite3 error leaves it: a disk that refuses is an
    OSError."""

    opened: Opened
    folder: Path

    def __init__(self, folder: Path, app_version: str, lock):
        self.folder = folder
        self._app_version = app_version
        self._file = folder / "survey" / "survey.db"
        self._lock = lock
        self._still = False
        self._closed = False
        self._writer: sqlite3.Connection | None = None
        self._writing = Lock()
        self._mine = local()
        self._readers: WeakSet[_Reader] = WeakSet()
        self._reading = Lock()

    def _start(self, read_only: str) -> tuple[str, str]:
        """Look at the file before anything may write to it, then make the schema if it is not
        there. Gives the journal in use, and the sentence where the store may only read."""
        self._still = read_only == _FOLDER_READ_ONLY
        with _as_os_error():
            try:
                reader = self._open_reader()
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) != sqlite3.SQLITE_READONLY_ROLLBACK:
                    raise
                # A crash without a write-ahead log leaves a save that only a writer can take
                # back, and taking it back changes the file, so whose it is comes first.
                self._refuse_another_programs_file()
                if read_only:
                    raise
                reader = None
            journal = "" if reader is None else self._journal(reader.connection)
            # An open reader would keep the writer from changing the journal.
            del reader
            if read_only:
                return journal, read_only
            try:
                self._writer, journal = self._open_writer("rwc")
                with self._transaction() as connection:
                    if not _holds_schema(connection):
                        survey_schema.apply(connection)
                    # SQLite begins a write on a read-only file without a word.
                    connection.execute("DELETE FROM meta WHERE 0")
            except sqlite3.Error as exc:
                if _code(exc) != sqlite3.SQLITE_READONLY:
                    raise
                return journal, _FOLDER_READ_ONLY
            return journal, ""

    def _refuse_another_programs_file(self) -> None:
        """Read the two numbers from the file's own header, where SQLite would not answer."""
        with self._file.open("rb") as file:
            header = file.read(100)
        if header and not _is_ours(int.from_bytes(header[68:72]), int.from_bytes(header[60:64])):
            raise SurveyUnavailable("not_a_survey")

    @staticmethod
    def _journal(connection: sqlite3.Connection) -> str:
        return connection.execute("PRAGMA journal_mode").fetchone()[0]

    def _open_writer(self, mode: str) -> tuple[sqlite3.Connection, str]:
        connection, _ = _connect(_uri(self._file, mode))
        try:
            try:
                journal = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            except sqlite3.OperationalError:
                journal = self._journal(connection)
        except BaseException:
            connection.close()
            raise
        return connection, journal

    def _left_behind(self) -> bool:
        """Whether a save waits beside the file, which reading the file alone would miss."""
        for ending in ("-wal", "-journal"):
            path = self._file.with_name(self._file.name + ending)
            if path.exists() and path.stat().st_size:
                return True
        return False

    def _open_reader(self) -> _Reader | None:
        """A connection for this thread, or None while there is no database to read."""
        if not self._file.exists():
            return None
        try:
            connection, whole = _connect(_uri(self._file, "ro"))
        except sqlite3.OperationalError:
            # Reading a write-ahead database makes a file beside it, which a read-only folder
            # refuses. With nothing left to bring in, the file can be read as it lies.
            if not self._still or self._left_behind():
                raise
            connection, whole = _connect(_uri(self._file, "ro&immutable=1"))
        reader = _Reader(connection)
        return reader if whole else None

    def _reader(self) -> _Reader:
        reader = getattr(self._mine, "reader", None)
        if reader is not None:
            return reader
        with self._reading:
            # Asked before the file is opened, since even a reader leaves files beside it.
            if self._closed:
                raise OSError(_SAY["missing_folder"])
            reader = self._open_reader()
            if reader is not None:
                self._readers.add(reader)
        if reader is None:
            # The copy of the app that owns the folder may make the database yet, so this empty
            # one serves a single question.
            connection, _ = _connect("file::memory:")
            survey_schema.apply(connection)
            return _Reader(connection)
        self._mine.reader = reader
        return reader

    def _refuse_inside(self, *doings: str) -> None:
        """A thread that reads inside its own read, writes inside its own write, or closes the
        store inside either would wait for itself for ever."""
        for doing in doings:
            if getattr(self._mine, doing, False):
                raise RuntimeError(f"this thread is already {doing} the store")

    @contextmanager
    def _once(self, doing: str) -> Iterator[None]:
        self._refuse_inside(doing)
        setattr(self._mine, doing, True)
        try:
            yield
        finally:
            setattr(self._mine, doing, False)

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._once("reading"), _as_os_error():
            try:
                reader = self._reader()
                with reader.busy:
                    yield reader.connection
            except sqlite3.Error:
                # A connection to a drive that was pulled stays broken when the drive is back.
                self._mine.reader = None
                raise

    @contextmanager
    def _moment(self) -> Iterator[sqlite3.Connection]:
        """One moment of the database for every question asked inside. Never yield a row to a
        caller from here: the thread's connection is taken, and so is the write-ahead log."""
        with self._read() as connection:
            connection.execute("BEGIN")
            try:
                yield connection
            finally:
                # Where SQLite ended the moment itself, the error that did it is on its way out.
                with suppress(sqlite3.Error):
                    connection.execute("ROLLBACK")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._once("writing"):
            with self._writing:
                if self._closed:
                    raise OSError(_SAY["missing_folder"])
                if self._writer is None:
                    self._writer, _ = self._open_writer("rw")
                connection = self._writer
                try:
                    connection.execute("BEGIN IMMEDIATE")
                    yield connection
                    connection.execute("COMMIT")
                except BaseException:
                    # Closing takes the change back even where the drive is gone and ROLLBACK would
                    # fail, and the next write starts on a connection of its own.
                    self._writer = None
                    connection.close()
                    raise

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        if self.opened.read_only:
            raise SurveyReadOnly(self.opened.read_only)
        with _as_os_error(), self._transaction() as connection:
            yield connection

    def close(self) -> None:
        self._refuse_inside("reading", "writing")
        with self._reading:
            self._closed = True
            readers = list(self._readers)
        for reader in readers:
            with reader.busy:
                reader.connection.close()
        # The writer goes last, because the last connection to close brings the write-ahead log in.
        with self._writing:
            if self._writer is not None:
                self._writer.close()
                self._writer = None
            if self._lock is not None:
                file_lock.release(self._lock)
                self._lock = None

    def create(self, *, name: str, origin: str, sources: Sequence[SourceRef], row_policy: str,
               state: str = "waiting", files: Sequence[SourceFile] = ()) -> DriveSession:
        """A new drive. Its id is its start time, and never one a drive, a removed drive or an
        old folder has."""
        now = time.time()
        stem = datetime.fromtimestamp(now, UTC).strftime("%Y%m%d-%H%M%S")
        drive = DriveSession.from_json(dict(
            id=stem, name=name, origin=origin, state=state, started_at=now, stopped_at=None,
            row_policy=row_policy, sources=[source.to_json() for source in sources], counts={},
            parts=[], files=[file.to_json() for file in files], warnings=[],
            app_version=self._app_version, next_part=1,
        ))
        if len({file.name for file in drive.files}) != len(drive.files):
            raise ValueError("two files of a drive have the same name")
        with self._write() as connection:
            for suffix in count():
                id = f"{stem}-{suffix}" if suffix else stem
                taken = connection.execute(
                    "SELECT 1 FROM session WHERE id = ? UNION ALL"
                    " SELECT 1 FROM removal WHERE session = ?", (id, id)).fetchone()
                if not taken and not os.path.lexists(self.folder / "sessions" / id):
                    break
            drive = replace(drive, id=id)
            connection.execute(
                f"INSERT INTO session ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (drive.id, drive.name, drive.origin, drive.state, drive.started_at,
                 drive.stopped_at, drive.row_policy, drive.app_version, _manifest(drive),
                 drive.next_part))
        return drive

    def session(self, id: str) -> DriveSession:
        with self._moment() as connection:
            return _load(connection, id)

    def sessions(self) -> list[DriveSession]:
        """Newest first. A file import that has not finished is left out."""
        with self._moment() as connection:
            parts = _parts(connection)
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM session WHERE origin <> 'import' OR state = 'stopped'"
                " ORDER BY started_at DESC, n DESC").fetchall()
        drives = []
        for row in rows:
            try:
                drives.append(_drive(row, parts.get(row[0], [])))
            except ValueError:
                # A newer app may name a source this one does not know. The other drives still list.
                log.warning("Drive %s could not be read and is not listed.", row[0], exc_info=True)
        return drives

    def revision(self, id: str) -> int:
        """A number that grows with every kept change to the drive."""
        with self._read() as connection:
            row = connection.execute("SELECT revision FROM session WHERE id = ?", (id,)).fetchone()
        if row is None:
            raise FileNotFoundError("unknown session")
        return row[0]

    def _change(self, id: str, change: Callable[[DriveSession], DriveSession]) -> DriveSession:
        with self._write() as connection:
            drive = DriveSession.from_json(change(_load(connection, id)).to_json())
            connection.execute(
                "UPDATE session SET name = ?, manifest = ?, revision = revision + 1 WHERE id = ?",
                (drive.name, _manifest(drive), id))
        return drive

    def rename(self, id: str, name: str) -> DriveSession:
        return self._change(id, lambda drive: replace(drive, name=name))

    def attach(self, id: str, file: SourceFile) -> DriveSession:
        """List a file with the drive, in place of what it lists under that name."""
        def change(drive):
            names = [kept.name for kept in drive.files]
            files = [kept for kept in drive.files if kept.name != file.name]
            files.insert(names.index(file.name) if file.name in names else len(files), file)
            return replace(drive, files=tuple(files))
        return self._change(id, change)

    def detach(self, id: str, name: str) -> DriveSession:
        def change(drive):
            files = tuple(kept for kept in drive.files if kept.name != name)
            if len(files) == len(drive.files):
                raise FileNotFoundError("unknown session file")
            return replace(drive, files=files)
        return self._change(id, change)

    def drop_import(self, id: str) -> int:
        """Give up a waiting import, leaving its original files on disk."""
        with self._write() as connection:
            return _Drive(connection, id).drop_import(id)

    def _close_interrupted(self) -> tuple[str, ...]:
        """Recover interrupted recordings and give up imports that did not finish."""
        closed = []
        removed = 0
        with _as_os_error():
            with self._transaction() as connection:
                found = connection.execute(
                    "SELECT id, origin FROM session"
                    " WHERE (origin <> 'import' AND state IN (?, ?, ?))"
                    " OR (origin = 'import' AND state = 'waiting')"
                    " ORDER BY n", _RECORDING).fetchall()
            for id, origin in found:
                try:
                    with self._transaction() as connection:
                        if origin == "import":
                            _Drive(connection, id).drop_import(id)
                        else:
                            self._close_one(connection, id)
                except ValueError:
                    log.warning("Drive %s could not be read. It was left as it is.", id)
                    continue
                except sqlite3.Error:
                    if origin != "import":
                        raise
                    log.warning("Unfinished import %s could not be removed. It was left as it is.",
                                id, exc_info=True)
                    continue
                if origin == "import":
                    removed += 1
                else:
                    closed.append(id)
        if removed:
            log.warning("Imports that had not finished were removed: %d. Import their files again.",
                        removed)
        return tuple(closed)

    @staticmethod
    def _close_one(connection: sqlite3.Connection, id: str) -> None:
        kept, drive = _load(connection, id), _Drive(connection, id)
        saved_at, = connection.execute(
            "SELECT saved_at FROM session WHERE n = ?", (drive.n,)).fetchone()
        text = _INTERRUPTED
        if saved_at is not None:
            # Windows cannot make a date of every time a drive can hold.
            time_kept = datetime(1970, 1, 1) + timedelta(seconds=int(epoch(saved_at)))
            text = _INTERRUPTED_AFTER.format(time=f"{time_kept:%Y-%m-%d %H:%M:%S} UTC")
        for index in drive.open_parts():
            drive.close_part(index, "incomplete")
        stopped = max(time.time(), kept.started_at)
        drive.change(id, origin="recovered", state="incomplete", stopped_at=stopped,
                     warnings=(*kept.warnings,
                               DriveWarning("storage", text, stopped, False, True)))

    def _refuse_unprotected(self, stream: Stream) -> None:
        if stream.private and not self.opened.private:
            raise PermissionError(f"{stream.name} is kept only where no other account can read it")

    def flush(self, batch: Batch) -> Flushed:
        """Write the whole batch in one transaction, or none of it. The last batch sent again
        changes nothing.

        Raises OSError where the disk refuses.
        """
        ready = survey_rows.ready(batch)
        for stream in batch.rows:
            self._refuse_unprotected(stream)
        return self._once_only(batch.session, batch.token,
                               lambda drive: self._put(drive, batch, ready))

    def import_part(self, id: str, name: str, rows: Sequence[Observation], *, offset: int,
                    token: str) -> Flushed:
        """Keep the next rows of the WiGLE file attached to a waiting import under ``name``, or
        none of them. ``rows`` are the file's accepted records in their order, the unplaced among
        them, and ``offset`` is how many went before. The file's part is made with its first rows
        and is complete with its last. Rows sent again under the last token change nothing, so
        every call for other rows needs a token of its own.

        Raises ValueError for rows that do not follow, and OSError where the disk refuses.
        """
        integer(offset)
        if token is None:
            raise ValueError("a token is text")
        if len(rows) > _MOST_APPENDED:
            raise ValueError(f"at most {_MOST_APPENDED} rows are imported at once")
        ready = survey_rows.ready(Batch(id, token, rows={OBSERVATIONS: rows}))
        if any(row.session_id != id for row in rows):
            raise ValueError("a row belongs to another drive")
        if ready.lost:
            raise ValueError(_NOT_KEPT)
        (_, lines), = ready.rows
        made = [(row.lat is not None and row.rssi is not None, line)
                for row, line in zip(rows, lines, strict=True)]

        def put(drive: _Drive) -> int:
            drive.import_rows(_load(drive._connection, id), name, offset, made)
            drive.change(id, last_batch=f"0 {token}")
            return 0

        return self._once_only(id, token, put)

    def _once_only(self, id: str, token: str | None, put: Callable[[_Drive], int]) -> Flushed:
        """Make the change in one transaction, unless its token is the last one kept."""
        with self._write() as connection:
            drive = _Drive(connection, id)
            last, = connection.execute(
                "SELECT last_batch FROM session WHERE n = ?", (drive.n,)).fetchone()
            # The count is kept with the token, since a row that failed once may not fail again.
            before, known, kept = (last or "").partition(" ")
            repeated = known != "" and token == kept
            lost = int(before) if repeated else put(drive)
            session = _load(connection, id)
            heads = dict(connection.execute(
                "SELECT s.name, h.last_ord FROM head h JOIN stream s ON s.n = h.stream"
                " WHERE h.session = ? AND s.shape = 'event'", (drive.n,)))
        self._tell_lost(id, lost)
        return Flushed(session, heads, lost, repeated)

    @staticmethod
    def _put(drive: _Drive, batch: Batch, ready: survey_rows.Ready) -> int:
        """Write the batch, and give how many of its rows were not kept."""
        if batch.parts or batch.rows.get(OBSERVATIONS):
            drive.refuse_rows_beside_files()
        counts = None if batch.counts is None else dict(batch.counts)
        values = dict(counts=counts, warnings=batch.warnings, saved_at=batch.taken_at)
        values = {name: value for name, value in values.items() if value is not None}
        if batch.state is not None:
            values.update(state=batch.state, stopped_at=batch.stopped_at)
        ended = drive.has_ended() if batch.state is None else batch.state not in _RECORDING
        if ended and set(drive.open_parts().values()) - {FileKind.CC_JSON}:
            raise ValueError(_NOT_WHOLE)
        if ended and batch.state is not None:
            drive.require_whole_import(batch.session)
        lost = ready.lost + sum([
            drive.write_part(part, ended and part is ready.parts[-1]) for part in ready.parts])
        lost += sum([drive.settle(stream, rows) for stream, rows in ready.rows])
        if batch.token is not None:
            values["last_batch"] = f"{lost} {batch.token}"
        if lost and batch.if_lost is not None:
            # A second save to say so is one the disk could refuse.
            stored = _load(drive._connection, batch.session)
            counts = stored.counts if counts is None else counts
            warnings = tuple(stored.warnings if batch.warnings is None else batch.warnings)
            said = [one for one in warnings if one.text == batch.if_lost.text]
            # One that was acknowledged does not answer for a loss after it.
            if all(one.acknowledged for one in said):
                warnings = (*(one for one in warnings if one not in said), batch.if_lost)
            values.update(counts={**counts, "dropped": counts.get("dropped", 0) + lost},
                          warnings=warnings)
        for table, keys in ready.dropped:
            drive.drop(table, keys)
        for table, rows in ready.tables:
            drive.put(table, [(row.columns, row.head, None) for row in rows])
        drive.change(batch.session, **values)
        drive.close_unless_recording()
        return lost

    @staticmethod
    def _tell_lost(id: str, lost: int) -> None:
        if lost:
            log.warning("Drive %s: rows that could not be saved: %d.", id, lost)

    def append(self, id: str, stream: Stream, rows: Sequence[Record | dict]) -> int:
        """Keep a few rows now, in a transaction of their own. Gives how many were kept."""
        survey_rows.check_stream(stream)
        self._refuse_unprotected(stream)
        if len(rows) > _MOST_APPENDED:
            raise ValueError(f"at most {_MOST_APPENDED} rows are appended at once")
        ready = survey_rows.ready_rows(stream, rows)
        with self._write() as connection:
            drive = _Drive(connection, id)
            if stream == OBSERVATIONS:
                drive.refuse_rows_beside_files()
            kept = len(ready) - drive.settle(stream, ready)
            if kept:
                connection.execute(
                    "UPDATE session SET revision = revision + 1 WHERE n = ?", (drive.n,))
        self._tell_lost(id, len(rows) - kept)
        return kept

    def page(self, id: str, source: Stream | Table, after: int = 0, limit: int = 4096) -> Page:
        """The rows numbered above ``after``, at most ``limit``, and the number to go on from."""
        integer(after)
        integer(limit, 1, _MOST_ASKED)
        rows, dropped = [], 0
        with self._moment() as connection:
            session, stream, head = _place(connection, id, source)
            cursor = max(after, head)
            for number, body, _, raw, _ in _kept_lines(
                    connection, source, session, stream, after, _LAST, -1):
                row = survey_rows.object_of(body) if raw is None else None
                if row is None:
                    dropped += 1
                    continue
                rows.append(row)
                if len(rows) == limit:
                    cursor = number
                    break
        return Page(rows, cursor, dropped)

    def _walk(self, id: str, source: Stream | Table, part: int | None) -> Iterator[tuple]:
        """Every kept line up to the last one there is now. The connection is free while the
        caller has a row, so the caller may ask another question inside the loop."""
        if part is not None:
            integer(part, 1)
            if isinstance(source, Table):
                raise ValueError("a table's rows belong to no part")
        with self._moment() as connection:
            session, stream, head = _place(connection, id, source)

        def walk():
            after = 0
            while True:
                with self._moment() as connection:
                    found = _kept_lines(connection, source, session, stream, after, head,
                                        _CHUNK, part).fetchall()
                yield from found
                if len(found) < _CHUNK:
                    return
                after = found[-1][0]

        return walk()

    def rows(self, id: str, source: Stream | Table, *, part: int | None = None,
             as_heard: bool = False) -> Iterator[Row]:
        """Every row in order, or one part's. ``as_heard`` gives a sighting the name and label
        it was heard with."""
        found = self._walk(id, source, part)
        return ({**row, **(survey_rows.object_of(heard) or {})} if as_heard and heard else row
                for _, body, heard, raw, _ in found
                if raw is None and (row := survey_rows.object_of(body)) is not None)

    def lines(self, id: str, source: Stream | Table, *, part: int | None = None) -> Iterator[Line]:
        """The kept lines exactly, damaged ones included."""
        return (_line(*found) for found in self._walk(id, source, part))

    def check(self, id: str) -> tuple[str, ...]:
        """Work out again what the drive's lines say of themselves, and name by position what
        differs."""
        with self._moment() as connection:
            found = _differences(connection, _number_of(connection, id))
            told = tuple(islice(found, _MOST_DIFFERENCES))
            more = sum(1 for _ in found)
        return (*told, f"and {more} more") if more else told
