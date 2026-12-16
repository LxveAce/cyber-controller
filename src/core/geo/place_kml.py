"""Local KML 2.2 overlays for already reviewed Feature and Leg projections.

Names are private plain text. The caller owns projection, confirmation and
publication. Archive members stay in memory and never become filesystem paths.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
import hashlib
from io import BytesIO
import json
import re
import stat
import struct
from xml.etree import ElementTree as ET
import zipfile
import zlib

from defusedxml import ElementTree as safe_xml

from ..field.codec import boolean, number
from ..kept_files import is_device_name
from . import place_geometry as geo
from .place_geometry import (
    MAX_BYTES, MAX_DEPTH, MAX_FIELD, MAX_ROWS, MAX_VERTICES, Export, Feature, Leg, Review,
)
from .place_record import Geometry, Position


_KML = "http://www.opengis.net/kml/2.2"
_GX = "http://www.google.com/kml/ext/2.2"
MAX_MEMBERS = 64
_DIRECTORY_LIMIT = 64 * 1024
_MEMBER_TYPES = (".xml", ".cot", ".gpx", ".kml")


def _member_name(info):
    name = info.orig_filename
    parts = name.split("/")
    if (name != info.filename or len(name) > 240 or len(parts) > MAX_DEPTH
            or not name.lower().endswith(_MEMBER_TYPES)
            or any(not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_. -]*", part)
                   or part.endswith((" ", ".")) or is_device_name(part) for part in parts)):
        raise ValueError("Unsafe member name")
    return name


def _member_bytes(data, info, offset):
    # ZipExtFile truncates output at the declared size. Check the end of the
    # deflate stream too, so an understated length cannot hide a larger payload.
    header = struct.unpack_from("<4s5H3I2H", data, offset)
    signature, _, flags, method, _, _, crc, packed, size, length, extra = header
    start = offset + 30 + length + extra
    end = start + packed
    if (signature != b"PK\x03\x04" or offset != info.header_offset
            or data[offset + 30:offset + 30 + length] != info.filename.encode("ascii")
            or (flags, method, crc, packed, size) != (info.flag_bits, info.compress_type,
                                                     info.CRC, info.compress_size, info.file_size)
            or flags & ~0x806 or method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or end > len(data) or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
            or info.external_attr & 0x410):
        raise ValueError("Unsupported member")
    payload = data[start:end]
    if method == zipfile.ZIP_DEFLATED:
        decoder = zlib.decompressobj(-15)
        payload = decoder.decompress(payload, size + 1)
        if not decoder.eof or decoder.unused_data:
            raise ValueError("Invalid compressed size")
    if len(payload) != size or zlib.crc32(payload) != crc:
        raise ValueError("Invalid member size or checksum")
    if (not payload.decode("utf-8-sig").lstrip().startswith("<") or b"\0" in payload
            or zipfile.is_zipfile(BytesIO(payload))):
        raise ValueError("Expected a local XML file")
    return payload, end


def read_archive(data: bytes) -> dict[str, bytes]:
    """Read a bounded classic ZIP of XML, CoT, GPX or KML files.

    Only stored and deflated regular files with explicit sizes are supported.
    The package reader must still verify the manifest, membership and schemas.
    """
    try:
        if not isinstance(data, bytes) or not 22 <= len(data) <= MAX_BYTES:
            raise ValueError
        # Cap the directory before ZipFile allocates one object per entry.
        sig, disk, first, count, total, size, start, comment = struct.unpack_from(
            "<4s4H2IH", data, len(data) - 22)
        if (sig != b"PK\x05\x06" or disk or first or comment or count != total
                or not 1 <= count <= MAX_MEMBERS or size > _DIRECTORY_LIMIT
                or start + size != len(data) - 22 or data[-42:-38] == b"PK\x06\x07"):
            raise ValueError
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = sorted(archive.infolist(), key=lambda entry: entry.header_offset)
            if len(entries) != count or sum(entry.file_size for entry in entries) > MAX_BYTES:
                raise ValueError
            files = {}
            names = set()
            offset = 0
            for entry in entries:
                name = _member_name(entry)
                if name.lower() in names:
                    raise ValueError
                names.add(name.lower())
                files[name], offset = _member_bytes(data, entry, offset)
            if offset != start:
                raise ValueError
            return files
    except (ValueError, EOFError, OSError, NotImplementedError, struct.error, zlib.error,
            zipfile.BadZipFile):
        raise ValueError("Invalid or unsupported local archive") from None


def _safe_text(value):
    if (len(value) > MAX_FIELD
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]|//|\\|(?:https?|ftp|file|javascript|data):"
                         r"|<\s*(?:/\s*)?(?:script|img|iframe|svg|object|embed|a|link|style)\b",
                         value, re.I)):
        raise ValueError("Unsafe KML text")


@dataclass(frozen=True, slots=True, repr=False, kw_only=True)
class KmlFeature(Feature):
    """A projected feature with a separately reviewed placemark name."""

    label: str

    def __post_init__(self):
        Feature.__post_init__(self)
        if not isinstance(self.label, str) or not self.label or "\r" in self.label:
            raise ValueError("Invalid KML name")
        _safe_text(self.label)


_SHAPES = {"Point", "LineString", "Polygon"}
_MODES = {"altitudeMode", "gx:altitudeMode"}
_COMMON = {"name", "description", "Style", "StyleMap", "styleUrl", "ExtendedData"}
_CONTENT = {"Placemark", "Folder", "Document", "gx:Tour"}
_STYLE = {"color", "colorMode", "scale", "width", "fill", "outline", "heading"}
_CHILDREN = {
    None: {"kml"},
    "kml": _CONTENT,
    "Document": _COMMON | _CONTENT,
    "Folder": _COMMON | _CONTENT,
    "Placemark": _COMMON | _SHAPES | {"MultiGeometry", "TimeStamp", "TimeSpan",
                                      "gx:Track", "gx:MultiTrack"},
    "ExtendedData": {"Data"}, "Data": {"value", "displayName"},
    "TimeStamp": {"when"}, "TimeSpan": {"begin", "end"},
    "MultiGeometry": _SHAPES,
    "Point": _MODES | {"coordinates", "extrude"},
    "LineString": _MODES | {"coordinates", "extrude", "tessellate"},
    "Polygon": _MODES | {"outerBoundaryIs", "innerBoundaryIs", "extrude", "tessellate"},
    "outerBoundaryIs": {"LinearRing"}, "innerBoundaryIs": {"LinearRing"},
    "LinearRing": {"coordinates"},
    "gx:Track": _MODES | {"when", "gx:coord", "gx:angles"},
    "gx:MultiTrack": _MODES | {"gx:Track", "gx:interpolate"},
    "Style": {"LineStyle", "PolyStyle", "LabelStyle", "IconStyle"},
    "StyleMap": {"Pair"}, "Pair": {"key", "styleUrl", "Style"},
    "LineStyle": _STYLE, "PolyStyle": _STYLE, "LabelStyle": _STYLE, "IconStyle": _STYLE,
    "gx:Tour": {"name", "gx:Playlist"}, "gx:Playlist": {"gx:Wait"},
    "gx:Wait": {"gx:duration"},
}
_LOSS = {"Style": "styling", "StyleMap": "styling", "styleUrl": "styling",
         "extrude": "styling", "tessellate": "styling", "description": "descriptions",
         "displayName": "display_names", "gx:angles": "orientation",
         "gx:interpolate": "interpolation", "gx:Tour": "tours"}


def _tree(data, losses):
    text = geo._input(data)
    declaration = re.match(r"<\?xml\s+[^?]*\?>", text)
    if declaration and re.search(r"""encoding\s*=\s*['"](?!utf-8['"])""", declaration[0], re.I):
        raise ValueError("Expected UTF-8")
    if "\0" in text or "<?" in text[declaration.end() if declaration else 0:]:
        raise ValueError("Unexpected XML instruction")
    parser = safe_xml.iterparse(BytesIO(data), events=("start", "end"), forbid_dtd=True,
                                forbid_entities=True, forbid_external=True)
    stack = []
    count = marks = vertices = 0
    for event, node in parser:
        if event == "start":
            count += 1
            if count > MAX_ROWS * 10 or len(stack) >= MAX_DEPTH:
                raise ValueError("Excessive XML")
            if node.tag.startswith("{" + _KML + "}"):
                tag = node.tag.removeprefix("{" + _KML + "}")
            elif node.tag.startswith("{" + _GX + "}"):
                tag = "gx:" + node.tag.removeprefix("{" + _GX + "}")
            else:
                raise ValueError("Unexpected namespace")
            parent = stack[-1] if stack else None
            if tag not in _CHILDREN.get(parent, ()):
                raise ValueError("Unsupported KML element")
            if tag == "Placemark":
                marks += 1
                if marks > MAX_ROWS:
                    raise ValueError("Too many placemarks")
            if node.attrib.keys() - ({"name"} if tag == "Data" else {"id"}):
                raise ValueError("Unexpected attribute")
            for value in node.attrib.values():
                _safe_text(value)
            node.tag = tag
            stack.append(tag)
            if tag in _LOSS:
                losses[_LOSS[tag]] += 1
            if tag == "name" and parent != "Placemark":
                losses["container_names"] += 1
        else:
            tag = stack.pop()
            value = node.text or ""
            if tag == "coordinates":
                vertices += sum(1 for _ in re.finditer(r"\S+", value))
            else:
                _safe_text(value)
                if tag == "gx:coord":
                    vertices += 1
                if tag in _CHILDREN and value.strip():
                    raise ValueError("Unexpected mixed text")
                if tag == "styleUrl" and not re.fullmatch(r"#[\w.-]+", value.strip()):
                    raise ValueError("External style")
            if vertices > MAX_VERTICES:
                raise ValueError("Too many vertices")
    if any((node.tail or "").strip() for node in parser.root.iter()):
        raise ValueError("Unexpected text")
    return parser.root


