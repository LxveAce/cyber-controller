"""Read a private MVT v2 payload from a local MBTiles or PMTiles pack.

The caller owns pack access, compression metadata and audience checks. Both
outputs contain precise geography. Only the fixed street style's layers and
supported names reach GL. Canvas coordinates are pixels in a 256 px XYZ tile,
origin at top left. Fill each polygon with its own holes using even-odd fill.
"""

from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise
import math
import re
import struct
import zlib


MAX_TILE_BYTES = 1 << 20
MAX_EXPANDED_BYTES = 4 << 20
MAX_LAYERS = 64
MAX_KEYS = 256
MAX_VALUES = 16_384
MAX_TILE_VALUES = 65_536
MAX_STRING_BYTES = 1024
MAX_FEATURES = 20_000
MAX_TAGS = 64
MAX_TILE_TAGS = 200_000
MAX_COMMANDS = 100_000
MAX_EXTENT = 65_536

_POINT, _LINE, _POLYGON = 1, 2, 3
_TYPES = {"roads": _LINE, "places": _POINT, "water": _POLYGON, "buildings": _POLYGON}
_DEFAULT = {
    "roads": {"layer": "roads", "label": "name"},
    "places": {"layer": "places", "label": "name"},
    "water": {"layer": "water"},
    "buildings": {"layer": "buildings"},
}
_XY = tuple[float, float]
_Path = tuple[_XY, ...]


class VectorTileError(ValueError):
    """A displayable refusal without input bytes, names or coordinates."""


@dataclass(frozen=True, slots=True, repr=False)
class Polygon:
    layer: str
    exterior: _Path
    holes: tuple[_Path, ...]


@dataclass(frozen=True, slots=True, repr=False)
class Label:
    text: str
    x: float
    y: float


@dataclass(frozen=True, slots=True, repr=False)
class CanvasTile:
    lines: tuple[_Path, ...]
    polygons: tuple[Polygon, ...]
    labels: tuple[Label, ...]


@dataclass(frozen=True, slots=True, repr=False)
class VectorTile:
    gl_bytes: bytes
    canvas: CanvasTile
    layers: dict[str, tuple[str, ...]]
    losses: dict[str, int]


def _identifier(text: str) -> str:
    if (type(text) is not str or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}", text)
            or text in {"__proto__", "prototype", "constructor"}
            or re.search(r"(?:javascript|vbscript|data|file|https?):", text, re.I)):
        raise VectorTileError("Unsafe layer or field name")
    return text


def validate_mapping(mapping: dict, schema: dict | None = None) -> dict[str, dict[str, str]]:
    """Bind local roles to source fields, e.g. {'places': {'layer': 'towns', 'label': 'en'}}.

    At pack review pass the pack-wide index of fields by layer as schema.
    Individual tiles may lack any of those layers or tags. Roads may omit
    the label binding for geometry alone.
    """
    if type(mapping) is not dict or not 1 <= len(mapping) <= len(_TYPES):
        raise VectorTileError("Expected a street layer mapping")
    if schema is not None and type(schema) is not dict:
        raise VectorTileError("Expected a layer schema")
    result = {}
    sources = set()
    for role, spec in mapping.items():
        if (role not in _TYPES or type(spec) is not dict or len(spec) > 2
                or "layer" not in spec or spec.keys() - {"layer", "label"}):
            raise VectorTileError("Unsupported layer mapping")
        source = _identifier(spec["layer"])
        if source in sources:
            raise VectorTileError("Duplicate source layer mapping")
        if schema is not None:
            if source not in schema:
                raise VectorTileError("Missing mapped layer")
            if (type(schema[source]) not in (dict, list, tuple, set, frozenset)
                    or len(schema[source]) > MAX_KEYS):
                raise VectorTileError("Invalid mapped layer fields")
        sources.add(source)
        result[role] = {"layer": source}
        if role == "places" or "label" in spec:
            if _TYPES[role] == _POLYGON or "label" not in spec:
                raise VectorTileError("Missing or unsupported label field")
            label = _identifier(spec["label"])
            if schema is not None and label not in schema[source]:
                raise VectorTileError("Missing mapped label field")
            result[role]["label"] = label
    return result


