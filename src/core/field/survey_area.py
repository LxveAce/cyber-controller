"""Map points and event history from an open survey database."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from math import isqrt
from operator import attrgetter

from src.core.map_tiles import lonlat_to_tile_frac

from . import codec, streams, survey_rows
from .streams import Row, Stream, Table
from .surveydb import Survey, _number_of


@dataclass(frozen=True)
class Bounds:
    south: float
    west: float
    north: float
    east: float


@dataclass(frozen=True)
class Point:
    lat: float
    lon: float
    time: float | None
    layer: str
    session: str
    count: int
    label: str
    settled: bool


@dataclass(frozen=True)
class Area:
    points: tuple[Point, ...]
    total: int
    merged: int
    bounds: Bounds | None


@dataclass(frozen=True)
class Seen:
    session: str
    ord: int
    at: float | None
    row: Row


@contextmanager
def _snapshot(store: Survey, session: str | None):
    # sessions takes the same reader lock. Resolve its list again inside the read in case
    # a drive has since gone away, without binding one SQL parameter per drive.
    listed = store.sessions() if session is None else ()
    with store._moment() as db:
        if session is not None:
            drives = {_number_of(db, session): session}
        else:
            numbers = dict(db.execute("SELECT id, n FROM session"))
            drives = {numbers[d.id]: d.id for d in listed if d.id in numbers}
        yield db, drives


def _ranges(box: Bounds) -> list[tuple[int, int]]:
    # Each pair of high bits picks a quadrant. Masking out the other axis preserves
    # coordinate order, including at the two endpoints where cell_of clamps.
    low = survey_rows.cell_of(box.south, box.west)
    high = survey_rows.cell_of(box.north, box.east)
    x = 0x1555555555555555
    y = x << 1
    starts = [0]
    size = 1 << 62
    while size > 1:
        step = size // 4
        inside = []
        for start in starts:
            for first in range(start, start + size, step):
                last = first + step - 1
                if (first & x <= high & x and last & x >= low & x
                        and first & y <= high & y and last & y >= low & y):
                    inside.append(first)
        if len(inside) > 16:
            break
        starts, size = inside, step

    ranges = []
    for start in starts:
        end = start + size - 1
        if ranges and ranges[-1][1] + 1 == start:
            ranges[-1] = ranges[-1][0], end
        else:
            ranges.append((start, end))
    return ranges


@dataclass
class _Marker:
    order: tuple
    cell: tuple[int, int]
    lat: float
    lon: float
    at: float | None
    layer: str
    session: str
    entry: Stream | Table
    settled: bool
    lookup: tuple
    count: int = 1

    def point(self, db: sqlite3.Connection) -> Point:
        if not self.settled:
            sql = ("SELECT CAST(body AS BLOB) FROM candidate WHERE session = ? AND stream = ?"
                   " AND part = ? AND key = ? AND slot = ?")
        elif isinstance(self.entry, Table):
            sql = ("SELECT CAST(coalesce(r.body, e.body) AS BLOB) FROM state r"
                   " LEFT JOIN event e ON e.id = r.ref AND e.session = r.session"
                   " WHERE r.session = ? AND r.stream = ? AND r.pos = ?")
        else:
            sql = ("SELECT CAST(body AS BLOB) FROM event"
                   " WHERE session = ? AND stream = ? AND ord = ?")
        body, = db.execute(sql, self.lookup).fetchone()
        row = survey_rows.object_of(body)
        label = self.entry.label(row) if row is not None else None
        return Point(self.lat, self.lon, self.at, self.layer, self.session, self.count,
                     label[:64] if isinstance(label, str) else "", self.settled)


# SQLite division by zero gives NULL when both edge coordinates project to the same pixel.
_SCREEN = """
    coalesce(min(:cols - 1, CAST(:cols * ((r.lon + 180.0) / 360.0 - :left) / :width AS INT)), 0),
    coalesce(min(:rows - 1, CAST(:rows * (r.my - :top) / :height AS INT)), 0)