def _one(node, *tags, required=False):
    matches = [child for child in node if child.tag in tags]
    if len(matches) > 1 or (required and not matches):
        raise ValueError("Missing or repeated field")
    return matches[0] if matches else None


def _text(node, tag, required=False):
    child = _one(node, tag, required=required)
    return (child.text or "").strip() if child is not None else None


def _mode(node, default="clampToGround"):
    mode = _one(node, *_MODES)
    return (mode.text or "").strip() if mode is not None else default


def _coordinate(token, separator):
    parts = token.split(separator, 3)
    if len(parts) not in (2, 3) or any(len(part) > 350 for part in parts):
        raise ValueError("Invalid coordinate")
    lon, lat, *alt = map(geo._numeric, parts)
    return (lon, lat), alt[0] if alt else None


def _altitude(mode, heights, losses):
    if mode == "absolute" and len(heights) == 1:
        return next(iter(heights))
    if mode not in ("absolute", "clampToGround") or heights != {None}:
        losses["unsupported_altitude"] += 1
    return None


def _shape(node, losses):
    if node.tag == "MultiGeometry":
        parts = [_shape(child, losses) for child in node]
        kinds = {g.type for g, _ in parts}
        if len(kinds) != 1:
            raise ValueError("Expected homogeneous geometry")
        geometry = Geometry(type="Multi" + next(iter(kinds)),
                            coordinates=[g.coordinates for g, _ in parts])
        return geometry, _altitude("absolute", {alt for _, alt in parts}, losses)

    heights = set()

    def coordinates(parent):
        points = []
        for token in _text(parent, "coordinates", required=True).split():
            point, height = _coordinate(token, ",")
            points.append(point)
            heights.add(height)
        return points

    if node.tag == "Polygon":
        outer = _one(node, "outerBoundaryIs", required=True)
        rings = [outer, *node.findall("innerBoundaryIs")]
        coords = [coordinates(_one(ring, "LinearRing", required=True)) for ring in rings]
    else:
        coords = coordinates(node)
        if node.tag == "Point":
            if len(coords) != 1:
                raise ValueError("Expected one coordinate")
            coords = coords[0]
    geometry = Geometry(type=node.tag, coordinates=coords)
    return geometry, _altitude(_mode(node), heights, losses)


