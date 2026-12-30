"""Keep a reviewed import out of the catalogue until its files and rows are complete."""

import logging
import time
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from src.core.field.codec import Record
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.source import FileKind, SourceFile, SourceRef
from src.core.field.streams import OBSERVATIONS, Stream, Table
from src.core.field.survey_rows import Batch
from src.core.field.surveydb import Survey

from . import session_files
from .front import Front, Home
from .store import SessionStore

log = logging.getLogger(__name__)

_IN_USE = "This recording id is already in use. Retry the import."
_ROWS = "Some imported rows could not be saved."
_SNAPSHOT = "The imported snapshot is incomplete."


def as_front(store: Front | SessionStore) -> Front:
    if isinstance(store, Front):
        return store
    return Front(store, None, "Only drive folders are available.")


def companion(name: str, kind: FileKind, data: bytes, rows: int, note: str) -> SourceFile:
    return SourceFile(name, kind, sha256(data).hexdigest(), len(data), kind.value, {},
                      time.time(), "upload", "", rows, 0, (note,))


def _publish(folder: Path, file: SourceFile, data: bytes) -> None:
    saved = session_files.publish(folder / "originals", file.name, data)
    if saved != session_files.Published(file.bytes, file.sha256):
        raise OSError("The saved original does not match the reviewed file.")


@dataclass
class FolderWriter(AbstractContextManager):
    store: SessionStore
    session: DriveSession
    files: list[SourceFile] = field(default_factory=list)

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def original(self, file: SourceFile, data: bytes) -> None:
        with self.store.writer_locked():
            _publish(self.store.session_dir(self.session.id), file, data)
            self.files.append(file)

    def append(self, stream: Stream, records: Iterable[Record]) -> None:
        rows = [record.to_json() for record in records]
        if self.store.append(self.session.id, stream.name, rows) != len(rows):
            raise OSError(_ROWS)

    def snapshot(self, table: Table, records: Iterable[Record]) -> None:
        rows = [record.to_json() for record in records]
        if self.store.write_snapshot(self.session.id, table.name, rows) != len(rows):
            raise OSError(_SNAPSHOT)

    def finish(self, parts: Iterable[DrivePart], counts: dict[str, int]) -> DriveSession:
        saved = replace(self.session, state="stopped", stopped_at=time.time(), counts=counts,
                        files=tuple(self.files), parts=tuple(parts))
        self.store.save(saved)
        return saved


@dataclass
class DatabaseWriter:
    store: SessionStore
    database: Survey
    session: DriveSession
    current: SourceFile | None = None
    sent: int = 0

    def _chunk(self, file: SourceFile, rows: list[Record]) -> None:
        saved = self.database.import_part(self.session.id, file.name, rows, offset=self.sent,
                                          token=uuid4().hex)
        if saved.lost:
            raise OSError(_ROWS)
        self.sent += len(rows)

    def _end_file(self) -> None:
        if self.current is None:
            return
        if self.sent != self.current.rows_ok:
            raise OSError(_ROWS)
        if not self.sent:
            self._chunk(self.current, [])
        self.current = None
        self.sent = 0

    def original(self, file: SourceFile, data: bytes) -> None:
        self._end_file()
        with self.store.writer_locked():
            _publish(self.store.folder(self.session.id), file, data)
        self.database.attach(self.session.id, file)
        if file.kind == FileKind.WIGLE:
            self.current = file

    def append(self, stream: Stream, records: Iterable[Record]) -> None:
        rows = list(records)
        if stream == OBSERVATIONS:
            if self.current is None:
                raise ValueError("There is no open WiGLE file for these observations.")
            if rows:
                self._chunk(self.current, rows)
        elif self.database.append(self.session.id, stream, rows) != len(rows):
            raise OSError(_ROWS)

    def snapshot(self, table: Table, records: Iterable[Record]) -> None:
        self._end_file()
        batch = Batch(self.session.id, uuid4().hex, tables={table: list(records)})
        if self.database.flush(batch).lost:
            raise OSError(_SNAPSHOT)

    def finish(self, parts: Iterable[DrivePart], counts: dict[str, int]) -> DriveSession:
        self._end_file()
        if self.database.session(self.session.id).parts != tuple(parts):
            raise OSError("The saved parts do not match the reviewed files.")
        batch = Batch(self.session.id, uuid4().hex, state="stopped", stopped_at=time.time(),
                      counts=counts)
        self.session = self.database.flush(batch).session
        return self.session


type ImportWriter = FolderWriter | DatabaseWriter


@contextmanager
def _database_import(store: SessionStore, database: Survey, name: str,
                     sources: Iterable[SourceRef]) -> Iterator[DatabaseWriter]:
    session = database.create(name=name, origin="import", sources=tuple(sources),
                              row_policy="full")
    writer = DatabaseWriter(store, database, session)
    failed = True
    try:
        with store.writer_locked():
            folder = store.folder(session.id)
            try:
                folder.parent.mkdir(exist_ok=True)
                folder.mkdir()
                (folder / "originals").mkdir()
            except FileExistsError as error:
                raise ValueError(_IN_USE) from error
        yield writer
        failed = False
    finally:
        if writer.session.state != "stopped":
            try:
                database.drop_import(session.id)
            except Exception:
                log.exception("Could not give up unfinished import %s.", session.id)
                if not failed:
                    raise


def begin(front: Front, home: Home, name: str,
          sources: Iterable[SourceRef]) -> AbstractContextManager[ImportWriter]:
    store = front.folders
    if home is Home.DATABASE:
        if front.database is None:
            raise ValueError(front.unavailable)
        return _database_import(store, front.database, name, sources)
    if home is not Home.FOLDER:
        raise ValueError("Unknown recording home.")
    session = replace(store.hold("import", name), row_policy="full", sources=tuple(sources))
    store.publish(session)
    if front.home(session.id) is not home:
        raise ValueError(_IN_USE)
    return FolderWriter(store, session)