def _payload(data: bytes, compression: str) -> bytes:
    if type(data) is not bytes or not 0 < len(data) <= MAX_TILE_BYTES:
        raise VectorTileError("Empty or oversized vector tile")
    if compression == "auto":
        compression = "gzip" if data.startswith(b"\x1f\x8b") else "raw"
    if compression == "raw":
        return data
    if compression != "gzip":
        raise VectorTileError("Unsupported vector tile compression")
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        raw = inflater.decompress(data, MAX_EXPANDED_BYTES + 1)
    except zlib.error:
        raise VectorTileError("Invalid gzip tile") from None
    if len(raw) > MAX_EXPANDED_BYTES or inflater.unconsumed_tail:
        raise VectorTileError("Vector tile expansion limit exceeded")
    if not inflater.eof or inflater.unused_data:
        raise VectorTileError("Incomplete gzip tile or trailing bytes")
    return raw


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0

    def __bool__(self):
        return self.offset < len(self.data)

    def number(self, bits=32) -> int:
        value = 0
        for shift in range(0, bits, 7):
            if not self:
                break
            byte = self.data[self.offset]
            self.offset += 1
            value |= (byte & 127) << shift
            if byte < 128:
                if value >= 1 << bits or (shift and not byte):
                    break
                return value
        raise VectorTileError("Invalid or truncated varint")

    def take(self, size: int) -> bytes:
        start = self.offset
        self.offset += size
        if self.offset > len(self.data):
            raise VectorTileError("Truncated vector field")
        return self.data[start:self.offset]

    def fields(self, allowed: set[int]):
        """Match complete protobuf tags including the wire type."""
        while self:
            tag = self.number()
            if tag not in allowed:
                raise VectorTileError("Unexpected vector field or wire type")
            wire = tag & 7
            if wire == 0:
                value = self.number(64)
            elif wire == 2:
                value = self.take(self.number())
            else:
                value = self.take(4 if wire == 5 else 8)
            yield tag, value


def _text(data: bytes) -> str:
    if len(data) > MAX_STRING_BYTES:
        raise VectorTileError("Vector string too long")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise VectorTileError("Invalid UTF-8 in vector field") from None
    if (not text.isprintable()
            or re.search(r"[<>\\{}]|//|(?:javascript|vbscript|data|file|https?):", text, re.I)):
        raise VectorTileError("Unsafe vector text")
    return text


def _value(data: bytes) -> str | None:
    """Check every scalar, retaining only possible label text."""
    reader = _Reader(data)
    for tag, value in reader.fields({10, 21, 25, 32, 40, 48, 56}):
        if reader:
            raise VectorTileError("Multiple fields in vector value")
        if tag == 10:
            return _text(value)
        if tag in (21, 25) and not math.isfinite(struct.unpack("<f" if tag == 21 else "<d", value)[0]):
            raise VectorTileError("Non-finite vector value")
        if tag == 56 and value > 1:
            raise VectorTileError("Invalid boolean value")
        return None
    raise VectorTileError("Missing vector value")


@dataclass(slots=True, repr=False)
class _Layer:
    name: str
    extent: int
    keys: list[str]
    values: list[str | None]
    features: list[bytes]


@dataclass(slots=True)
class _Budget:
    features: int = MAX_FEATURES
    values: int = MAX_TILE_VALUES
    tags: int = MAX_TILE_TAGS
    commands: int = MAX_COMMANDS
    comparisons: int = 1_000_000


def _layer(data: bytes, budget: _Budget) -> _Layer:
    fields = {}
    keys, values, features = [], [], []
    for tag, value in _Reader(data).fields({10, 18, 26, 34, 40, 120}):
        if tag == 18:
            budget.features -= 1
            if budget.features < 0:
                raise VectorTileError("Too many vector features")
            features.append(value)
        elif tag == 26:
            if len(keys) >= MAX_KEYS:
                raise VectorTileError("Too many layer keys")
            keys.append(_identifier(_text(value)))
        elif tag == 34:
            budget.values -= 1
            if len(values) >= MAX_VALUES or budget.values < 0:
                raise VectorTileError("Too many layer values")
            values.append(_value(value))
        elif tag in fields:
            raise VectorTileError("Duplicate layer field")
        else:
            fields[tag] = value
    if fields.keys() != {10, 40, 120}:
        raise VectorTileError("Missing layer name, extent or version")
    if fields[120] != 2:
        raise VectorTileError("Unsupported vector layer version")
    if not 1 <= fields[40] <= MAX_EXTENT:
        raise VectorTileError("Invalid vector layer extent")
    if len(set(keys)) != len(keys):
        raise VectorTileError("Duplicate layer key")
    return _Layer(_identifier(_text(fields[10])), fields[40], keys, values, features)