# Standard KML fields carry the geometry, height and observation time.
_STRINGS = {"role", "method", "quality", "errorBasis", "basis", "segment", "clockRun",
            "breakReason", "sourceAlias", "credit"}
_NUMBERS = {"fixUtcMs", "ageMs", "accuracyM", "hdop", "satellites", "receivedUtcMs",
            "offsetMs", "uncertaintyMs", "uptimeMs", "validFromUtcMs", "validToUtcMs"}
_FLAGS = {"sure", "gapBefore"}
_FIELDS = _STRINGS | _NUMBERS | _FLAGS


def _data(node, losses):
    extension = _one(node, "ExtendedData")
    values = {}
    if extension is None:
        return values
    seen = set()
    for field in extension:
        key = field.get("name")
        if not key or key in seen or key.lower() in {"href", "link", "url", "script", "crs"}:
            raise ValueError("Unsafe or duplicate field")
        seen.add(key)
        value = _one(field, "value", required=True).text or ""
        if key in _STRINGS:
            values[key] = value
        elif key in _FIELDS or (node.tag == "Folder" and key == "legVertices"):
            if len(value) > 350:
                raise ValueError("Invalid scalar")
            scalar = json.loads(value)
            check = boolean if key in _FLAGS else number
            check(scalar)
            values[key] = scalar
        else:
            losses["unknown_properties"] += 1
    return values