"""


def _places(table: str, one: bool, layers: str) -> str:
    index = "place" if one else "cell"
    drive = "r.session = :drive AND" if one else ""
    join, part, valid = "", "r.part", ""
    if table == "state":
        position = "r.pos"
        join = "LEFT JOIN event e ON e.id = r.ref AND e.session = r.session"
        part = "e.part"
        valid = "AND (r.ref IS NULL OR e.id IS NOT NULL)"
    elif table == "candidate":
        position = "r.part, r.at, r.rank, r.key, r.slot"
    else:
        position = "r.ord"
    return f"""SELECT r.session, r.stream, s.name, r.lat, r.lon, r.at, r.layer,
                      {_SCREEN}, {position}
               FROM {table} AS r INDEXED BY {table}_{index}
               JOIN stream s ON s.n = r.stream
               {join}
               LEFT JOIN part p ON p.session = r.session AND p.idx = {part}
               WHERE {drive} r.cell BETWEEN :lo AND :hi AND r.layer IN ({layers})
                 AND r.lat BETWEEN :south AND :north AND r.lon BETWEEN :west AND :east
                 AND coalesce(p.held, 0) = 0 {valid}"""


def _markers(db: sqlite3.Connection, drives: dict[int, str], one: bool, box: Bounds,
             kinds: frozenset[str], limit: int) -> Iterator[_Marker]:
    if not drives:
        return
    order = {n: i for i, n in enumerate(drives)}
    entries = {entry.name: (i, entry) for i, entry in enumerate(streams.declared())}
    columns = isqrt(limit)
    left, bottom = lonlat_to_tile_frac(box.south, box.west, 0)
    right, top = lonlat_to_tile_frac(box.north, box.east, 0)
    params = dict(south=box.south, west=box.west, north=box.north, east=box.east,
                  cols=columns, rows=limit // columns, left=left, top=top,
                  width=right - left, height=bottom - top)
    if one:
        params["drive"] = next(iter(drives))
    layers = {f"kind{i}": name for i, name in enumerate(sorted(kinds))}
    params.update(layers)
    names = ", ".join(":" + name for name in layers)
    ranges = _ranges(box)
    for table in ("event", "candidate", "state"):
        sql = _places(table, one, names)
        pending = table == "candidate"
        for low, high in ranges:
            rows = db.execute(sql, dict(params, lo=low, hi=high))
            for n, stream, name, lat, lon, at, layer, x, y, *position in rows:
                if n not in drives or name not in entries:
                    continue
                rank, entry = entries[name]
                key = order[n], rank, pending, tuple(position)
                if pending:
                    part, _, _, identity, slot = position
                    lookup = n, stream, part, identity, slot
                else:
                    lookup = n, stream, position[0]
                yield _Marker(key, (x, y), lat, lon, at, layer, drives[n], entry,
                              not pending, lookup)


def _merge(cells: dict[tuple[int, int], _Marker], marker: _Marker) -> None:
    # A cell index visits nearby points together, not necessarily in the folder's order.
    first = cells.get(marker.cell)
    if first is None:
        cells[marker.cell] = marker
    elif marker.order < first.order:
        marker.count += first.count
        cells[marker.cell] = marker
    else:
        first.count += marker.count


def area(store: Survey, box: Bounds, *, layers: frozenset[str] | None = None,
         session: str | None = None, limit: int = 2000) -> Area:
    """Read the markers in a box, merging neighbours only when they exceed the limit."""
    if not isinstance(box, Bounds) or not (
            codec.latitude(box.south) < codec.latitude(box.north)
            and codec.longitude(box.west) < codec.longitude(box.east)):
        raise ValueError("invalid bounds")
    allowed = frozenset(streams.layers())
    kinds = frozenset(layers or allowed)
    if not kinds <= allowed:
        raise ValueError("unknown layer")
    limit = min(codec.integer(limit, low=1), 2000)

    with _snapshot(store, session) as (db, drives):
        kept = []
        cells = {}
        total = 0
        south, west, north, east = 90, 180, -90, -180
        for marker in _markers(db, drives, session is not None, box, kinds, limit):
            south, west = min(south, marker.lat), min(west, marker.lon)
            north, east = max(north, marker.lat), max(east, marker.lon)
            total += 1
            if total <= limit:
                kept.append(marker)
                continue
            if total == limit + 1:
                for prior in kept:
                    _merge(cells, prior)
                kept.clear()
            _merge(cells, marker)
        if cells:
            kept = list(cells.values())
        kept.sort(key=attrgetter("order"))
        points = tuple(marker.point(db) for marker in kept)
        bounds = Bounds(south, west, north, east) if total else None
        return Area(points, total, total - len(points), bounds)


def history(store: Survey, stream: Stream, key: str, *, before: float | None = None,
            limit: int = 500) -> list[Seen]:
    """Read settled events for one key, newest first, with undated rows last."""
    survey_rows.check_stream(stream)
    if not survey_rows.is_text(key) or not key:
        raise ValueError("expected a nonempty text key")
    limit = codec.integer(limit, 1, 50000)
    params = (stream.name, key)
    cutoff = ""
    if before is not None:
        params += (codec.epoch(before),)
        cutoff = " AND r.at < ?"
    sql = ("SELECT r.session, r.ord, r.at, CAST(r.body AS BLOB)"
           " FROM event AS r INDEXED BY event_key"
           " LEFT JOIN part p ON p.session = r.session AND p.idx = r.part"
           " WHERE r.stream = (SELECT n FROM stream WHERE name = ?) AND r.key = ?"
           " AND coalesce(p.held, 0) = 0" + cutoff + " ORDER BY r.at DESC, r.id DESC")
    with _snapshot(store, None) as (db, drives):
        seen = []
        if not drives:
            return seen
        for n, number, at, body in db.execute(sql, params):
            if n in drives and (row := survey_rows.object_of(body)) is not None:
                seen.append(Seen(drives[n], number, at, row))
                if len(seen) == limit:
                    break
        return seen
