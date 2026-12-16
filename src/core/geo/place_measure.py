"""Approximate ground measurements on a sphere of radius 6,371,008.8 m.

Use private WGS84 Geometry records in longitude, latitude degrees. Each leg
follows the shorter great-circle arc across either spelling of the date line.
Bearings run clockwise from true north in [0, 360), undefined at a start pole.
Rings enclose the smaller side regardless of winding. The first is the shell.
Holes subtract area and their edges are excluded from the outer perimeter.

Limit drawn plans to 512 positions including closures for pairwise checks.
Reject legs within 1e-6 radians of antipodal and treat points within 1e-10
radians (about 0.6 mm) as touching. No display projection or altitude enters
these estimates.
"""

from dataclasses import dataclass
from itertools import combinations, pairwise
import math

from .place_record import Geometry


EARTH_RADIUS_M = 6_371_008.8
MAX_VERTICES = 512
_EPS = 1e-10
_Vector = tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class LineMeasurement:
    length_m: float
    initial_bearing_deg: float | None


@dataclass(frozen=True, slots=True)
class PolygonMeasurement:
    area_m2: float
    perimeter_m: float


def _vector(point) -> _Vector:
    lon, lat = map(math.radians, point)
    return math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    x, y, z = a
    u, v, w = b
    return y * w - z * v, z * u - x * w, x * v - y * u


def _sub(a, b):
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


@dataclass(frozen=True, slots=True, repr=False)
class _Arc:
    start: _Vector
    end: _Vector
    normal: _Vector
    angle: float

    @classmethod
    def between(cls, a, b):
        # Taking the difference first retains precision on short legs.
        axis = _cross(a, _sub(b, a))
        sine = math.hypot(*axis)
        angle = math.atan2(sine, _dot(a, b))
        if angle <= _EPS:
            raise ValueError("Coincident vertices")
        if math.pi - angle <= 1e-6:
            raise ValueError("Ambiguous near-antipodal leg")
        return cls(a, b, tuple(x / sine for x in axis), angle)

    def side(self, p):
        return _dot(self.normal, _sub(p, self.start))

    def spans(self, p):
        return (_dot(_cross(self.start, p), self.normal) >= -_EPS
                and _dot(_cross(p, self.end), self.normal) >= -_EPS)

    def intersects(self, other):
        a, b = self.side(other.start), self.side(other.end)
        c, d = other.side(self.start), other.side(self.end)
        if (abs(a) <= _EPS and self.spans(other.start)
                or abs(b) <= _EPS and self.spans(other.end)
                or abs(c) <= _EPS and other.spans(self.start)
                or abs(d) <= _EPS and other.spans(self.end)):
            return True
        # The two great circles meet twice. Opposite crossing directions
        # select the same intersection on both short arcs.
        return a * b < 0 and c * d < 0 and a * c < 0


def _path(points) -> tuple[_Arc, ...]:
    arcs = tuple(_Arc.between(a, b) for a, b in pairwise(map(_vector, points)))
    closed = points[0] == points[-1]
    for (i, a), (j, b) in combinations(enumerate(arcs), 2):
        seam = closed and i == 0 and j == len(arcs) - 1
        if j == i + 1 or seam:
            if _dot(a.normal, b.normal) >= 0:
                continue
            if (abs(a.side(b.start if seam else b.end)) <= _EPS
                    or abs(b.side(a.end if seam else a.start)) <= _EPS):
                raise ValueError("Adjacent legs double back")
        elif a.intersects(b):
            raise ValueError("Path crosses or touches itself")
    return arcs


def _length(arcs):
    return EARTH_RADIUS_M * math.fsum(edge.angle for edge in arcs)


def _bearing(first, second):
    lon, lat = first
    end_lon, end_lat = second
    if abs(lat) == 90:
        return None
    delta = math.remainder(end_lon - lon, 360)
    if delta == 0 or abs(end_lat) == 90:
        return 0.0 if end_lat > lat else 180.0
    if abs(delta) == 180:
        return 0.0 if lat + end_lat > 0 else 180.0
    delta = math.radians(delta)
    parallel = math.cos(math.radians(end_lat))
    east = parallel * math.sin(delta)
    north = (math.sin(math.radians(end_lat - lat))
             + 2 * math.sin(math.radians(lat)) * parallel * math.sin(delta / 2) ** 2)
    degrees = math.degrees(math.atan2(east, north)) % 360
    return 0.0 if degrees == 360 else degrees


def _solid_angle(ring, pole):
    """Sum signed spherical triangles from the antipode of pole, in steradians.

    The sum differs by a full sphere when pole is inside. Using chord
    differences keeps both the determinant and denominator stable for
    metre-scale triangles.
    """
    opposite = tuple(-x for x in pole)

    def triangle(edge):
        a, b = _sub(edge.start, pole), _sub(edge.end, pole)
        # The triple product is unchanged by subtracting any multiple
        # of the pole from either vertex. Use the nearer reference.
        chord = _sub(edge.end, edge.start)
        a_near = _sub(edge.start, opposite) if _dot(edge.start, pole) < 0 else a
        return 2 * math.atan2(-_dot(pole, _cross(a_near, chord)), _dot(a, b))

    return math.fsum(triangle(edge) for edge in ring)


def _area(ring):
    # A fan from a vertex is singular if its antipode lies on the boundary.
    for anchor in ring:
        opposite = tuple(-x for x in anchor.start)
        if not any(abs(edge.side(opposite)) <= _EPS and edge.spans(opposite) for edge in ring):
            break
    else:
        raise ValueError("Ambiguous antipodal ring")
    angle = abs(math.remainder(_solid_angle(ring, opposite), 4 * math.pi))
    if angle <= _EPS ** 2 or math.tau - angle <= _EPS:
        raise ValueError("Degenerate or hemispherical ring")
    return angle * EARTH_RADIUS_M ** 2


def _contains(ring, point):
    return abs(_solid_angle(ring, point)) > math.tau


def _polygon(rings):
    shell, *holes = rings
    for first, second in combinations(rings, 2):
        if any(a.intersects(b) for a in first for b in second):
            raise ValueError("Polygon boundaries touch or cross")
    for hole in holes:
        if not _contains(shell, hole[0].start):
            raise ValueError("Hole outside polygon")
        if any(_contains(other, hole[0].start) for other in holes if other is not hole):
            raise ValueError("Nested holes")
    area = _area(shell) - math.fsum(_area(hole) for hole in holes)
    if area <= 0:
        raise ValueError("Empty polygon")
    return PolygonMeasurement(area, _length(shell))


def measure(geometry: Geometry | dict) -> LineMeasurement | PolygonMeasurement:
    """Measure a LineString or Polygon. Raise ValueError for invalid plans."""
    shape = Geometry.from_json(geometry)
    if shape.type == "LineString":
        if len(shape.coordinates) > MAX_VERTICES:
            raise ValueError("Too many plan vertices")
        legs = _path(shape.coordinates)
        return LineMeasurement(_length(legs), _bearing(*shape.coordinates[:2]))
    if shape.type == "Polygon":
        if sum(map(len, shape.coordinates)) > MAX_VERTICES:
            raise ValueError("Too many plan vertices")
        return _polygon(tuple(_path(ring) for ring in shape.coordinates))
    raise ValueError("Expected a line or polygon")


def validate_plan_geometry(geometry: Geometry | dict) -> Geometry:
    """Return an immutable waypoint, route or area for private local round trips."""
    shape = Geometry.from_json(geometry)
    if shape.type != "Point":
        measure(shape)
    return shape