def _time(node, props):
    time = _one(node, "TimeStamp", "TimeSpan")
    if time is None:
        return
    if time.tag == "TimeStamp":
        clock = geo._clock(_text(time, "when", required=True))
        props["observedUtcMs"] = clock.observedUtcMs
        if "basis" not in props:
            props["basis"] = clock.basis
            if clock.offsetMs is not None:
                props["offsetMs"] = clock.offsetMs
        return
    if not len(time):
        raise ValueError("Empty time span")
    for tag, key in (("begin", "validFromUtcMs"), ("end", "validToUtcMs")):
        value = _text(time, tag)
        if key in props:
            raise ValueError("Repeated validity")
        if value is not None:
            props[key] = geo._clock(value).observedUtcMs
    if ("validFromUtcMs" in props and "validToUtcMs" in props
            and props["validFromUtcMs"] > props["validToUtcMs"]):
        raise ValueError("Reversed time span")


def _label(row, name):
    if not name:
        return row
    return KmlFeature(row.position, row.time, row.source_alias, row.credit, label=name)


def _track(node, default_mode, props, name, segment, losses):
    times = node.findall("when")
    coords = node.findall("gx:coord")
    if (not times or len(times) != len(coords)
            or any(not (child.text or "").strip() for child in times + coords)):
        losses["misaligned_track"] += 1
        return
    mode = _mode(node, default_mode)
    omitted_height = mode not in ("absolute", "clampToGround")
    points = []
    for stamp, coord in zip(times, coords, strict=True):
        clock = geo._clock((stamp.text or "").strip())
        xy, alt = _coordinate((coord.text or "").strip(), None)
        if alt is not None and mode != "absolute":
            omitted_height = True
            alt = None
        position = Position(role=props.get("role", "reference"), state="placed",
                            geometry=Geometry(type="Point", coordinates=xy), altM=alt,
                            datum="msl" if alt is not None else None)
        time = replace(clock, segment=segment, validFromUtcMs=props.get("validFromUtcMs"),
                       validToUtcMs=props.get("validToUtcMs"))
        row = Feature(position, time, props.get("sourceAlias"), props.get("credit"))
        points.append(_label(row, name) if not points else row)
    if omitted_height:
        losses["unsupported_altitude"] += 1
    yield Leg(tuple(points))