def _feature(data: bytes, layer: _Layer, label: str | None, budget: _Budget):
    fields = {}
    for tag, value in _Reader(data).fields({8, 18, 24, 34}):
        if tag in fields:
            raise VectorTileError("Duplicate feature field")
        fields[tag] = value
    if fields.get(24) not in (_POINT, _LINE, _POLYGON) or not fields.get(34):
        raise VectorTileError("Missing or invalid feature type or geometry")
    tags = _Reader(fields.get(18, b""))
    seen = set()
    text = None
    while tags:
        key, index = tags.number(), tags.number()
        budget.tags -= 1
        if len(seen) >= MAX_TAGS or budget.tags < 0 or key in seen:
            raise VectorTileError("Excessive or duplicate feature tags")
        if key >= len(layer.keys) or index >= len(layer.values):
            raise VectorTileError("Missing feature key or value")
        seen.add(key)
        if layer.keys[key] == label:
            text = layer.values[index]
    return fields[24], fields[34], text


def _delta(reader: _Reader) -> int:
    n = reader.number()
    return (n >> 1) ^ -(n & 1)


def _area(ring):
    return sum(x * v - u * y for (x, y), (u, v) in pairwise(ring))


def _cross(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _inside(point, ring, budget):
    budget.comparisons -= len(ring)
    if budget.comparisons < 0:
        raise VectorTileError("Polygon complexity limit exceeded")
    x, y = point
    inside = False
    for (ax, ay), (bx, by) in pairwise(ring):
        if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
            inside = not inside
    return inside


def _candidates(intervals, budget):
    # Charge every overlapping x interval, even when a later test rejects it.
    intervals.sort(key=lambda entry: entry[0])
    for i, (_, right, first) in enumerate(intervals):
        for j in range(i + 1, len(intervals)):
            left, _, second = intervals[j]
            if left > right:
                break
            budget.comparisons -= 1
            if budget.comparisons < 0:
                raise VectorTileError("Polygon complexity limit exceeded")
            yield first, second


def _in_fill(point, polygon, budget):
    return _inside(point, polygon[0], budget) and not any(
        _inside(point, hole, budget) for hole in polygon[1:])


def _check_polygons(polygons, budget):
    spans, edges = [], []
    for rings in polygons:
        xs = [x for x, _ in rings[0]]
        spans.append((min(xs), max(xs), rings))
        for index, ring in enumerate(rings):
            if index and not _inside(ring[0], rings[0], budget):
                raise VectorTileError("Hole outside polygon")
            for other in range(1, index):
                if (_inside(ring[0], rings[other], budget)
                        or _inside(rings[other][0], ring, budget)):
                    raise VectorTileError("Nested polygon holes")
            if len(set(ring)) != len(ring) - 1:
                raise VectorTileError("Repeated polygon vertex")
            for i, (a, b) in enumerate(pairwise(ring)):
                prev = ring[i - 1] if i else ring[-2]
                if (_cross(prev, a, b) == 0
                        and (prev[0] - a[0]) * (b[0] - a[0]) + (prev[1] - a[1]) * (b[1] - a[1]) > 0):
                    raise VectorTileError("Overlapping polygon edges")
                edges.append((min(a[0], b[0]), max(a[0], b[0]), (ring, a, b)))

    for (ring, a, b), (other, c, d) in _candidates(edges, budget):
        if ring is other and (a == d or b == c):
            continue
        if max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1]):
            continue
        if _cross(a, b, c) * _cross(a, b, d) <= 0 and _cross(c, d, a) * _cross(c, d, b) <= 0:
            raise VectorTileError("Intersecting polygon edges")
    for first, second in _candidates(spans, budget):
        if _in_fill(first[0][0], second, budget) or _in_fill(second[0][0], first, budget):
            raise VectorTileError("Overlapping polygon interiors")


