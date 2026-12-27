"""Local recording prefixes and reviewed copies of saved position trails."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated

from src.core import map_trails
from src.core.drive.store import _decode_line
from src.core.geo import layers
from src.core.redaction import Known, redact
from src.core.storage import paths

from .kit.commands import Key, Limit, Offer, Refused, Shown, Subject, Text
from .kit.listing import listed

HEX = "[a-f0-9]{64}"
SOURCE = re.compile(f"(?:r:[0-9]{{8}}-[0-9]{{6}}(?:-[0-9]+)?:[0-9]{{1,19}}|t:{HEX}):{HEX}")
CHANGED = "The source changed. Load it again."
DESTINATION = "The destination changed. Check saved trails."
TAKEN = "That name is taken. Choose another name or select Replace existing."
EMPTY = "This session has no GPS track."
PRIVATE = "Private locations. Save keeps a local copy."


@dataclass(frozen=True)
class Open:
    ref: Annotated[Key, re.compile(HEX), Shown(hidden=True)]


@dataclass(frozen=True)
class Save:
    source: Annotated[Key, SOURCE, Shown(hidden=True)]
    name: Annotated[Text, Limit(low=1, high=80), Shown(label="Trail name")]
    replace: Annotated[bool, Shown(label="Replace existing")]


@dataclass(frozen=True)
class Trail:
    id: str
    name: str
    saved: Annotated[str, Shown(label="Saved (UTC)")]
    bytes: Annotated[int, Shown(unit="B")]
    open: Offer


@dataclass(frozen=True)
class Fix:
    id: str
    lat: float
    lon: float
    segment: int


@dataclass(frozen=True)
class Route:
    batches: list[list[Fix]]


@dataclass(frozen=True)
class View:
    title: Annotated[str, Shown(label="")]
    map: Annotated[Route, Shown(view="log-map")]
    count: Annotated[int, Shown(label="Displayed fixes")]
    total: Annotated[int, Shown(label="Valid fixes")]
    skipped: int
    note: Annotated[str, Shown(label="", tone="warning")]
    save: Offer | None


@dataclass(frozen=True)
class Saved:
    name: str
    count: int
    message: Annotated[str, Shown(label="")]
    refresh: Offer


@dataclass(frozen=True)
class Selection:
    label: str
    source: str
    fixes: list[Fix]
    total: int
    skipped: int


def _hash(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _clean(text):
    return redact(text, Known()).text


def _known():
    try:
        folder = paths.kept("trails")
        if folder.is_symlink() or folder.is_junction():
            raise OSError
        return map_trails.known() if folder.exists() else []
    except OSError as error:
        raise Refused("conflict", "The drive trails could not be listed.") from error


def listing(request, opener):
    rows = []
    for item in _known():
        ref = _hash(item["name"])
        stamp = datetime.fromtimestamp(item["saved"], UTC).isoformat(timespec="seconds")
        rows.append(Trail(ref, _clean(item["name"]), stamp, item["size"], opener.select(ref=ref)))
    return listed(rows, request.sift)


def _saved(ref):
    name = next((row["name"] for row in _known() if _hash(row["name"]) == ref), None)
    if name is None:
        raise FileNotFoundError
    data = map_trails.contents(name)
    points, breaks, skipped = map_trails.read_segments(data)
    starts = set(breaks)
    fixes = []
    segment = 1
    for index, (lat, lon) in enumerate(points):
        if index in starts:
            segment += 1
        fixes.append(Fix(str(index + 1), lat, lon, segment))
    return Selection(_clean(name), f"t:{ref}:{sha256(data).hexdigest()}", fixes, len(fixes), skipped)


def _lines(stream, remaining):
    # Hash only complete records. A writer can be halfway through the final line.
    limit = 1024 * 1024
    digest = sha256()
    while remaining:
        line = stream.readline(min(limit + 1, remaining))
        if not line:
            raise map_trails.Changed
        remaining -= len(line)
        if len(line) <= limit and line.endswith(b"\n"):
            digest.update(line)
            yield len(line), _decode_line(line), digest
            continue
        pending = digest.copy()
        size = 0
        while True:
            pending.update(line)
            size += len(line)
            if line.endswith(b"\n"):
                break
            if not remaining:
                return
            line = stream.readline(min(limit, remaining))
            if not line:
                raise map_trails.Changed
            remaining -= len(line)
        digest = pending
        yield size, None, digest


def _recording(call, session, length):
    from .handlers import drivefiles

    if session not in call.document.objects:
        raise Refused("stale", drivefiles.CHANGED)
    path = drivefiles._store(call).track_path(session)
    digest = None
    complete = skipped = 0

    def positions(lines):
        nonlocal complete, skipped, digest
        segment = 0
        previous = None
        receiver = None
        for size, row, digest in lines:
            complete += size
            point = layers._position(row, row.get("time_utc")) if row else None
            if (not point or row.get("withheld") or row.get("sure") is False
                    or row.get("quality") == "none" or (point["lat"], point["lon"]) == (0, 0)):
                skipped += 1
                previous = None
                continue
            stamp = point["time"]
            if (previous is None or stamp is None or not 0 <= stamp - previous <= 30
                    or row.get("gap_before") or row.get("gapBefore") or row.get("receiver") != receiver):
                segment += 1
            previous, receiver = stamp, row.get("receiver")
            yield dict(point, segment=segment)

    with map_trails.held_source(path, growing=True) as (stream, size):
        if length is not None and length > size:
            raise map_trails.Changed
        lines = _lines(stream, size if length is None else length)
        points, total = layers.sample_route(positions(lines))
    if not points:
        raise Refused("conflict", EMPTY if length is None else CHANGED)
    fixes = [Fix(str(i), p["lat"], p["lon"], p["segment"]) for i, p in enumerate(points, 1)]
    source = f"r:{session}:{complete}:{digest.hexdigest()}"
    return Selection(f"Recording {session}", source, fixes, total, skipped)


def _read(call, *, session=None, ref=None, source=None):
    length = None
    if source:
        if source.startswith("r:"):
            _, session, end, _ = source.split(":")
            length = int(end)
        else:
            ref = source.split(":")[1]
    try:
        item = _saved(ref) if ref else _recording(call, session, length)
        if source and item.source != source:
            raise map_trails.Changed
        return item
    except FileNotFoundError as error:
        reason = "That trail was not found." if ref else EMPTY
        raise Refused("missing", CHANGED if source else reason) from error
    except map_trails.NotATrail as error:
        raise Refused("invalid", CHANGED if source else str(error)) from error
    except map_trails.Changed as error:
        raise Refused("conflict", CHANGED) from error
    except (OSError, ValueError, OverflowError) as error:
        raise Refused("conflict", "The trail could not be read.") from error


def view(call, save, **selection):
    item = _read(call, **selection)
    count = len(item.fixes)
    note = PRIVATE
    if count < item.total:
        note = (f"Sampled track. Showing {count} of {item.total} GPS fixes. "
                f"Only the displayed fixes will be saved. {PRIVATE}")
    offer = save.offer(source=item.source) if call.access.role == "operator" else None
    route = Route([item.fixes[i:i + 500] for i in range(0, count, 500)])
    return View(item.label, route, count, item.total, item.skipped, note, offer)


def _plan(call, request):
    item = _read(call, source=request.source)
    try:
        name, digest = map_trails.destination(request.name, request.replace)
    except map_trails.NameTaken as error:
        raise Refused("conflict", TAKEN, field="name") from error
    except map_trails.NotATrail as error:
        raise Refused("invalid", str(error), field="name") from error
    except (map_trails.Changed, OSError, ValueError) as error:
        raise Refused("conflict", DESTINATION) from error
    facts = (("count", str(len(item.fixes))), ("operation", "replace" if digest else "save"),
             ("name", _hash(name)), ("target", digest or "absent"))
    subject = Subject("trail", _hash(item.source), facts)
    if call.subjects and subject.encode() not in call.subjects:
        raise Refused("stale", DESTINATION)
    return item, name, digest, subject


def subjects(call, request):
    return (_plan(call, request)[3],)


def question(call, request):
    item, name, _, subject = _plan(call, request)
    target = f"{_clean(name)} ({_hash(name)[:10]})"
    points = f"{len(item.fixes)} displayed GPS points from {item.label} ({subject.key[:10]})"
    if request.replace:
        words = f"Replace {target} with {points}? The previous trail will be lost."
    else:
        words = f"Save {points} as {target} on this computer?"
    return words + " The file contains private locations."


def save(call, request, refresh):
    item, name, digest, subject = _plan(call, request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", DESTINATION)
    points = [[p.lat, p.lon] for p in item.fixes]
    breaks = [i for i, (a, b) in enumerate(zip(item.fixes, item.fixes[1:]), 1)
              if a.segment != b.segment]
    try:
        saved = map_trails.save(request.name, points, replace_name=name if digest else "",
                                expected_digest=digest, breaks=breaks)
    except (map_trails.NameTaken, map_trails.Changed) as error:
        raise Refused("conflict", DESTINATION) from error
    except map_trails.NameInProgress as error:
        raise Refused("conflict", "Another save is in progress. Try again.") from error
    except map_trails.NotATrail as error:
        raise Refused("invalid", str(error)) from error
    except (map_trails.NotWritten, OSError) as error:
        raise Refused("conflict", "The trail was not saved.") from error
    label = _clean(saved)
    message = f"Saved {label} on this computer ({len(points)} points)."
    return Saved(label, len(points), message, refresh.offer())