def _placemark(node, index, losses):
    name_node = _one(node, "name")
    name = name_node.text if name_node is not None else None
    props = _data(node, losses)
    _time(node, props)
    shape = _one(node, *_SHAPES, "MultiGeometry", "gx:Track", "gx:MultiTrack")
    if shape is None:
        losses["null_geometry"] += 1
        return
    if shape.tag in ("gx:Track", "gx:MultiTrack"):
        tracks = shape.findall("gx:Track") if shape.tag == "gx:MultiTrack" else [shape]
        if not tracks:
            losses["empty_tracks"] += 1
        omitted = props.keys() - {"role", "sourceAlias", "credit", "validFromUtcMs", "validToUtcMs"}
        if omitted:
            losses["track_fields"] += len(omitted)
        default_mode = _mode(shape) if shape.tag == "gx:MultiTrack" else "clampToGround"
        for part, track in enumerate(tracks):
            yield from _track(track, default_mode, props, name, f"s{index}_{part}", losses)
        return
    geometry, height = _shape(shape, losses)
    if height is not None:
        props.update(altM=height, datum="msl")
    yield _label(geo._feature(props, geometry, losses), name)


def _leg(folder, count, losses):
    marks = folder.findall("Placemark")
    if (type(count) is not int or not 1 <= count <= MAX_ROWS
            or len(marks) != count + (count > 1) or len(folder) != len(marks) + 1):
        raise ValueError("Invalid leg size")
    rows = []
    for mark in marks:
        row, = _placemark(mark, 0, losses)
        if not isinstance(row, Feature):
            raise ValueError("Unexpected track")
        rows.append(row)
    leg = Leg(tuple(rows[-count:]))
    if count > 1 and rows[0] != Feature(Position(role="reference", state="placed",
                                                geometry=geo._line(leg))):
        raise ValueError("Line disagrees with vertices")
    if any(geo._break(a, b) for a, b in zip(leg.vertices, leg.vertices[1:])):
        raise ValueError("Discontinuous leg")
    return leg


def _items(root, losses):
    index = 0

    def walk(parent):
        nonlocal index
        for node in parent:
            if node.tag == "Placemark":
                index += 1
                yield from _placemark(node, index, losses)
            elif node.tag in ("Document", "Folder"):
                props = _data(node, losses)
                if "legVertices" in props:
                    if len(props) != 1:
                        raise ValueError("Unexpected leg properties")
                    yield _leg(node, props["legVertices"], losses)
                else:
                    if props:
                        losses["container_properties"] += len(props)
                    yield from walk(node)

    yield from walk(root)


def read_kml(data: bytes) -> Review:
    """Review local UTF-8 KML. Quarantine a misaligned track as a whole."""
    losses = Counter()
    try:
        root = _tree(data, losses)
        items = tuple(geo._bounded(_items(root, losses)))
    except (ValueError, TypeError, LookupError, OverflowError, RecursionError, ET.ParseError):
        raise ValueError("Invalid or unsupported KML") from None
    return Review(items, dict(losses), hashlib.sha256(data).hexdigest())


def read_kmz(data: bytes) -> Review:
    files = read_archive(data)
    if len(files) != 1 or not next(iter(files)).lower().endswith(".kml"):
        raise ValueError("Expected one local KML overlay")
    return replace(read_kml(next(iter(files.values()))), digest=hashlib.sha256(data).hexdigest())


