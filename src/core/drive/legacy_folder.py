"""Read a recording as stored and project its journal without changing the folder."""

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from hashlib import file_digest, sha256
from pathlib import Path
from weakref import finalize

from src.core.field.alert import Alert
from src.core.field.codec import (
    Page,
    boolean,
    epoch,
    identifier,
    integer,
    optional,
    sequence,
    structure,
)
from src.core.field.drive import DriveSession, DriveWarning
from src.core.field.geo import TrackPoint
from src.core.field.lines import Line
from src.core.field.mesh import MeshPacket
from src.core.field.observation import Observation
from src.core.field.source import FileKind

ROW_FILES = (
    "observations", "track", "mesh_packets", "alerts", "aircraft", "mesh_nodes", "evidence",
)
_KNOWN_FILES = {"session.json", "journal.json", *(f"{name}.jsonl" for name in ROW_FILES)}
_KINDS = {
    "observations": Observation, "alerts": Alert, "mesh_packets": MeshPacket, "track": TrackPoint,
}
RECOVERED = tuple(_KINDS)
_BOARDS = sequence(structure(
    port=identifier, started=boolean, silent_s=optional(integer), stale=boolean,
    wifi=integer, ble=integer, bt=integer, firsts=integer, first_at=optional(epoch),
), 64)


class FolderUnreadable(Exception):
    reason: str

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class OldFile:
    name: str
    size: int
    sha256: str
    identity: tuple[int, int, int]
    lines: int
    damaged: int
    torn: bool


@dataclass(frozen=True, slots=True, weakref_slot=True)
class OldFolder:
    path: Path
    manifest: DriveSession
    files: tuple[OldFile, ...]
    interrupted: bool
    boards: tuple[Mapping, ...]


def _check_path(path: Path, role: str | None = None):
    if path.is_symlink() or path.is_junction():
        if role:
            raise FolderUnreadable(f"unexpected link at {role}")
        raise FolderUnreadable("unexpected link in session storage")


def _files(root: Path) -> Iterator[Path]:
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            role = path.name if path.parent == root and path.name in _KNOWN_FILES else None
            _check_path(path, role)
            if path.is_dir():
                pending.append(path)
            else:
                yield path


def file_lines(folder: OldFolder, name: str) -> Iterator[Line]:
    if name not in ROW_FILES:
        raise ValueError("invalid session stream")
    path = folder.path / f"{name}.jsonl"
    _check_path(path, f"{name}.jsonl")
    if not path.exists():
        return
    with path.open("rb") as stream:
        for number, data in enumerate(stream, 1):
            if not data.endswith(b"\n"):
                yield Line(number, None, data, False)
                continue
            raw = data[:-1]
            try:
                text = raw.decode("utf-8")
                obj = json.loads(text)
            except (ValueError, RecursionError):
                obj = None
            if isinstance(obj, dict):
                yield Line(number, text)
            else:
                yield Line(number, None, raw)


def _inventory(folder: OldFolder, path: Path, documents: dict[str, bytes]) -> OldFile:
    name = path.relative_to(folder.path).as_posix()
    stat = path.stat()
    identity = stat.st_size, stat.st_mtime_ns, stat.st_ino
    lines = damaged = 0
    torn = False
    stream_name = name.removesuffix(".jsonl")
    if name in documents:
        digest = sha256(documents[name])
    elif name.endswith(".jsonl") and stream_name in ROW_FILES:
        digest = sha256()
        for line in file_lines(folder, stream_name):
            lines = line.ord
            damaged += line.raw is not None
            torn = not line.ended
            digest.update(line.raw if line.raw is not None else line.text.encode())
            if line.ended:
                digest.update(b"\n")
    else:
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256")
    return OldFile(name, stat.st_size, digest.hexdigest(), identity, lines, damaged, torn)


def _boards(manifest: DriveSession, journal: dict) -> tuple[Mapping, ...]:
    ports = tuple(ref.id for ref in manifest.sources
                  if ref.family == "board" and ref.via == "boards")
    if not ports:
        return ()
    try:
        rows = _BOARDS(journal["boards"])
        if (journal["session"]["id"] == manifest.id
                and tuple(row["port"] for row in rows) == ports):
            return rows
    except (KeyError, TypeError, ValueError, RecursionError):
        return ()
    return ()


