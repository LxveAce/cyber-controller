"""Keep a reviewed import out of the catalogue until its files and rows are complete."""

import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from hashlib import sha256

from src.core.field.codec import Record
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.source import FileKind, SourceFile, SourceRef
from src.core.field.streams import Stream, Table

from . import session_files
from .front import Front, Home
from .store import SessionStore


def as_front(store: Front | SessionStore) -> Front:
    if isinstance(store, Front):
        return store
    return Front(store, None, "Only drive folders are available.")


def companion(name: str, kind: FileKind, data: bytes, rows: int, note: str) -> SourceFile:
    return SourceFile(name, kind, sha256(data).hexdigest(), len(data), kind.value, {},
                      time.time(), "upload", "", rows, 0, (note,))


@dataclass
class ImportWriter:
    store: SessionStore
    session: DriveSession
    files: list[SourceFile] = field(default_factory=list)

    def original(self, file: SourceFile, data: bytes) -> None:
        with self.store.writer_locked():
            folder = self.store.session_dir(self.session.id) / "originals"
            saved = session_files.publish(folder, file.name, data)
            if saved != session_files.Published(file.bytes, file.sha256):
                raise OSError("The saved original does not match the reviewed file.")
            self.files.append(file)

    def append(self, stream: Stream, records: Iterable[Record]) -> None:
        rows = [record.to_json() for record in records]
        if self.store.append(self.session.id, stream.name, rows) != len(rows):
            raise OSError("Some imported rows could not be saved.")

    def snapshot(self, table: Table, records: Iterable[Record]) -> None:
        rows = [record.to_json() for record in records]
        if self.store.write_snapshot(self.session.id, table.name, rows) != len(rows):
            raise OSError("The imported snapshot is incomplete.")

    def finish(self, parts: Iterable[DrivePart], counts: dict[str, int]) -> DriveSession:
        saved = replace(self.session, state="stopped", stopped_at=time.time(), counts=counts,
                        files=tuple(self.files), parts=tuple(parts))
        self.store.save(saved)
        return saved


def begin(front: Front, home: Home, name: str, sources: Iterable[SourceRef]) -> ImportWriter:
    if home is not Home.FOLDER:
        raise ValueError("Imports cannot be saved to the database yet.")
    store = front.folders
    if store.root.is_symlink() or store.root.is_junction():
        raise ValueError("Linked storage")
    session = replace(store.hold("import", name), row_policy="full", sources=tuple(sources))
    store.publish(session)
    if front.home(session.id) is not home:
        raise ValueError("This recording id is already in use. Retry the import.")
    return ImportWriter(store, session)