def _write_data(parent, props):
    if props:
        extension = ET.SubElement(parent, "ExtendedData")
        for key, value in props.items():
            field = ET.SubElement(extension, "Data", name=key)
            ET.SubElement(field, "value").text = value if isinstance(value, str) else json.dumps(value)


def _write_shape(parent, kind, coords, height=None):
    node = ET.SubElement(parent, kind if kind in _SHAPES else "MultiGeometry")
    if kind.startswith("Multi"):
        for part in coords:
            _write_shape(node, kind[5:], part, height)
        return
    suffix = ""
    if height is not None:
        ET.SubElement(node, "altitudeMode").text = "absolute"
        suffix = "," + geo._decimal(height)

    def coordinates(target, points):
        ET.SubElement(target, "coordinates").text = " ".join(
            f"{geo._decimal(lon)},{geo._decimal(lat)}{suffix}" for lon, lat in points)

    if kind == "Polygon":
        for index, ring in enumerate(coords):
            boundary = ET.SubElement(node, "innerBoundaryIs" if index else "outerBoundaryIs")
            coordinates(ET.SubElement(boundary, "LinearRing"), ring)
    else:
        coordinates(node, (coords,) if kind == "Point" else coords)


def _write_mark(row, losses):
    node = ET.Element("Placemark")
    if isinstance(row, KmlFeature):
        ET.SubElement(node, "name").text = row.label
    clock = row.time
    props = {k: v for k, v in geo._properties(row).items() if k in _FIELDS}
    if clock.observedUtcMs is not None:
        stamp = ET.SubElement(node, "TimeStamp")
        ET.SubElement(stamp, "when").text = geo._stamp(clock.observedUtcMs)
    elif clock.validFromUtcMs is not None or clock.validToUtcMs is not None:
        span = ET.SubElement(node, "TimeSpan")
        for tag, key in (("begin", "validFromUtcMs"), ("end", "validToUtcMs")):
            if key in props:
                ET.SubElement(span, tag).text = geo._stamp(props.pop(key))
    _write_data(node, props)
    pos = row.position
    height = pos.altM if pos.datum == "msl" else None
    if height is None and (pos.altM is not None or pos.datum is not None):
        losses["unsupported_altitude"] += 1
    _write_shape(node, pos.geometry.type, pos.geometry.coordinates, height)
    return ET.tostring(node, encoding="utf-8")


def write_kml(items: Iterable[Feature | Leg]) -> Export:
    """Emit a portable display line and individually timed points for each leg."""
    losses = Counter()
    out = BytesIO()

    def emit(chunk):
        if out.tell() + len(chunk) > MAX_BYTES:
            raise ValueError("KML too large")
        out.write(chunk)

    emit(f'<kml xmlns="{_KML}"><Document>'.encode())
    for item in geo._bounded(items):
        if isinstance(item, Feature):
            if item.position.geometry is None:
                losses["null_geometry"] += 1
            else:
                emit(_write_mark(item, losses))
            continue
        count = len(item.vertices)
        emit(b'<Folder><ExtendedData><Data name="legVertices"><value>'
             + str(count).encode() + b"</value></Data></ExtendedData>")
        if count > 1:
            line = geo._line(item)
            mark = ET.Element("Placemark")
            _write_shape(mark, line.type, line.coordinates)
            emit(ET.tostring(mark, encoding="utf-8"))
        for vertex in item.vertices:
            emit(_write_mark(vertex, losses))
        emit(b"</Folder>")
    emit(b"</Document></kml>")
    data = out.getvalue()
    losses.update(read_kml(data).losses)
    return Export(data, dict(losses))


def write_kmz(items: Iterable[Feature | Leg]) -> Export:
    overlay = write_kml(items)
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(zipfile.ZipInfo("doc.kml"), overlay.data, compress_type=zipfile.ZIP_DEFLATED)
    data = out.getvalue()
    read_kmz(data)
    return Export(data, overlay.losses)
