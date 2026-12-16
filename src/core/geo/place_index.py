"""Disposable point index for one authorized local map document.

The host supplies a MapProjection for each authorized batch of this selection.
On each read, current() must check the live reveal grant and source revision
and return fresh MapAccess, or None on revocation. Close on detach or lock.
Panning changes cell handles but leaves the GL source intact. Replace the
index when the source changes in place.
"""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import batched, islice
from operator import attrgetter
from secrets import token_hex
from threading import Lock

from ..field.codec import integer, latitude, longitude, number, pattern
from ..map_tiles import MAX_ZOOM, lonlat_to_tile_frac
from .place_privacy import MapAccess, MapProjection

MAX_ROWS = 100_000
MAX_SYMBOLS = 2_000
MAX_PAGE = 200
_BATCH = 1024
_GRID = 128
_LAT_LIMIT = 85.05112878
_DENIED = "This map selection is no longer available."
_key = pattern(r"[0-9a-f]{64}")
_stamp = attrgetter("stamp")
_id = attrgetter("id")


def _check_cancelled(cancelled):
    if cancelled and cancelled():
        raise CancelledError


def _bin(value, size):
    return max(0, min(int(value * size), size - 1))


@dataclass(frozen=True, slots=True, repr=False)
class _Row:
    id: str
    kind: str
    role: str
    state: str
    stamp: float
    lon: float | None = None
    lat: float | None = None
    x: float | None = None
    y: float | None = None

    @classmethod
    def read(cls, row):
        common = _key(row["id"]), row["kind"], row["role"]
        state = row["state"]
        if state == "withheld":
            return cls(*common, state, -1)
        observed = row.get("observedUtcMs")
        stamp = -1 if observed is None else number(observed, 0, 253402300799999)
        if state != "placed":
            return cls(*common, state, stamp)
        if row["role"] == "aggregate":
            return cls(*common, "aggregate", stamp)
        geometry = row["geometry"]
        if geometry["type"] != "Point":
            return cls(*common, "non_point", stamp)
        lon, lat = geometry["coordinates"]
        lon, lat = longitude(lon), latitude(lat)
        if abs(lat) > _LAT_LIMIT:
            return cls(*common, "clipped", stamp)
        # Give the date line a single grid address, preserving each original longitude.
        x, y = lonlat_to_tile_frac(lat, -180 if lon == 180 else lon, 0)
        return cls(*common, state, stamp, lon, lat, x, y)

    def fields(self):
        row = dict(id=self.id, kind=self.kind, role=self.role)
        if self.stamp >= 0:
            row["observedUtcMs"] = self.stamp
        if self.state == "placed":
            row.update(lon=self.lon, lat=self.lat)
        return row

    def cell(self, size):
        return _bin(self.x, size), _bin(self.y, size)


@dataclass(slots=True, repr=False)
class _Selection:
    revision: str
    rows: list[_Row]
    points: list[_Row] = field(default_factory=list)
    by_id: dict[str, _Row] = field(default_factory=dict)
    grid: dict[tuple[int, int], list[_Row]] = field(default_factory=lambda: defaultdict(list))
    members: dict[str, list[_Row]] = field(default_factory=dict)
    streamed: bool = False


def _visible(grid, bbox, cancelled):
    south, west, north, east = bbox
    if (latitude(south) >= latitude(north) or longitude(west) == longitude(east)
            or (west, east) == (180, -180)):
        raise ValueError("Empty map bounds")
    left, bottom = lonlat_to_tile_frac(south, west, 0)
    right, top = lonlat_to_tile_frac(north, east, 0)
    first, last = _bin(left, _GRID), _bin(right, _GRID)
    if west > east:
        columns = set(range(first, _GRID)) | set(range(last + 1))
    else:
        columns = set(range(first, last + 1))
    if east == 180:
        columns.add(0)
    result = []
    for y in range(_bin(top, _GRID), _bin(bottom, _GRID) + 1):
        _check_cancelled(cancelled)
        for x in columns:
            for row in grid.get((x, y), ()):
                if not south <= row.lat <= north:
                    continue
                lon = row.lon
                if west > east:
                    inside = lon >= west or lon <= east
                else:
                    inside = west <= lon <= east or (
                        abs(lon) == 180 and (west == -180 or east == 180))
                if inside:
                    result.append(row)
    return result, (right - left if west < east else 1 + right - left), bottom - top