def _geometry(data: bytes, kind: int, extent: int, budget: _Budget):
    """Decode the MVT command grammar. ClosePath leaves the cursor in place."""
    reader = _Reader(data)
    x = y = 0

    def command(opcode, minimum=1, single=False):
        word = reader.number()
        count = word >> 3
        if word & 7 != opcode or count < minimum or (single and count != 1):
            raise VectorTileError("Invalid geometry command sequence")
        budget.commands -= count
        if budget.commands < 0:
            raise VectorTileError("Geometry command limit exceeded")
        return count

    def vertex(line=False):
        nonlocal x, y
        dx, dy = _delta(reader), _delta(reader)
        if line and not (dx or dy):
            raise VectorTileError("Zero-length geometry segment")
        x += dx
        y += dy
        if not (-extent <= x <= 2 * extent and -extent <= y <= 2 * extent):
            raise VectorTileError("Geometry outside tile buffer")
        return x, y

    if kind == _POINT:
        points = [vertex() for _ in range(command(1))]
        if reader:
            raise VectorTileError("Unexpected point geometry command")
        return points

    parts = []
    while reader:
        command(1, single=True)
        path = [vertex()]
        path.extend(vertex(True) for _ in range(command(2, 2 if kind == _POLYGON else 1)))
        if kind == _LINE:
            parts.append(path)
            continue
        command(7, single=True)
        path.append(path[0])
        area = _area(path)
        if not area:
            raise VectorTileError("Degenerate polygon ring")
        if area > 0:
            parts.append([path])
        elif parts:
            parts[-1].append(path)
        else:
            raise VectorTileError("Polygon hole without an exterior")
    if kind == _POLYGON:
        _check_polygons(parts, budget)
    return parts


def _pixel(x, y, extent) -> _XY:
    return (256 * min(extent, max(0, x)) / extent,
            256 * min(extent, max(0, y)) / extent)


def _lines(path, extent):
    """Clip each segment parametrically and keep disconnected runs separate."""
    run = []
    for (x, y), (u, v) in pairwise(path):
        dx, dy = u - x, v - y
        start, end = 0, 1
        for origin, step in ((x, dx), (y, dy)):
            if step:
                lo, hi = sorted((-origin / step, (extent - origin) / step))
                start, end = max(start, lo), min(end, hi)
            elif not 0 <= origin <= extent:
                end = 0
        if start >= end:
            continue
        a = _pixel(x + start * dx, y + start * dy, extent)
        b = _pixel(x + end * dx, y + end * dy, extent)
        if run and run[-1] != a:
            yield tuple(run)
            run = []
        if not run:
            run.append(a)
        run.append(b)
    if run:
        yield tuple(run)


def _clip_ring(ring, extent) -> _Path:
    points = ring[:-1]
    for axis, bound in ((0, 0), (0, extent), (1, 0), (1, extent)):
        if not points:
            return ()
        clipped = []
        a = points[-1]
        for b in points:
            a_in = a[axis] <= bound if bound else a[axis] >= 0
            b_in = b[axis] <= bound if bound else b[axis] >= 0
            if a_in != b_in:
                t = (bound - a[axis]) / (b[axis] - a[axis])
                other = a[1 - axis] + t * (b[1 - axis] - a[1 - axis])
                clipped.append((other, bound) if axis else (bound, other))
            if b_in:
                clipped.append(b)
            a = b
        points = clipped
    result = []
    for x, y in points:
        point = _pixel(x, y, extent)
        if not result or result[-1] != point:
            result.append(point)
    if result and result[0] != result[-1]:
        result.append(result[0])
    return tuple(result) if _area(result) else ()


def _varint(n: int) -> bytes:
    out = bytearray()
    while n >= 128:
        out.append(128 | (n & 127))
        n >>= 7
    out.append(n)
    return bytes(out)


def _block(tag: int, data: bytes) -> bytes:
    return bytes([tag]) + _varint(len(data)) + data


