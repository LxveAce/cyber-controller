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
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from threading import Lock, local
from typing import Literal
from urllib.parse import quote
from weakref import WeakSet

from src.core.field import survey_schema
from src.core.field.drive import DriveSession
from src.core.field.source import SourceFile, SourceRef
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
_COLUMNS = "id, name, origin, state, started_at, stopped_at, row_policy, app_version, manifest"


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


def _drive(row: Sequence) -> DriveSession:
    values = dict(zip(_COLUMNS.split(", "), row, strict=True))
    try:
        manifest = json.loads(values["manifest"])
    except RecursionError as exc:
        raise ValueError("the drive's manifest is nested too deeply") from exc
    if not isinstance(manifest, dict):
        raise ValueError("the drive's manifest is not an object")
    return DriveSession.from_json({**manifest, **values, "parts": []})


def _load(connection: sqlite3.Connection, id: str) -> DriveSession:
    row = connection.execute(f"SELECT {_COLUMNS} FROM session WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise FileNotFoundError("unknown session")
    return _drive(row)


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
    except BaseException:
        store.close()
        raise
    say = []
    if journal != "wal" and not read_only:
        say.append(_SLOW)
    if not private:
        say.append(_NOT_PRIVATE)
    store.opened = Opened("wal" if journal == "wal" else "rollback", proof.version, read_only,
                          private, tuple(say))
    return store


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

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with _as_os_error():
            try:
                reader = self._reader()
                with reader.busy:
                    yield reader.connection
            except sqlite3.Error:
                # A connection to a drive that was pulled stays broken when the drive is back.
                self._mine.reader = None
                raise

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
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
            app_version=self._app_version,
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
                f"INSERT INTO session ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (drive.id, drive.name, drive.origin, drive.state, drive.started_at,
                 drive.stopped_at, drive.row_policy, drive.app_version, _manifest(drive)))
        return drive

    def session(self, id: str) -> DriveSession:
        with self._read() as connection:
            return _load(connection, id)

    def sessions(self) -> list[DriveSession]:
        """Newest first. A file import that has not finished is left out."""
        with self._read() as connection:
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM session WHERE origin <> 'import' OR state = 'stopped'"
                " ORDER BY started_at DESC, n DESC").fetchall()
        drives = []
        for row in rows:
            try:
                drives.append(_drive(row))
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
