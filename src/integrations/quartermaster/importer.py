"""Stage local copies and publish one user-selected group as a drive."""

import csv
import json
import re
import time
from contextlib import suppress
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Lock
from uuid import uuid4

from src.core import install
from src.core.drive.store import SessionStore
from src.core.field import codec, files
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.mesh import MeshPeer
from src.core.field.observation import Observation
from src.core.field.source import FileKind, SourceFile

from . import files as qm

MAX_BYTES = 64 * 1024 * 1024
_MAX_FILES = 500
publication_lock = Lock()


class ReviewRequired(ValueError):
    pass


def _regular(path: Path) -> bool:
    return not path.is_symlink() and not path.is_junction() and path.is_file()


def _read(path: Path) -> bytes:
    if not _regular(path):
        raise FileNotFoundError("missing import file")
    with path.open("rb") as stream:
        size = path.stat().st_size
        if not 0 < size <= MAX_BYTES:
            raise ValueError("invalid file size")
        data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError("incomplete file")
        return data


def inspect_file(name, data, origin, host_label="", *, strict=False):
    codec.filename(name)
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ValueError("invalid file size")
    html = data[:256].removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<")
    if strict and html:
        raise ValueError("expected a completed log")
    file = SourceFile(name, FileKind.UNKNOWN, sha256(data).hexdigest(), len(data), "", {},
                      time.time(), origin, host_label, 0, 0, ())
    if html:
        return file
    try:
        file = qm.read(file, data)
        if file.rows_bad and not file.rows_ok:
            file = replace(file, kind=FileKind.UNKNOWN, notes=("No complete rows. Retry the transfer.",))
    except (ValueError, OverflowError, csv.Error, RecursionError):
        file = replace(file, notes=("Check the file header and retry with a finished file.",))
    return SourceFile.from_json(file.to_json())


class Importer:
    def __init__(self, store: SessionStore, root: Path | None = None):
        self.store = store
        self.staged = (root or install.qm_import_dir()) / "staged"

    def _folder(self, id):
        if not isinstance(id, str) or not re.fullmatch("[0-9a-f]{32}", id):
            raise ValueError("invalid staged id")
        folder = self.staged / id
        for path in (self.staged, folder):
            if path.is_symlink() or path.is_junction():
                raise ValueError("unexpected link")
        return folder

    def _stage(self, name, data, origin, host_label, known):
        file = inspect_file(name, data, origin, host_label, strict=True)
        id = uuid4().hex
        folder = self._folder(id)
        folder.mkdir(parents=True)
        if file.kind != FileKind.UNKNOWN and file.sha256 not in known:
            files.atomic_write(folder / "original", data)
        files.atomic_write(folder / "preview.json", json.dumps(file.to_json()).encode())
        return id

    def stage(self, name: str, data: bytes, *, origin="upload", host_label="") -> dict:
        id = self._stage(name, data, origin, host_label, self._saved_digests())
        return self.preview([id])["files"][0]

    def history(self) -> list[DriveSession]:
        return [session for session in self.store.list() if session.origin == "import"]

    def state(self) -> dict:
        history = self.history()
        return dict(available=True, formats=qm.FORMATS, original_only=qm.ORIGINAL_ONLY,
                    running=publication_lock.locked(), last_counts=history[0].counts if history else None)

    def _saved_digests(self):
        return {file.sha256 for session in self.history() for file in session.files}

    def preview(self, staged_ids) -> dict:
        if not isinstance(staged_ids, (list, tuple)) or len(staged_ids) > _MAX_FILES:
            raise ValueError("invalid selection")
        staged = []
        for id in staged_ids:
            meta = _read(self._folder(id) / "preview.json")
            staged.append((id, SourceFile.from_json(json.loads(meta))))
        return self.compare(staged, self.history())

    @staticmethod
    def compare(staged, history):
        saved = [file for session in history for file in session.files]
        known = {file.sha256 for file in saved}
        names = {file.name.casefold() for file in saved}
        recognized = {f.sha256 for _, f in staged if f.kind != FileKind.UNKNOWN}
        rows = []
        for id, file in staged:
            duplicate = file.sha256 in known or (file.kind == FileKind.UNKNOWN and file.sha256 in recognized)
            changed = not duplicate and file.name.casefold() in names
            rows.append(dict(file.to_json(), id=id, duplicate=duplicate, changed=changed))
            if file.kind != FileKind.UNKNOWN:
                known.add(file.sha256)
        return dict(files=rows, duplicates=sum(row["duplicate"] for row in rows),
                    changed=sum(row["changed"] for row in rows))

    def import_folder(self, path) -> dict:
        folder = Path(path)
        if not folder.is_absolute() or str(folder).startswith(("//", "\\\\")) or ".." in folder.parts:
            raise ValueError("expected a local folder")
        for parent in (*reversed(folder.parents), folder):
            if parent.is_symlink() or parent.is_junction():
                raise ValueError("unexpected folder link")
        staged = []
        skipped = 0
        known = self._saved_digests()
        for entry in sorted(folder.iterdir(), key=lambda p: p.name):
            if qm.filename_kind(entry.name) == FileKind.UNKNOWN:
                skipped += 1
                continue
            if len(staged) >= _MAX_FILES:
                skipped += 1
                continue
            try:
                data = _read(entry)
                staged.append(self._stage(entry.name, data, "folder", "", known))
            except (OSError, ValueError):
                skipped += 1
        return dict(self.preview(staged), skipped=skipped)

    def commit(self, staged_ids, grouping, *, reviewed=None) -> DriveSession:
        if not isinstance(grouping, dict):
            raise ValueError("select one group")
        name = codec.identifier(grouping.get("name", "Quartermaster import"))
        with publication_lock:
            if reviewed is None:
                rows = self.preview(staged_ids)["files"]
            else:
                rows, read = reviewed()
                if not rows or any(row["duplicate"] for row in rows):
                    raise ReviewRequired("The selection changed. Preview it again.")
            selected = [row for row in rows if not row["duplicate"]]
            if not selected or any(row["kind"] == FileKind.UNKNOWN for row in selected):
                raise ReviewRequired("Choose at least one new, recognized file and exclude damaged files.")
            if len({row["name"].casefold() for row in selected}) != len(selected):
                raise ReviewRequired("Save files with the same name in separate sessions.")
            if any(row["changed"] for row in selected) and grouping.get("confirm_changed") is not True:
                raise ReviewRequired("Review and confirm changed files before saving.")
            session = self.store.create("import", name)
            writer = _SessionWriter(self.store, session)
            for row in selected:
                data = (read(row["id"]) if reviewed is not None
                        else _read(self._folder(row["id"]) / "original"))
                if sha256(data).hexdigest() != row["sha256"]:
                    raise ReviewRequired("A staged file changed. Preview it again.")
                writer.add(SourceFile.from_json(row), data)
            saved = writer.finish()
            if reviewed is not None:
                return saved
            for row in selected:
                with suppress(OSError):
                    files.remove_file(self._folder(row["id"]) / "original",
                                      reason="Staged copy saved in the session originals")
            return saved