def _supported(text: str) -> bool:
    # Only the six local glyph ranges are available to the street style.
    return (len(text) <= 128 and bool(text.strip())
            and all(ord(c) < 1024 or 7680 <= ord(c) <= 8191 for c in text))


@dataclass(slots=True, repr=False)
class _Drawing:
    lines: list[_Path] = field(default_factory=list)
    polygons: list[Polygon] = field(default_factory=list)
    labels: dict[tuple[int, int], Label] = field(default_factory=dict)
    losses: Counter = field(default_factory=Counter)

    def draw(self, role, parts, extent, name):
        if role == "roads":
            for path in parts:
                self.lines.extend(_lines(path, extent))
        elif role == "places":
            for x, y in parts:
                # The next tile owns points on the right and bottom borders.
                if not (0 <= x < extent and 0 <= y < extent):
                    self.losses["outside_labels"] += 1
                    continue
                px, py = _pixel(x, y, extent)
                cell = (int(px // 64), int(py // 64))
                if cell in self.labels:
                    self.losses["thinned_labels"] += 1
                else:
                    self.labels[cell] = Label(name, px, py)
        else:
            for rings in parts:
                exterior = _clip_ring(rings[0], extent)
                if exterior:
                    holes = tuple(h for r in rings[1:] if (h := _clip_ring(r, extent)))
                    self.polygons.append(Polygon(role, exterior, holes))


def _project(layer: _Layer, role: str | None, label: str | None,
             budget: _Budget, drawing: _Drawing) -> bytes:
    features = bytearray()
    names = {}
    for feature in layer.features:
        kind, geometry, name = _feature(feature, layer, label, budget)
        parts = _geometry(geometry, kind, layer.extent, budget)
        if role is None or _TYPES[role] != kind:
            drawing.losses["unsupported_features"] += 1
            continue
        if label and (name is None or not _supported(name)):
            drawing.losses["missing_labels" if name is None else "unsupported_labels"] += 1
            if role == "places":
                continue
            name = None
        drawing.draw(role, parts, layer.extent, name)
        tags = b""
        if name:
            index = names.setdefault(name, len(names))
            tags = _block(18, b"\x00" + _varint(index))
        # Geometry consists solely of the checked canonical command varints.
        features.extend(_block(18, tags + bytes([24, kind]) + _block(34, geometry)))
    if not features:
        return b""
    body = bytearray(b"\x78\x02" + _block(10, role.encode("ascii")))
    body.extend(features)
    if names:
        body.extend(_block(26, b"name"))
        for name in names:
            body.extend(_block(34, _block(10, name.encode("utf-8"))))
    body.extend(b"\x28" + _varint(layer.extent))
    return _block(26, body)


def read_vector_tile(data: bytes, *, compression: str = "auto",
                     mapping: dict | None = None) -> VectorTile:
    """Read raw or single-member gzip MVT. Pass the declared codec when known.

    Validate every layer including unmapped ones. A valid tile with no
    renderable features has empty GL bytes. The layer index is for private
    schema review. Losses distinguish unsupported features, unavailable
    labels and additional Canvas omissions.
    """
    roles = _DEFAULT if mapping is None else validate_mapping(mapping)
    sources = {spec["layer"]: (role, spec.get("label")) for role, spec in roles.items()}
    layers = {}
    budget = _Budget()
    drawing = _Drawing()
    gl = bytearray()
    for _, block in _Reader(_payload(data, compression)).fields({26}):
        if len(layers) >= MAX_LAYERS:
            raise VectorTileError("Too many vector layers")
        layer = _layer(block, budget)
        if layer.name in layers:
            raise VectorTileError("Duplicate vector layer")
        layers[layer.name] = tuple(layer.keys)
        role, label = sources.get(layer.name, (None, None))
        gl.extend(_project(layer, role, label, budget, drawing))
        if len(gl) > MAX_EXPANDED_BYTES:
            raise VectorTileError("Rendered tile size limit exceeded")
    if not layers:
        raise VectorTileError("Missing vector layers")
    canvas = CanvasTile(tuple(drawing.lines), tuple(drawing.polygons), tuple(drawing.labels.values()))
    return VectorTile(bytes(gl), canvas, layers, dict(drawing.losses))