def _statistics(key, x, y, group):
    counts = Counter((r.kind, r.role) for r in group)
    times = [r.stamp for r in group if r.stamp >= 0]
    lons = [-180 if r.lon == 180 else r.lon for r in group]
    lats = [r.lat for r in group]
    return dict(id=key, x=x, y=y, count=len(group),
                bounds=[min(lats), min(lons), max(lats), max(lons)],
                time=[min(times), max(times)] if times else None,
                groups=[dict(kind=k, role=r, count=n) for (k, r), n in sorted(counts.items())])


class PlaceIndex:
    """Index the authorized stream in cursor order, independent of clock order."""

    def __init__(self, access: MapAccess, *, current: Callable[[], MapAccess | None]):
        if not (access.local is True and access.role == "operator" and access.user
                and access.document and access.session and access.audience):
            raise PermissionError(_DENIED)
        self._access = access
        self._current = current
        self._lock = Lock()
        self._generation = 0
        self._layers: dict[tuple[str, str], list[_Row]] = {}
        self._ids: set[str] = set()
        self._cursor = self._dropped = 0
        self._selection: _Selection | None = None

    def close(self) -> None:
        with self._lock:
            self._generation += 1
            self._current = None
            self._selection = None
            self._layers = {}
            self._ids = set()

    def _check(self, access):
        current = self._current
        if access != self._access or current is None:
            raise PermissionError(_DENIED)
        if current() != access:
            self.close()
            raise PermissionError(_DENIED)

    def _begin(self, access):
        self._check(access)
        with self._lock:
            self._generation += 1
            return self._generation

    @contextmanager
    def _publish(self, access, generation, cancelled):
        _check_cancelled(cancelled)
        self._check(access)
        with self._lock:
            if generation != self._generation:
                raise CancelledError
            yield

    def _selected(self, access, revision):
        self._check(access)
        selection = self._selection
        if selection is None or selection.revision != revision:
            raise PermissionError(_DENIED)
        return selection

    def append(self, access: MapAccess, projection: MapProjection, *, cursor=0, next_cursor=None,
               dropped=0, cancelled=None) -> None:
        """Accept one projected batch. Physical rows may yield zero or many places.

        Supply the source cursor pair and dropped count when they differ from
        the projected record count. Skipped cursor spans count as lost too.
        """
        generation = self._begin(access)
        _check_cancelled(cancelled)
        integer(cursor, self._cursor)
        integer(dropped)
        rows = projection.project(access, "revealed")["rows"]
        if len(self._ids) + len(rows) > MAX_ROWS:
            raise ValueError("Oversized map selection")
        if next_cursor is None:
            next_cursor = cursor + len(rows) + dropped
        integer(next_cursor, cursor + dropped + bool(rows))
        additions = defaultdict(list)
        ids = set()
        for batch in batched(rows, _BATCH):
            _check_cancelled(cancelled)
            for item in batch:
                row = _Row.read(item)
                if row.id in ids or row.id in self._ids:
                    raise ValueError("Duplicate map row")
                ids.add(row.id)
                additions[row.kind, row.role].append(row)
        layers = self._layers.copy()
        for layer, extra in additions.items():
            layers[layer] = sorted(layers.get(layer, []) + extra, key=_stamp)
        with self._publish(access, generation, cancelled):
            self._selection = None
            self._layers = layers
            self._ids.update(ids)
            self._dropped += cursor - self._cursor + dropped
            self._cursor = next_cursor

    def select(self, access: MapAccess, *, kinds=None, roles=None, start=None, end=None,
               cancelled=None) -> dict:
        """Start a filtered revision. Time limits include both observed UTC endpoints."""
        generation = self._begin(access)
        _check_cancelled(cancelled)
        low = 0 if start is None else number(start, 0)
        if start is None and end is None:
            low = -1  # Include unknown times only in an unrestricted interval.
        high = float("inf") if end is None else number(end, max(0, low))
        rows = []
        for (kind, role), layer in self._layers.items():
            if kinds is not None and kind not in kinds:
                continue
            if roles is not None and role not in roles:
                continue
            first = bisect_left(layer, low, key=_stamp)
            last = bisect_right(layer, high, key=_stamp)
            rows.extend(layer[first:last])
        rows.sort(key=_id)
        selection = _Selection(token_hex(16), rows)
        states = Counter()
        for batch in batched(rows, _BATCH):
            _check_cancelled(cancelled)
            for row in batch:
                states[row.state] += 1
                if row.state == "placed":
                    selection.points.append(row)
                    selection.by_id[row.id] = row
                    selection.grid[row.cell(_GRID)].append(row)
        with self._publish(access, generation, cancelled):
            self._selection = selection
            cursor, dropped = self._cursor, self._dropped
        return dict(revision=selection.revision, cursor=cursor, dropped=dropped,
                    total=len(rows), points=len(selection.points), withheld=states["withheld"],
                    clipped=states["clipped"], aggregate=states["aggregate"],
                    nonPoint=states["non_point"],
                    unplaced=sum(n for state, n in states.items() if state not in
                                 ("placed", "clipped", "withheld", "aggregate", "non_point")))

    def chunks(self, access: MapAccess, revision: str, *, cancelled=None) -> Iterator[dict]:
        """Share one GL stream for symbols and density. Reselect after interruption."""
        _check_cancelled(cancelled)
        selection = self._selected(access, revision)
        with self._lock:
            if selection.streamed:
                raise ValueError("Point stream already started for this selection")
            selection.streamed = True
            total = len(selection.points)
        # A suspended iterator must not keep the entire selection alive on close.
        del selection
        for offset in range(0, total, MAX_PAGE):
            _check_cancelled(cancelled)
            batch = self._selected(access, revision).points[offset:offset + MAX_PAGE]
            data = [r.fields() for r in batch]
            self._selected(access, revision)
            yield dict(revision=revision, offset=offset, total=total, points=data)

    def view(self, access: MapAccess, revision: str, bbox, *, zoom: int, canvas=False,
             cancelled=None) -> dict:
        """Use south, west, north, east and XYZ zoom. Canvas and overflow share cells."""
        generation = self._begin(access)
        selection = self._selected(access, revision)
        _check_cancelled(cancelled)
        level = integer(zoom, 0, MAX_ZOOM) + 3
        visible, width, height = _visible(selection.grid, bbox, cancelled)
        overflow = len(visible) > MAX_SYMBOLS
        members = {}
        cells = []
        if canvas or overflow:
            # Allow a partial cell at each edge, including the split date line.
            while (int(width * 2**level) + 2) * (int(height * 2**level) + 2) > MAX_SYMBOLS:
                level -= 1
            groups = defaultdict(list)
            for batch in batched(visible, _BATCH):
                _check_cancelled(cancelled)
                for row in batch:
                    groups[row.cell(1 << level)].append(row)
            for (x, y), group in sorted(groups.items()):
                key = token_hex(16)
                group.sort(key=_id)
                members[key] = group
                cells.append(_statistics(key, x, y, group))
        with self._publish(access, generation, cancelled):
            selection.members = members
        return dict(revision=revision, count=len(visible), overflow=overflow,
                    cells=cells, level=level)

    def page(self, access: MapAccess, revision: str, *, offset=0, limit=MAX_PAGE,
             cell: str | None = None) -> dict:
        """Page the filtered table or one current cell in opaque ID order."""
        selection = self._selected(access, revision)
        integer(offset)
        integer(limit, 1, MAX_PAGE)
        rows = selection.rows if cell is None else selection.members.get(cell)
        if rows is None:
            raise ValueError("Unknown map cell")
        data = [dict(r.fields(), state=r.state) for r in rows[offset:offset + limit]]
        latest = self._selected(access, revision)
        if cell is not None and latest.members.get(cell) is not rows:
            raise ValueError("Unknown map cell")
        return dict(revision=revision, offset=offset, total=len(rows), rows=data)

    def resolve(self, access: MapAccess, revision: str, ids: Iterable[str]) -> dict:
        """Resolve one page of GL leaves, preserving the renderer's order."""
        points = self._selected(access, revision).by_id
        keys = list(islice(ids, MAX_PAGE + 1))
        if len(keys) > MAX_PAGE or any(key not in points for key in keys):
            raise ValueError("Invalid map members")
        rows = [dict(points[key].fields(), state="placed") for key in keys]
        self._selected(access, revision)
        return dict(revision=revision, rows=rows)