class _SessionWriter:
    def __init__(self, store, session):
        self.store = store
        self.session = session
        self.files = []
        self.parts = []
        self.planes = {}
        self.nodes = {}
        self.pending = {"observations": [], "alerts": []}
        self.counts = dict(wifi=0, ble=0, bt=0, placed=0, unplaced=0, rows=0, alerts=0)

    def _flush(self, stream):
        rows = self.pending[stream]
        if rows:
            self.store.append(self.session.id, stream, rows)
            rows.clear()

    def _record(self, record):
        if isinstance(record, Aircraft):
            self.planes[record.icao] = record.to_json()
            return
        if isinstance(record, MeshPeer):
            self.nodes[record.network, record.node_id] = record.to_json()
            return
        if isinstance(record, Observation):
            self.counts[record.kind] += 1
            self.counts["unplaced" if record.lat is None else "placed"] += 1
            self.counts["rows"] += 1
            record = replace(record, session_id=self.session.id, seq=self.counts["rows"])
            stream = "observations"
        elif isinstance(record, Alert):
            self.counts["alerts"] += 1
            record = replace(record, session_id=self.session.id)
            stream = "alerts"
        else:
            raise TypeError("unexpected survey record")
        self.pending[stream].append(record.to_json())
        if len(self.pending[stream]) >= 1024:
            self._flush(stream)

    def add(self, file, data):
        self.store.add_original(self.session.id, file.name, data)
        placed = self.counts["placed"]
        parsed = qm.read(file, data, self._record)
        if parsed != file:
            raise ReviewRequired("The preview changed. Preview the files again.")
        self.files.append(file)
        if file.kind == FileKind.WIGLE:
            self.parts.append(DrivePart(len(self.parts) + 1, file.name, file.kind,
                                        self.counts["placed"] - placed, file.bytes, file.sha256,
                                        "complete", file.imported_at))

    def finish(self):
        for stream in self.pending:
            self._flush(stream)
        self.store.write_snapshot(self.session.id, "aircraft", list(self.planes.values()))
        self.store.write_snapshot(self.session.id, "mesh_nodes", list(self.nodes.values()))
        self.counts.update(aircraft=len(self.planes), mesh=len(self.nodes))
        session = replace(self.session, state="stopped", stopped_at=time.time(), row_policy="full",
                          sources=tuple(map(qm.source_ref, self.files)), counts=self.counts,
                          parts=tuple(self.parts), files=tuple(self.files))
        self.store.save(session)
        return session
