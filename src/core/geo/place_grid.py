"""Private comparison of authorized, saved receiver measurements.

The resolver binds each coverage Place to its original reading, reviewed band
and independent visit (links.session). It supplies the receiver fix and clock,
including any approved earlier-fix join. Only share() produces public fields.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
import math

from ..field import codec
from ..field.observation import Observation
from ..field.sdr import SpectrumBin
from ..toolkit.coverage_grid import CoverageSample, GridCell, build_grid
from ..toolkit.survey_log import Interval
from .place_measure import validate_plan_geometry
from .place_privacy import CoverageReview, MapAccess, MapProjection, _rows
from .place_record import Geometry, Place


@dataclass(frozen=True, slots=True, repr=False)
class GridReading:
    """One source row. Set quiet only for a confirmed quiet dwell.

    A spectrum bin has no intrinsic calibration or channel assignment. Supply
    both from the saved recording via the coverage Place. Uncertainty is in
    the signal scale, separate from positional accuracy.
    """

    place: Place
    band: str
    reading: Observation | SpectrumBin | Interval | None
    quiet: bool = False
    uncertainty: float | None = None

    def __post_init__(self):
        p, row = self.place, self.reading
        codec.identifier(self.band)
        codec.boolean(self.quiet)
        if self.uncertainty is not None:
            codec.nonnegative(self.uncertainty)
        if (p.seen["kind"] != "coverage" or p.source.family not in ("survey", "spectrum")
                or p.position.role != "receiver" or not p.links.session):
            raise ValueError("Expected a saved receiver visit")
        channel = codec.integer(p.seen.get("channel"), 1)
        scale = codec.choice("dBm", "dBFS")(p.seen.get("scale"))
        if isinstance(row, Observation):
            if (p.source.family != "survey" or scale != "dBm" or row.channel != channel
                    or (row.band and row.band != self.band)):
                raise ValueError("Survey measurement does not match the selection")
            if row.rssi is not None:
                codec.rssi(row.rssi)
        elif isinstance(row, SpectrumBin):
            if p.source.family != "spectrum":
                raise ValueError("Expected a spectrum recording")
            codec.number(row.power_db)
        elif isinstance(row, Interval):
            if row.channel != channel:
                raise ValueError("Interval channel does not match")
        elif row is not None:
            raise ValueError("Unknown coverage reading")
        if self.quiet and not (isinstance(row, Interval) and row.state == "dwell"
                               or row is None and p.seen.get("dwellMs")):
            raise ValueError("Quiet requires a recorded dwell")

    @property
    def signal(self) -> float | None:
        if isinstance(self.reading, Observation):
            return self.reading.rssi
        if isinstance(self.reading, SpectrumBin):
            return self.reading.power_db
        return None

    @property
    def state(self) -> str:
        if self.quiet:
            return "quiet"
        if isinstance(self.reading, Interval) and self.reading.state == "missing":
            return "downtime"
        return "missing_signal" if self.signal is None else "signal"


@dataclass(frozen=True, slots=True, repr=False)
class VisitSummary:
    visit: str
    measured_fraction: float
    samples: int
    quiet_samples: int
    missing_signal: int
    downtime: int
    unplaced: int
    untimed: int

    @property
    def unknown_fraction(self) -> float:
        return 1 - self.measured_fraction


@dataclass(frozen=True, slots=True, repr=False)
class Comparison:
    resolution_deg: float
    bucket_s: int
    cells: tuple[GridCell, ...]
    visits: tuple[VisitSummary, ...]


def _inside(ring, x, y):
    crossings = 0
    for (a, b), (c, d) in pairwise(ring):
        if (b > y) != (d > y) and x < a + (c - a) * (y - b) / (d - b):
            crossings += 1
    return crossings % 2


def _clip(ring, axis, bound, lower):
    """Clip one closed ring against one side of a grid cell."""
    result = []
    for a, b in pairwise(ring):
        start = a[axis] >= bound if lower else a[axis] <= bound
        end = b[axis] >= bound if lower else b[axis] <= bound
        if start != end:
            t = (bound - a[axis]) / (b[axis] - a[axis])
            other = a[1 - axis] + t * (b[1 - axis] - a[1 - axis])
            result.append((bound, other) if axis == 0 else (other, bound))
        if end:
            result.append(b)
    if result:
        result.append(result[0])
    return result


def _area(ring):
    if not ring:
        return 0.0
    x, y = ring[0]
    return abs(math.fsum((a - x) * (d - y) - (c - x) * (b - y)
                         for (a, b), (c, d) in pairwise(ring))) / 2


def _latitude(lat):
    return math.sin(math.radians(lat))


class _Footprint:
    """Estimate fractions in cylindrical equal-area coordinates.

    Join projected vertices with straight edges. This is a grid estimate for
    regional plans, independent of screen zoom. Use half-open bounds like the
    grid, with south and west included. Only occupied cells need clipping.
    """

    def __init__(self, area: Geometry):
        polygon = validate_plan_geometry(area)
        if polygon.type != "Polygon":
            raise ValueError("Select a polygon for coverage")
        self.origin = polygon.coordinates[0][0][0]
        self.rings = tuple(tuple((self.x(lon), _latitude(lat)) for lon, lat in ring)
                           for ring in polygon.coordinates)
        xs = [x for ring in self.rings for x, _ in ring]
        self.total = _area(self.rings[0]) - math.fsum(map(_area, self.rings[1:]))
        if max(xs) - min(xs) >= 180 or self.total <= 0:
            raise ValueError("Select a regional area narrower than 180 degrees")

    def x(self, lon):
        return math.remainder(lon - self.origin, 360)

    def contains(self, lon, lat):
        x, y = self.x(lon), _latitude(lat)
        return _inside(self.rings[0], x, y) and not any(
            _inside(hole, x, y) for hole in self.rings[1:])

    def fraction(self, cell, step):
        south = cell.lat_index * step - 90
        west = self.x((cell.lon_index + 0.5) * step - 180) - step / 2
        bounds = ((0, west, True), (0, west + step, False),
                  (1, _latitude(south), True), (1, _latitude(south + step), False))
        parts = []
        for ring in self.rings:
            for axis, bound, lower in bounds:
                ring = _clip(ring, axis, bound, lower)
            parts.append(_area(ring))
        return max(0, parts[0] - math.fsum(parts[1:])) / self.total


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class GridSelection:
    """Choose a single comparable layer and an ordered set of saved visits."""

    area: Geometry
    visits: tuple[str, ...]
    band: str
    channel: int
    scale: str

    def __post_init__(self):
        codec.identifier(self.band)
        codec.integer(self.channel, 1)
        codec.choice("dBm", "dBFS")(self.scale)
        if type(self.visits) is not tuple or not 1 <= len(self.visits) <= 100_000:
            raise ValueError("Select saved visits")
        for visit in self.visits:
            codec.text(visit, 128)
            if not visit.strip():
                raise ValueError("Missing visit")
        if len(set(self.visits)) != len(self.visits):
            raise ValueError("Repeated visit")

    def _select(self, readings, footprint, excluded, credits, evidence=()):
        if len(readings) + len(evidence) > 100_000:
            raise ValueError("Too many records for one grid")
        unique = {}
        for item in readings:
            if unique.setdefault(item.place.id, item) != item:
                raise ValueError("Conflicting readings for one source row")
        visits = set(self.visits)
        places = [r.place for r in unique.values()]
        places.extend(evidence)
        for p in _rows(places, frozenset(excluded), frozenset(credits)):
            row = unique.get(p.id)
            if (row is None or p.links.session not in visits or row.band != self.band
                    or p.seen["channel"] != self.channel or p.seen["scale"] != self.scale
                    or p.position.state == "withheld"):
                continue
            point = p.position.geometry
            if point is None or (point.type == "Point" and footprint.contains(*point.coordinates)):
                yield row

    def compare(self, readings: Sequence[GridReading], *, resolution_deg: float = 0.1,
                bucket_s: int = 3600, excluded: Iterable[str] = (), credits: Iterable[str] = (),
                evidence: Sequence[Place] = ()) -> Comparison:
        """Private server data. Include original contributors for joined fixes.

        Unplaced counts are for the selected visits because they cannot be
        assigned to an area. Untimed rows never borrow the receipt clock.
        """
        footprint = _Footprint(self.area)
        codec.number(resolution_deg, 1e-9, 90)
        if 180 / resolution_deg != round(180 / resolution_deg):
            raise ValueError("Resolution must divide 180 degrees")
        counts = defaultdict(Counter)
        samples = []
        for row in self._select(readings, footprint, excluded, credits, evidence):
            p = row.place
            count = counts[p.links.session]
            point, stamp = p.position.geometry, p.time.observedUtcMs
            if point is None:
                count["unplaced"] += 1
            if stamp is None:
                count["untimed"] += 1
            if row.state in ("downtime", "missing_signal"):
                count[row.state] += 1
            elif point is not None and stamp is not None:
                lon, lat = point.coordinates
                samples.append(CoverageSample(p.links.session, p.source.family, stamp / 1000,
                                              lat, lon, self.channel, self.scale, row.signal,
                                              row.uncertainty))
        grid = build_grid(tuple(samples), resolution_deg=resolution_deg, bucket_s=bucket_s)
        fractions = defaultdict(list)
        for cell in grid.cells:
            fraction = footprint.fraction(cell, resolution_deg)
            for visit in cell.visit_coverage:
                fractions[visit.visit].append(fraction)
                counts[visit.visit]["samples"] += visit.samples
                counts[visit.visit]["quiet"] += visit.quiet_samples
        summaries = []
        for visit in self.visits:
            c = counts[visit]
            summaries.append(VisitSummary(
                visit, min(1.0, math.fsum(fractions[visit])), c["samples"], c["quiet"],
                c["missing_signal"], c["downtime"], c["unplaced"], c["untimed"]))
        return Comparison(resolution_deg, bucket_s, grid.cells, tuple(summaries))

    def share(self, readings: Sequence[GridReading], *, access: MapAccess,
              review: CoverageReview, context: str = "file", excluded: Iterable[str] = (),
              credits: Iterable[str] = ()) -> dict:
        """Rebin only reviewed measurements that survive the current selection."""
        codec.choice("file", "picture", "remote")(context)
        excluded, credits = frozenset(excluded), frozenset(credits)
        rows = self._select(readings, _Footprint(self.area), excluded, credits)
        places = [row.place for row in rows
                  if row.state in ("quiet", "signal")
                  and row.place.position.geometry and row.place.time.observedUtcMs is not None
                  and review.bands.get(row.place.id) == self.band]
        view = MapProjection(access, places, excluded=excluded, credits=credits, coverage=review)
        return view.project(access, context)