def read_folder(path: Path) -> OldFolder:
    _check_path(path)
    session = path / "session.json"
    _check_path(session, "session.json")
    try:
        documents = {"session.json": session.read_bytes()}
        manifest = DriveSession.from_json(json.loads(documents["session.json"]))
    except OSError:
        raise FolderUnreadable("session.json is missing or unreadable") from None
    except (ValueError, RecursionError):
        raise FolderUnreadable("invalid session.json") from None
    if manifest.id != path.name:
        raise FolderUnreadable("session id mismatch")
    interrupted = (manifest.origin != "import"
                   and manifest.state in ("waiting", "running", "stopping"))
    checkpoint = path / "journal.json"
    _check_path(checkpoint, "journal.json")
    journal = {}
    if checkpoint.exists():
        documents["journal.json"] = checkpoint.read_bytes()
        try:
            journal = json.loads(documents["journal.json"])
        except (ValueError, RecursionError):
            journal = {}
    folder = OldFolder(path, manifest, (), interrupted, _boards(manifest, journal))
    files = tuple(_inventory(folder, p, documents)
                  for p in sorted(_files(path), key=lambda p: p.relative_to(path).as_posix()))
    folder = replace(folder, files=files)
    # Equal snapshots can outlive one another. Give each its own cache lifetime.
    _cache[id(folder)] = _Cache(journal if interrupted else {})
    finalize(folder, _cache.pop, id(folder))
    return folder


@dataclass
class _Cache:
    journal: dict
    streams: dict[str, tuple[str | None, ...]] = field(default_factory=dict)
    recovery: tuple[DriveSession, dict[str, tuple[str, ...]]] | None = None


_cache: dict[int, _Cache] = {}


def _physical(folder: OldFolder, name: str) -> tuple[str | None, ...]:
    streams = _cache[id(folder)].streams
    if name not in streams:
        streams[name] = tuple(line.text for line in file_lines(folder, name))
    return streams[name]


def _page(physical: tuple[str | None, ...], cursor: int, limit: int,
          extra: tuple[str, ...] = ()) -> Page:
    rows = []
    dropped = 0
    while cursor < len(physical) + len(extra) and len(rows) < limit:
        text = physical[cursor] if cursor < len(physical) else extra[cursor - len(physical)]
        cursor += 1
        if text is None:
            dropped += 1
        else:
            rows.append(json.loads(text))
    return Page(rows, cursor, dropped)


def _project(folder: OldFolder, journal: dict) -> tuple[DriveSession, dict[str, tuple[str, ...]]]:
    additions = {}
    try:
        saved = DriveSession.from_json(journal["session"])
        if saved.id != folder.manifest.id or saved.origin == "import":
            return folder.manifest, {}
        # One invalid record rejects the whole checkpoint. A later conflict keeps earlier streams.
        streams = {name: [kind.from_json(row).to_json() for row in journal[name]]
                   for name, kind in _KINDS.items()}
        for name, rows in streams.items():
            cursor = integer(journal["cursors"][name])
            if not rows:
                continue
            stored = _page(_physical(folder, name), cursor, len(rows)).rows
            if stored != rows[:len(stored)]:
                return folder.manifest, additions
            additions[name] = tuple(
                json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                for row in rows[len(stored):]
            )
    except (KeyError, TypeError, ValueError, RecursionError):
        return folder.manifest, additions
    return saved, additions


def _recovery(folder: OldFolder) -> tuple[DriveSession, dict[str, tuple[str, ...]]]:
    cache = _cache[id(folder)]
    if cache.recovery is None:
        cache.recovery = _project(folder, cache.journal)
        cache.journal = {}
    return cache.recovery


def recovered_rows(folder: OldFolder, name: str) -> tuple[str, ...]:
    if not folder.interrupted or name not in RECOVERED:
        return ()
    return _recovery(folder)[1].get(name, ())


def old_page(folder: OldFolder, name: str, cursor: int, limit: int) -> Page:
    integer(cursor)
    integer(limit, low=1)
    if name not in ROW_FILES or name == "evidence":
        raise ValueError("invalid session stream")
    return _page(_physical(folder, name), cursor, limit, recovered_rows(folder, name))


def recovered_manifest(folder: OldFolder, *, now: float) -> DriveSession:
    if not folder.interrupted:
        return folder.manifest
    session, _ = _recovery(folder)
    parts = tuple(replace(p, state="incomplete") if p.state == "active" else p
                  for p in session.parts)
    warning = DriveWarning("storage", "Recording interrupted. Some rows may be missing.",
                           now, False, True)
    return replace(session, parts=parts, stopped_at=now, state="incomplete", origin="recovered",
                   warnings=(*session.warnings, warning))


def part_of(folder: OldFolder) -> Callable[[Line], int | None]:
    parts = folder.manifest.parts
    physical = (p.index if p.kind == FileKind.CC_JSON else None
                for p in parts for _ in range(p.rows))
    placed = (p.index for p in parts if p.kind == FileKind.WIGLE for _ in range(p.rows))
    has_wigle = any(p.kind == FileKind.WIGLE for p in parts)

    def select(line: Line) -> int | None:
        index = next(physical, None)
        if not has_wigle or line.text is None:
            return index
        try:
            obs = Observation.from_json(json.loads(line.text))
        except ValueError:
            return index
        if obs.lat is None or obs.rssi is None:
            return index
        wigle = next(placed, None)
        return index if index is not None else wigle

    return select
