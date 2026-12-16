"""Local GeoJSON and GPX 1.1 codecs for an already authorized projection.

Only pass reviewed aliases, credits and fields. These codecs neither resolve
source identities nor grant access to a document. A Feature stands alone.
Only explicit Legs produce connected paths. Losses count omitted records,
unsupported fields or conversions by reason.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
from io import BytesIO
import json
import re
from xml.etree import ElementTree as ET

from defusedxml import ElementTree as safe_xml

from ..field.codec import integer, note, number, pattern
from .place_record import Clock, Geometry, Position


MAX_BYTES = 8 * 1024 * 1024
MAX_VERTICES = 100_000
MAX_ROWS = 50_000
MAX_DEPTH = 12
MAX_FIELD = 4096
_ALIAS = pattern(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
_GPX = "http://www.topografix.com/GPX/1/1"
_EXT = "urn:cyber-controller:place:1"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _plain(value: str) -> None:
    if re.search(r"[\x00-\x1f<>]|//|(?:javascript|data|file):", value, re.I):
        raise ValueError("Unsafe text")
    value.encode("utf-8")


@dataclass(frozen=True, slots=True, repr=False)
class Feature:
    position: Position
    time: Clock = Clock(basis="unknown")
    source_alias: str | None = None
    credit: str | None = None

    def __post_init__(self):
        if not isinstance(self.position, Position) or not isinstance(self.time, Clock):
            raise ValueError("Expected projected position and clock")
        if self.source_alias is not None:
            _ALIAS(self.source_alias)
        if self.credit is not None:
            _plain(note(self.credit))
        if self.position.role == "planned" and self.time.observedUtcMs is not None:
            raise ValueError("A plan has no observed time")


@dataclass(frozen=True, slots=True, repr=False)
class Leg:
    """Ordered track or route vertices. Missing positions split a leg."""

    vertices: tuple[Feature, ...]

    def __post_init__(self):
        if not isinstance(self.vertices, tuple) or not 1 <= len(self.vertices) <= MAX_ROWS:
            raise ValueError("Invalid leg length")
        for row in self.vertices:
            if not isinstance(row, Feature):
                raise ValueError("Expected projected vertices")
            geometry = row.position.geometry
            if geometry is not None and geometry.type != "Point":
                raise ValueError("A vertex must be a point")


@dataclass(frozen=True, slots=True)
class Review:
    items: tuple[Feature | Leg, ...]
    losses: dict[str, int]
    digest: str


@dataclass(frozen=True, slots=True, repr=False)
class Export:
    data: bytes
    losses: dict[str, int]


def _break(previous: Feature, current: Feature) -> bool:
    a, b = previous.time, current.time
    if (b.gapBefore or b.breakReason or previous.source_alias != current.source_alias
            or previous.position.role != current.position.role
            or (a.segment, a.clockRun, a.basis) != (b.segment, b.clockRun, b.basis)):
        return True
    for start, end in ((a.observedUtcMs, b.observedUtcMs), (a.uptimeMs, b.uptimeMs)):
        if (start is None) != (end is None) or (start is not None and start > end):
            return True
    return False


def _split(leg: Leg):
    part = []
    for vertex in leg.vertices:
        missing = vertex.position.geometry is None
        if part and (missing or _break(part[-1], vertex)):
            yield Leg(tuple(part))
            part = []
        if missing:
            yield vertex
        else:
            part.append(vertex)
    if part:
        yield Leg(tuple(part))


def _vertex_count(coords):
    if isinstance(coords[0], tuple):
        return sum(_vertex_count(part) for part in coords)
    return 1


def _bounded(items: Iterable[Feature | Leg]):
    rows = vertices = 0
    for item in items:
        if isinstance(item, Leg):
            rows += len(item.vertices)
            vertices += len(item.vertices)
        elif isinstance(item, Feature):
            rows += 1
            if item.position.geometry:
                vertices += _vertex_count(item.position.geometry.coordinates)
        else:
            raise ValueError("Expected a projected feature or leg")
        if rows > MAX_ROWS or vertices > MAX_VERTICES:
            raise ValueError("Too many rows or vertices")
        if isinstance(item, Leg):
            yield from _split(item)
        else:
            yield item


def _input(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ValueError("Expected bounded local bytes")
    return data.decode("utf-8-sig")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def _check_json(value, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("Excessive nesting")
    if isinstance(value, dict):
        if len(value) > 128:
            raise ValueError("Too many fields")
        for key, child in value.items():
            _plain(key)
            if len(key) > 128 or key.lower() in {"href", "link", "url", "script"}:
                raise ValueError("Unsupported field")
            if key == "crs" and child not in ("WGS84", "CRS84", "EPSG:4326"):
                raise ValueError("Unsupported CRS")
            _check_json(child, depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_VERTICES:
            raise ValueError("Array too long")
        for child in value:
            _check_json(child, depth + 1)
    elif isinstance(value, str):
        if len(value) > MAX_FIELD:
            raise ValueError("Text too long")
        _plain(value)
    elif value is not None and type(value) is not bool:
        number(value)


def _json(text):
    value = json.loads(text, object_pairs_hook=_unique)
    _check_json(value)
    if not isinstance(value, dict):
        raise ValueError("Expected object")
    return value


def _dump(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


_POSITION = ("role", "state", "method", "fixUtcMs", "ageMs", "quality", "sure", "accuracyM",
             "errorBasis", "hdop", "satellites", "altM", "datum")
_CLOCK = ("basis", "observedUtcMs", "receivedUtcMs", "offsetMs", "uncertaintyMs", "segment",
          "gapBefore", "clockRun", "breakReason", "uptimeMs", "validFromUtcMs", "validToUtcMs")
_PROPERTIES = {*_POSITION, *_CLOCK, "sourceAlias", "credit"}


def _properties(row):
    props = {key: getattr(row.position, key) for key in _POSITION}
    props.update({key: getattr(row.time, key) for key in _CLOCK})
    props.update(sourceAlias=row.source_alias, credit=row.credit)
    return {key: value for key, value in props.items() if value is not None}


def _feature(props, geometry, losses):
    extra = props.keys() - _PROPERTIES
    if extra:
        losses["unknown_properties"] += len(extra)
    position = {k: props[k] for k in _POSITION if k in props}
    position.setdefault("role", "reference")
    position.setdefault("state", "placed" if geometry else "no_position")
    clock = {k: props[k] for k in _CLOCK if k in props}
    clock.setdefault("basis", "unknown")
    return Feature(Position(geometry=geometry, **position), Clock(**clock),
                   props.get("sourceAlias"), props.get("credit"))


def _line(leg):
    """Cut the display line at the dateline. The points retain the original fixes."""
    coords = [row.position.geometry.coordinates for row in leg.vertices]
    parts = [[coords[0]]]
    for (x, y), (lon, lat) in zip(coords, coords[1:]):
        if abs(lon - x) > 180:
            edge = 180 if x > 0 else -180
            span = lon + 2 * edge - x
            crossing = y if span == 0 else y + (lat - y) * ((edge - x) / span)
            parts[-1].append((edge, crossing))
            parts.append([(-edge, crossing)])
        parts[-1].append((lon, lat))
    if len(parts) == 1:
        return Geometry(type="LineString", coordinates=parts[0])
    return Geometry(type="MultiLineString", coordinates=parts)


def _geo(geometry, properties):
    return {"type": "Feature", "geometry": geometry.to_json() if geometry else None,
            "properties": properties}


def _geo_rows(items):
    for index, item in enumerate(_bounded(items)):
        if isinstance(item, Feature):
            yield _geo(item.position.geometry, _properties(item))
            continue
        first = item.vertices[0]
        if len(item.vertices) > 1:
            yield _geo(_line(item), {"leg": index, "vertices": len(item.vertices),
                                     "segment": first.time.segment, "role": first.position.role})
        for sequence, vertex in enumerate(item.vertices):
            yield _geo(vertex.position.geometry,
                       dict(_properties(vertex), leg=index, sequence=sequence))


def write_geojson(items: Iterable[Feature | Leg]) -> Export:
    output = BytesIO()
    output.write(b'{"type":"FeatureCollection","features":[')
    for index, row in enumerate(_geo_rows(items)):
        if index:
            output.write(b",")
        output.write(_dump(row).encode())
        if output.tell() > MAX_BYTES:
            raise ValueError("GeoJSON too large")
    output.write(b"]}")
    data = output.getvalue()
    return Export(data, read_geojson(data).losses)


def _geo_row(row, losses):
    if not isinstance(row, dict) or row.get("type") != "Feature":
        raise ValueError("Expected feature")
    extra = row.keys() - {"type", "geometry", "properties", "crs"}
    if extra:
        losses["foreign_members"] += len(extra)
    obj = row["geometry"]
    geometry = None if obj is None else Geometry.from_json(obj)
    props = row.get("properties")
    if props is None:
        props = {}
    if not isinstance(props, dict) or len(_dump(props)) > MAX_FIELD:
        raise ValueError("Expected properties")
    return geometry, props


def _read_rows(root, losses):
    rows = root["features"]
    if root.get("type") != "FeatureCollection" or not isinstance(rows, list):
        raise ValueError("Expected feature collection")
    extra = root.keys() - {"type", "features", "crs"}
    if extra:
        losses["foreign_members"] += len(extra)
    stream = iter(rows)
    used = set()
    for row in stream:
        geometry, props = _geo_row(row, losses)
        if "leg" not in props:
            yield _feature(props, geometry, losses)
            continue
        key = integer(props["leg"], 0, MAX_ROWS)
        if key in used:
            raise ValueError("Repeated leg")
        used.add(key)
        count = integer(props["vertices"], 2, MAX_ROWS) if "vertices" in props else 1
        if count > 1 and props.keys() != {"leg", "vertices", "role", "segment"}:
            raise ValueError("Invalid companion line")
        points = []
        for i in range(count):
            point, meta = _geo_row(next(stream, None), losses) if count > 1 else (geometry, props)
            if integer(meta.get("leg")) != key or integer(meta.get("sequence")) != i:
                raise ValueError("Misaligned vertex")
            values = {k: v for k, v in meta.items() if k not in ("sequence", "leg")}
            vertex = _feature(values, point, losses)
            if point is None or (points and _break(points[-1], vertex)):
                raise ValueError("Discontinuous leg")
            points.append(vertex)
        leg = Leg(tuple(points))
        if count > 1 and (geometry != _line(leg) or props.get("role") != points[0].position.role
                          or props.get("segment") != points[0].time.segment):
            raise ValueError("Line disagrees with vertices")
        yield leg


def read_geojson(data: bytes) -> Review:
    losses = Counter()
    try:
        root = _json(_input(data))
        items = tuple(_bounded(_read_rows(root, losses)))
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("Invalid or unsupported GeoJSON") from None
    return Review(items, dict(losses), hashlib.sha256(data).hexdigest())


def _decimal(value):
    return format(Decimal(str(value)), "f")


def _stamp(ms):
    seconds, fraction = divmod(Decimal(str(ms)), 1000)
    instant = _EPOCH + timedelta(seconds=int(seconds))
    tail = format(fraction / 1000, "f")[1:].rstrip("0") if fraction else ""
    return instant.strftime("%Y-%m-%dT%H:%M:%S") + tail + "Z"


def _clock(text):
    match = re.fullmatch(
        r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d{1,18})?(Z|[+-](?:0\d|1[0-4]):[0-5]\d)",
        text, re.ASCII)
    if not match:
        raise ValueError("Expected time with zone")
    base, fraction, zone = match.groups()
    instant = datetime.fromisoformat(base + zone)
    offset = instant.utcoffset().total_seconds() * 1000
    if abs(offset) > 14 * 3600000:
        raise ValueError("Invalid offset")
    delta = instant - _EPOCH
    ms = (delta.days * 86400 + delta.seconds) * 1000 + Decimal(fraction or "0") * 1000
    if zone == "Z":
        return Clock(basis="imported_utc", observedUtcMs=float(ms))
    return Clock(basis="local_offset", observedUtcMs=float(ms), offsetMs=offset)


def _point_xml(tag, row):
    pos = row.position
    lon, lat = pos.geometry.coordinates
    props = _properties(row)
    if lon == 180:
        # GPX longitudes include -180 and exclude +180.
        lon = -180
        props["east180"] = True
    node = ET.Element(tag, lat=_decimal(lat), lon=_decimal(lon))
    if pos.altM is not None and pos.datum in (None, "unknown", "msl"):
        ET.SubElement(node, "ele").text = _decimal(pos.altM)
    if row.time.observedUtcMs is not None:
        ET.SubElement(node, "time").text = _stamp(row.time.observedUtcMs)
    if pos.quality is not None:
        ET.SubElement(node, "fix").text = pos.quality
    if pos.satellites is not None:
        ET.SubElement(node, "sat").text = str(pos.satellites)
    if pos.hdop is not None:
        ET.SubElement(node, "hdop").text = _decimal(pos.hdop)
    extensions = ET.SubElement(node, "extensions")
    ET.SubElement(extensions, "place", xmlns=_EXT).text = _dump(props)
    return ET.tostring(node, encoding="utf-8")


def _expand(row, part):
    continuation = replace(row.time, gapBefore=False, breakReason=None)
    for index, coords in enumerate(part):
        point = Geometry(type="Point", coordinates=coords)
        position = replace(row.position, geometry=point)
        yield replace(row, position=position, time=continuation if index else row.time)


def _gpx_parts(items, losses):
    for item in _bounded(items):
        if isinstance(item, Leg):
            yield item
            continue
        pos = item.position
        geo = pos.geometry
        if geo is None:
            losses["null_geometry"] += 1
        elif geo.type in ("Polygon", "MultiPolygon"):
            losses["areas"] += 1
        elif geo.type == "Point":
            yield Leg((item,)) if pos.role == "planned" else item
        elif item.time.observedUtcMs is not None or item.time.uptimeMs is not None:
            losses["timed_shapes_without_vertex_clocks"] += 1
        else:
            losses["expanded_shapes"] += 1
            parts = geo.coordinates if geo.type == "MultiLineString" else (geo.coordinates,)
            for part in parts:
                vertices = _expand(item, part)
                if geo.type == "MultiPoint":
                    for vertex in vertices:
                        yield Leg((vertex,)) if pos.role == "planned" else vertex
                else:
                    yield Leg(tuple(vertices))


def write_gpx(items: Iterable[Feature | Leg]) -> Export:
    """Write waypoints first, then routes, then one track with separate segments."""
    losses = Counter()
    waypoints, routes, tracks = BytesIO(), BytesIO(), BytesIO()
    for item in _bounded(_gpx_parts(items, losses)):
        if isinstance(item, Feature):
            waypoints.write(_point_xml("wpt", item))
        else:
            planned = item.vertices[0].position.role == "planned"
            stream = routes if planned else tracks
            stream.write(b"<rte>" if planned else b"<trkseg>")
            for vertex in item.vertices:
                stream.write(_point_xml("rtept" if planned else "trkpt", vertex))
                if stream.tell() > MAX_BYTES:
                    raise ValueError("GPX too large")
            stream.write(b"</rte>" if planned else b"</trkseg>")
        if waypoints.tell() + routes.tell() + tracks.tell() > MAX_BYTES:
            raise ValueError("GPX too large")
    header = f'<gpx xmlns="{_GPX}" version="1.1" creator="Cyber Controller">'.encode()
    track = b"<trk>" + tracks.getvalue() + b"</trk>" if tracks.tell() else b""
    data = header + waypoints.getvalue() + routes.getvalue() + track + b"</gpx>"
    losses.update(read_gpx(data).losses)
    return Export(data, dict(losses))


def _numeric(text):
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
        raise ValueError("Expected decimal")
    return number(float(text))


def _point(node, role, segment, losses):
    if node.attrib.keys() != {"lat", "lon"}:
        raise ValueError("Expected latitude and longitude")
    geo = Geometry.point(lat=_numeric(node.attrib["lat"]), lon=_numeric(node.attrib["lon"]))
    values = {}
    extension = None
    for child in node:
        tag = child.tag
        if tag in values or child.attrib:
            raise ValueError("Unexpected point field")
        if tag == "extensions":
            if len(child) != 1 or child[0].tag != "{" + _EXT + "}place":
                raise ValueError("Unsupported extension")
            extension = _json(child[0].text)
        elif tag not in {"time", "fix", "ele", "sat", "hdop"}:
            if tag in {"vdop", "pdop", "magvar", "geoidheight", "ageofdgpsdata", "dgpsid"}:
                _numeric((child.text or "").strip())
            losses["unsupported_fields"] += 1
        values[tag] = (child.text or "").strip()

    clock = _clock(values["time"]) if "time" in values else Clock(basis="unknown")
    if "sat" in values and not re.fullmatch("[0-9]+", values["sat"]):
        raise ValueError("Invalid satellite count")
    pos = Position(role=role, state="placed", geometry=geo, quality=values.get("fix"),
                   satellites=int(values["sat"]) if "sat" in values else None,
                   hdop=_numeric(values["hdop"]) if "hdop" in values else None,
                   altM=_numeric(values["ele"]) if "ele" in values else None,
                   datum="unknown" if "ele" in values else None)
    if extension is not None:
        if "east180" in extension:
            if extension.pop("east180") is not True or geo.coordinates[0] != -180:
                raise ValueError("Conflicting longitude")
            geo = Geometry.point(lon=180, lat=geo.coordinates[1])
        row = _feature(extension, geo, losses)
        p = row.position
        elevation = p.altM if p.datum in (None, "unknown", "msl") else None
        if (row.time.observedUtcMs != clock.observedUtcMs or p.quality != pos.quality
                or p.satellites != pos.satellites or p.hdop != pos.hdop or elevation != pos.altM
                or (role == "planned") != (p.role == "planned")):
            raise ValueError("Conflicting GPX fields")
        return row
    if role == "planned" and "time" in values:
        losses["route_times"] += 1
        clock = Clock(basis="unknown")
    return Feature(pos, replace(clock, segment=segment))


_TEXT = {"name", "cmt", "desc", "src", "type"}
_POINT = _TEXT | {"ele", "time", "fix", "sat", "hdop", "extensions", "sym", "vdop", "pdop",
                  "magvar", "geoidheight", "ageofdgpsdata", "dgpsid"}
_CHILDREN = {
    "gpx": {"metadata", "wpt", "rte", "trk"},
    "metadata": {"name", "desc", "time", "keywords"},
    "rte": _TEXT | {"number", "rtept"},
    "trk": _TEXT | {"number", "trkseg"},
    "trkseg": {"trkpt"},
    "wpt": _POINT, "rtept": _POINT, "trkpt": _POINT,
    "extensions": {"{" + _EXT + "}place"},
}


def _gpx_tree(data):
    text = _input(data)
    declaration = re.match(r"<\?xml\s+[^?]*\?>", text)
    if declaration:
        encoding = re.search(r"""encoding\s*=\s*["']([^"']+)""", declaration[0])
        if encoding and encoding[1].lower() != "utf-8":
            raise ValueError("Expected UTF-8")
    start = declaration.end() if declaration else 0
    if "<!" in text or "<?" in text[start:] or "\0" in text:
        raise ValueError("Unsupported XML markup")
    stack = []
    count = points = 0
    parser = safe_xml.iterparse(BytesIO(data), events=("start", "end"), forbid_dtd=True,
                                forbid_entities=True, forbid_external=True)
    for event, node in parser:
        if event == "start":
            count += 1
            if count > MAX_ROWS * 10 or len(stack) >= MAX_DEPTH:
                raise ValueError("GPX too large")
            if not stack:
                if node.tag != "{" + _GPX + "}gpx" or node.get("version") != "1.1":
                    raise ValueError("Expected GPX 1.1")
                if node.attrib.keys() - {"version", "creator"}:
                    raise ValueError("Unexpected root attribute")
            else:
                if not node.tag.startswith("{" + _GPX + "}") and stack[-1] != "extensions":
                    raise ValueError("Unexpected namespace")
                node.tag = node.tag.removeprefix("{" + _GPX + "}")
                if node.tag not in _CHILDREN.get(stack[-1], ()):
                    raise ValueError("Unsupported GPX element")
                if node.tag in ("wpt", "rtept", "trkpt"):
                    points += 1
                    if points > MAX_ROWS:
                        raise ValueError("Too many points")
                elif node.attrib:
                    raise ValueError("Unexpected attribute")
            for value in node.attrib.values():
                if len(value) > MAX_FIELD:
                    raise ValueError("Attribute too long")
                _plain(value)
            stack.append(node.tag if stack else "gpx")
        else:
            tag = stack.pop()
            value = node.text or ""
            if len(value) > MAX_FIELD or (tag in _CHILDREN and value.strip()):
                raise ValueError("Unexpected GPX text")
            if tag not in _CHILDREN:
                _plain(value)
    if any((node.tail or "").strip() for node in parser.root.iter()):
        raise ValueError("Unexpected GPX text")
    return parser.root


def read_gpx(data: bytes) -> Review:
    losses = Counter()
    items = []
    segment = 0
    try:
        root = _gpx_tree(data)
        tracks = len(root.findall("trk"))
        if tracks > 1:
            losses["track_boundaries"] = tracks - 1
        for node in root:
            if node.tag == "wpt":
                items.append(_point(node, "reference", None, losses))
                continue
            if node.tag == "metadata":
                losses["metadata"] += 1
                continue
            planned = node.tag == "rte"
            parts = [node] if planned else node.findall("trkseg")
            if not parts:
                losses["empty_tracks"] += 1
            if not planned and len(node) != len(parts):
                losses["unsupported_fields"] += len(node) - len(parts)
            for part in parts:
                segment += 1
                children = part.findall("rtept" if planned else "trkpt")
                if len(part) != len(children):
                    losses["unsupported_fields"] += len(part) - len(children)
                if not children:
                    losses["empty_segments"] += 1
                    continue
                role = "planned" if planned else "receiver"
                items.append(Leg(tuple(_point(p, role, f"s{segment}", losses) for p in children)))
        result = tuple(_bounded(items))
    except (LookupError, TypeError, ValueError, ET.ParseError, OverflowError, RecursionError):
        raise ValueError("Invalid or unsupported GPX") from None
    return Review(result, dict(losses), hashlib.sha256(data).hexdigest())
