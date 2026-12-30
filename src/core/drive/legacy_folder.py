"""Read a recording as stored and project its journal without changing the folder."""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import file_digest, sha256
from pathlib import Path
from stat import S_ISDIR, S_ISREG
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


def _role(name: str) -> str | None:
    if name in _KNOWN_FILES:
        return name
    if re.fullmatch(r"part-[0-9]{5,}\.jsonl", name):
        return "recording part"
    return None


@contextmanager
def _reading(role: str):
    try:
        yield
    except OSError:
        raise FolderUnreadable(f"cannot read {role}") from None


def _files(root: Path) -> dict[str, Path]:
    files = {}
    pending = [root]
    with _reading("session folder"):
        _check_path(root)
        while pending:
            for path in pending.pop().iterdir():
                name = path.relative_to(root).as_posix()
                role = _role(name)
                with _reading(role or "session entry"):
                    _check_path(path, role)
                    mode = path.stat().st_mode
                if S_ISREG(mode):
                    files[name] = path
                elif role:
                    raise FolderUnreadable(f"expected a regular file for {role}")
                elif S_ISDIR(mode):
                    pending.append(path)
                else:
                    raise FolderUnreadable("unexpected file type in session folder")
    return files


def file_lines(folder: OldFolder, name: str) -> Iterator[Line]:
    if name not in ROW_FILES:
        raise ValueError("invalid session stream")
    filename = f"{name}.jsonl"
    # The initial inventory already has an exact directory entry. Later reads must match it.
    if folder.files and not any(item.name == filename for item in folder.files):
        return
    path = folder.path / filename
    with _reading(filename):
        _check_path(path, filename)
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
    entries = _files(path)
    if "session.json" not in entries:
        raise FolderUnreadable("session.json is missing or unreadable")
    with _reading("session.json"):
        documents = {"session.json": entries["session.json"].read_bytes()}
    try:
        manifest = DriveSession.from_json(json.loads(documents["session.json"]))
    except (ValueError, RecursionError):
        raise FolderUnreadable("invalid session.json") from None
    if manifest.id != path.name:
        raise FolderUnreadable("session id mismatch")
    interrupted = (manifest.origin != "import"
                   and manifest.state in ("waiting", "running", "stopping"))
    journal = {}
    if "journal.json" in entries:
        with _reading("journal.json"):
            documents["journal.json"] = entries["journal.json"].read_bytes()
        try:
            journal = json.loads(documents["journal.json"])
        except (ValueError, RecursionError):
            journal = {}
    folder = OldFolder(path, manifest, (), interrupted, _boards(manifest, journal))
    files = []
    for name in sorted(entries):
        with _reading(_role(name) or "session file"):
            files.append(_inventory(folder, entries[name], documents))
    folder = replace(folder, files=tuple(files))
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


def _cache_for(folder: OldFolder) -> _Cache:
    cache = _cache.get(id(folder))
    if cache is None:
        raise ValueError("Cannot use a copied snapshot. Call read_folder to reopen the folder.")
    return cache


def _physical(folder: OldFolder, name: str) -> tuple[str | None, ...]:
    streams = _cache_for(folder).streams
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


def _after(folder: OldFolder, name: str, cursor: int):
    cached = _cache_for(folder).streams.get(name)
    texts = cached if cached is not None else (line.text for line in file_lines(folder, name))
    for number, text in enumerate(texts, 1):
        if number > cursor and text is not None:
            yield json.loads(text)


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
            matched = 0
            for wanted, stored in zip(rows, _after(folder, name, cursor)):
                if wanted != stored:
                    return folder.manifest, additions
                matched += 1
            additions[name] = tuple(
                json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                for row in rows[matched:]
            )
    except (KeyError, TypeError, ValueError, RecursionError):
        return folder.manifest, additions
    return saved, additions


def _recovery(folder: OldFolder) -> tuple[DriveSession, dict[str, tuple[str, ...]]]:
    cache = _cache_for(folder)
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
    next_part = max(session.next_part or 0, folder.manifest.next_part or 0)
    parts = tuple(replace(p, state="incomplete") if p.state == "active" else p
                  for p in session.parts)
    warning = DriveWarning("storage", "Recording interrupted. Some rows may be missing.",
                           now, False, True)
    return replace(session, parts=parts, stopped_at=now, state="incomplete", origin="recovered",
                   next_part=next_part or None, warnings=(*session.warnings, warning))


def part_of(folder: OldFolder, *,
            manifest: DriveSession | None = None) -> Callable[[Line], int | None]:
    _cache_for(folder)
    if manifest is not None and manifest.id != folder.manifest.id:
        raise ValueError("session id mismatch")
    parts = (manifest or folder.manifest).parts
    recorded = {item.name for item in folder.files if _role(item.name) == "recording part"}

    def first_seq(name):
        if name not in recorded:
            return None
        path = folder.path / name
        with _reading("recording part"):
            _check_path(path, "recording part")
            with path.open("rb") as stream:
                first = stream.readline()
        try:
            return integer(json.loads(first)["seq"], low=1)
        except (KeyError, TypeError, ValueError, RecursionError):
            return None

    def recorder_parts():
        start = 1
        for part in parts:
            if part.kind == FileKind.CC_JSON and part.rows:
                # Removed parts leave their lines in the stream.
                start = first_seq(part.filename) or start
                yield range(start, start + part.rows), part.index
            start += part.rows

    ranges = list(recorder_parts())
    end = ranges[-1][0].stop if ranges else 1
    physical = iter(ranges)
    current = next(physical, None)
    placed = (p.index for p in parts if p.kind == FileKind.WIGLE for _ in range(p.rows))
    has_wigle = any(p.kind == FileKind.WIGLE for p in parts)
    last = 0

    def select(line: Line) -> int | None:
        nonlocal current, last
        row = None if line.text is None else json.loads(line.text)
        # A torn line moves the lines after it, but not the numbers of their rows.
        number = last + 1 if row is None else row.get("seq")
        if type(number) is not int or not 0 < number < end:
            number = line.ord
        elif row is not None:
            # A row saved again after its torn copy was completed belongs to its part once.
            number, last = number if number > last else 0, max(number, last)
        while current and number >= current[0].stop:
            current = next(physical, None)
        index = current[1] if current and number in current[0] else None
        if not has_wigle or row is None:
            return index
        try:
            obs = Observation.from_json(row)
        except ValueError:
            return index
        if obs.lat is None or obs.rssi is None:
            return index
        wigle = next(placed, None)
        return index if index is not None else wigle

    return select
