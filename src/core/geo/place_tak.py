"""Private local CoT markers and version 2 mission packages.

Callers supply already reviewed projections and keep the exact returned bytes
for confirmation. UIDs are fresh per export. Inventory, identifiers, geography
and times belong to the private review. No file path or transport is resolved.
"""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from defusedxml import ElementTree as safe_xml

from ..field.codec import integer, nonnegative, note
from . import place_geometry as geo
from .place_geometry import Export, Feature, Leg, Review
from .place_kml import MAX_MEMBERS, read_archive, read_kml, write_kml
from .place_record import Clock, Geometry, Position

_MANIFEST = "MANIFEST/manifest.xml"
_CREDIT = "Credit: "
_UNKNOWN = 999999
_MARKER = "b-m-p-s-m"
_MANUAL = {"h-g-i-g-o", "h-e"}
_PRIVATE = {
    "contact": {"callsign", "phone", "email"},
    "remarks": set(),
    "__group": {"name", "role"},
    "takv": {"device", "platform", "os", "version"},
    "uid": {"Droid"},
    "usericon": {"iconsetpath"},
    "precisionlocation": {"altsrc", "geopointsrc"},
}
_UNSUPPORTED = re.compile(
    r"plugin|mandatory|required|must[-_]?understand|critical|setting|pref|attachment|"
    r"action|script|credential|password|archive|link|href|url|endpoint|file|track|route|"
    r"sensor|shape|geofence|command|import|delete|^__|^marti$|^flow-tags$",
    re.I,
)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class CotPoint(Feature):
    """The event time is independent of both the plan interval and any observation."""

    event_utc_ms: float
    uid: str | None = None
    cot_type: str = _MARKER
    how: str = "h-g-i-g-o"
    ce_m: float | None = None
    le_m: float | None = None
    argb: int | None = None

    def __post_init__(self):
        Feature.__post_init__(self)
        start, stale = self.time.validFromUtcMs, self.time.validToUtcMs
        if (start is None or stale is None or start >= stale
                or nonnegative(self.event_utc_ms) >= stale):
            raise ValueError("Expected an event time and explicit validity before expiry")
        if self.cot_type != _MARKER or self.how not in _MANUAL:
            raise ValueError("Only manually placed static markers are supported")
        if self.position.geometry is None or self.position.geometry.type != "Point":
            raise ValueError("Expected a placed point")
        for value in (self.ce_m, self.le_m):
            if value is not None and nonnegative(value) == _UNKNOWN:
                raise ValueError("Use an absent measurement for unknown error")
        if self.argb is not None:
            integer(self.argb, -(2**31), 2**31 - 1)

    def status_at(self, utc_ms: float) -> str:
        if nonnegative(utc_ms) < self.time.validFromUtcMs:
            return "future"
        return "historical" if utc_ms >= self.time.validToUtcMs else "current"


@dataclass(frozen=True, slots=True, repr=False)
class PackageEntry:
    path: str
    digest: str
    count: int


@dataclass(frozen=True, slots=True, repr=False)
class PackageReview(Review):
    uid: str
    name: str
    credit: str | None
    inventory: tuple[PackageEntry, ...]


def _xml(data: bytes) -> ET.Element:
    if not isinstance(data, bytes) or not 0 < len(data) <= 65536:
        raise ValueError("Expected a bounded XML marker or manifest")
    if not data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        raise ValueError("Binary TAK and protobuf are unsupported. Choose a local XML file.")
    try:
        text = data.decode("utf-8-sig")
        declaration = re.match(r"<\?xml\s+[^?]*\?>", text)
        if declaration and re.search(r"""encoding\s*=\s*['"](?!utf-8['"])""", declaration[0], re.I):
            raise ValueError
        if "\0" in text or "<!" in text or "<?" in text[declaration.end() if declaration else 0:]:
            raise ValueError
        parser = safe_xml.iterparse(BytesIO(data), events=("start", "end", "start-ns"),
                                    forbid_dtd=True, forbid_entities=True, forbid_external=True)
        depth = count = 0
        for event, node in parser:
            if event == "start-ns":
                raise ValueError
            if event == "start":
                count += 1
                depth += 1
                if count > 512 or depth > 4 or len(node.attrib) > 16 or len(node.tag) > 80:
                    raise ValueError
                for key, value in node.attrib.items():
                    if len(key) > 80 or len(value) > geo.MAX_FIELD:
                        raise ValueError
                    geo._plain(value)
            else:
                depth -= 1
        for node in parser.root.iter():
            value = node.text or ""
            if len(value) > geo.MAX_FIELD or (node.tail or "").strip():
                raise ValueError
            if value.strip():
                if node.tag != "remarks":
                    raise ValueError
                geo._plain(value)
        return parser.root
    except (ValueError, ET.ParseError, LookupError):
        raise ValueError("Invalid or unsupported marker or manifest XML") from None


def _uid(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("Invalid local identifier")
    return value


def _detail(node, losses):
    if node.attrib:
        raise ValueError("Unsupported detail attributes")
    color = None
    for field in node:
        key = field.tag.lower()
        if len(field):
            raise ValueError("Unsupported nested marker detail")
        if key == "color":
            if (color is not None or field.attrib.keys() != {"argb"}
                    or not re.fullmatch("-?[0-9]{1,10}", field.get("argb"))):
                raise ValueError("Invalid marker color")
            color = int(field.get("argb"))
            continue
        if (field.attrib.keys() - _PRIVATE.get(key, {"value"})
                or (key not in _PRIVATE and _UNSUPPORTED.search(key))):
            raise ValueError("Unsupported mandatory, active or plugin detail")
        losses["private_detail" if key in _PRIVATE else "unknown_detail"] += 1
    return color


def _utc(text):
    if not text.endswith("Z"):
        raise ValueError("Expected UTC")
    return geo._clock(text).observedUtcMs


def read_cot(data: bytes) -> Review:
    """Review one CoT 2.0 XML marker. Optional unreviewed detail never leaves the reader."""
    root = _xml(data)
    if (root.tag != "event" or root.get("version") != "2.0"
            or root.attrib.keys() != {"version", "type", "uid", "how", "time", "start", "stale"}
            or [node.tag for node in root] not in (["point"], ["point", "detail"])):
        raise ValueError("Expected one static CoT 2.0 point")
    point = root[0]
    if len(point) or point.attrib.keys() != {"lat", "lon", "hae", "ce", "le"}:
        raise ValueError("Expected explicit coordinates, HAE, CE and LE")
    losses = Counter()
    color = _detail(root[1], losses) if len(root) == 2 else None
    try:
        values = {key: geo._numeric(value) for key, value in point.attrib.items()}
        hae, ce, le = (None if values[k] == _UNKNOWN else values[k] for k in ("hae", "ce", "le"))
        position = Position(role="reference", state="placed", altM=hae,
                            datum="ellipsoid" if hae is not None else None,
                            geometry=Geometry.point(lon=values["lon"], lat=values["lat"]))
        clock = Clock(basis="imported_utc", validFromUtcMs=_utc(root.get("start")),
                      validToUtcMs=_utc(root.get("stale")))
        marker = CotPoint(position, clock, uid=_uid(root.get("uid")), cot_type=root.get("type"),
                          how=root.get("how"), event_utc_ms=_utc(root.get("time")),
                          ce_m=ce, le_m=le, argb=color)
    except (ValueError, OverflowError):
        raise ValueError("Invalid or unsupported static marker, time or measurement") from None
    return Review((marker,), dict(losses), hashlib.sha256(data).hexdigest())


def _measurement(value):
    return str(_UNKNOWN) if value is None else geo._decimal(value)


def write_cot(point: CotPoint) -> Export:
    """Write a planned point with a file-scoped identity and explicit UTC validity."""
    output = _encode_cot(point, str(uuid4()))
    read_cot(output.data)
    return output


def _encode_cot(point, uid):
    if not isinstance(point, CotPoint) or point.position.role != "planned":
        raise ValueError("Only reviewed planned markers can be saved as CoT")
    pos, clock = point.position, point.time
    losses = Counter()
    omitted = geo._properties(point)
    for key in omitted.keys() - {"role", "state", "basis", "validFromUtcMs", "validToUtcMs",
                                "altM", "datum", "sourceAlias", "method", "gapBefore"}:
        losses[key] += 1
    if pos.method != "unknown":
        losses["method"] += 1
    if clock.gapBefore:
        losses["gapBefore"] += 1
    if point.source_alias:
        losses["source_alias"] += 1
    if point.uid:
        losses["replaced_uid"] += 1
    height = pos.altM if pos.datum == "ellipsoid" else None
    if height == _UNKNOWN:
        raise ValueError("This height is reserved for unknown HAE")
    if height is None and pos.altM is not None:
        losses["unsupported_altitude"] += 1
    root = ET.Element("event", version="2.0", uid=uid, type=point.cot_type,
                      how=point.how, time=geo._stamp(point.event_utc_ms),
                      start=geo._stamp(clock.validFromUtcMs), stale=geo._stamp(clock.validToUtcMs))
    lon, lat = pos.geometry.coordinates
    ET.SubElement(root, "point", lat=geo._decimal(lat), lon=geo._decimal(lon),
                  hae=_measurement(height), ce=_measurement(point.ce_m),
                  le=_measurement(point.le_m))
    detail = ET.SubElement(root, "detail")
    if point.argb is not None:
        ET.SubElement(detail, "color", argb=str(point.argb))
    return Export(ET.tostring(root, encoding="utf-8"), dict(losses))


def _parameters(parent, allowed):
    values = {}
    for node in parent:
        key = node.get("name")
        if (node.tag != "Parameter" or len(node) or node.attrib.keys() != {"name", "value"}
                or key not in allowed or key in values or not node.get("value").strip()):
            raise ValueError("Unsupported or duplicate package parameter")
        values[key] = node.get("value")
    return values


def _manifest(files):
    if _MANIFEST not in files:
        raise ValueError("Missing package manifest")
    root = _xml(files[_MANIFEST])
    if (root.tag != "MissionPackageManifest" or root.attrib != {"version": "2"}
            or [node.tag for node in root] != ["Configuration", "Contents"]
            or root[0].attrib or root[1].attrib or not len(root[1])):
        raise ValueError("Expected a version 2 overlay package")
    config = _parameters(root[0], {"uid", "name", "remarks"})
    if not {"name", "uid"} <= config.keys():
        raise ValueError("Missing package identity")
    _uid(config["uid"])
    note(config["name"])
    entries = {}
    for node in root[1]:
        path = node.get("zipEntry")
        if (node.tag != "Content" or node.attrib.keys() - {"zipEntry", "ignore"}
                or node.get("ignore", "false") != "false" or path not in files
                or path in entries or re.search(
                    r"(^|/)(manifest|attachments?|settings|plugins?)/", path, re.I)):
            raise ValueError("Unsupported or unresolved package entry")
        entries[path] = _parameters(node, {"uid"} if path.lower().endswith(".cot") else set())
    if set(files) != {_MANIFEST, *entries}:
        raise ValueError("Package contains undeclared files")
    return config, entries


def _features(items):
    for item in items:
        if isinstance(item, Leg):
            yield from item.vertices
        else:
            yield item


def _overlay(path, data):
    if path.lower().endswith(".cot"):
        return read_cot(data)
    if path.lower().endswith(".kml"):
        review = read_kml(data)
        roles = {"planned", "reference"}
    elif path.lower().endswith(".gpx"):
        review = geo.read_gpx(data)
        roles = {"planned"}
    else:
        raise ValueError("Expected a CoT marker, KML overlay or GPX route")
    if (not review.items or review.losses.keys() - {"styling", "container_names"}
            or any(row.position.role not in roles or row.position.geometry is None
                   or row.time.observedUtcMs is not None for row in _features(review.items))):
        raise ValueError("Expected an intact static overlay or planned route")
    return review


def read_package(data: bytes) -> PackageReview:
    """Resolve all declared entries in order. Keep each file's digest and item count."""
    files = read_archive(data)
    config, entries = _manifest(files)
    inventory = []
    items = []
    losses = Counter()
    seen = set()
    for path, params in entries.items():
        review = _overlay(path, files[path])
        first = review.items[0]
        if isinstance(first, CotPoint):
            if first.uid in seen or params.get("uid", first.uid) != first.uid:
                raise ValueError("Duplicate or unresolved marker identity")
            seen.add(first.uid)
        inventory.append(PackageEntry(path, review.digest, len(review.items)))
        items.extend(review.items)
        losses.update(review.losses)
    remarks = config.get("remarks", "")
    credit = note(remarks[len(_CREDIT):]) if remarks.startswith(_CREDIT) else None
    if not credit or not credit.strip():
        credit = None
        losses["missing_attribution"] += 1
        if remarks:
            losses["private_remarks"] += 1
    return PackageReview(tuple(geo._bounded(items)), dict(losses), hashlib.sha256(data).hexdigest(),
                         config["uid"], config["name"], credit, tuple(inventory))


def _payloads(items, profile):
    if profile == "cot":
        if len(items) >= MAX_MEMBERS:
            raise ValueError("Too many markers for a package")
        for point in items:
            uid = str(uuid4())
            yield f"{uid}/{uid}.cot", uid, _encode_cot(point, uid)
    elif profile == "kml":
        yield "overlays/plan.kml", None, write_kml(items)
    elif profile == "gpx":
        yield "overlays/plan.gpx", None, geo.write_gpx(items)
    else:
        raise ValueError("Choose KML, GPX or static CoT XML. Binary protobuf is unsupported.")


def write_package(items: Iterable[Feature | Leg], *, profile: str, credit: str) -> Export:
    """Package one reviewed overlay profile. Never accept caller-supplied files or paths."""
    geo._plain(note(credit))
    rows = tuple(geo._bounded(items))
    if not credit.strip() or not rows:
        raise ValueError("Provide a plan and attribution")
    for row in _features(rows):
        if (row.position.role != "planned" or row.position.geometry is None
                or (profile != "cot" and isinstance(row, CotPoint))):
            raise ValueError("Choose matching planned overlays with geometry")
    root = ET.Element("MissionPackageManifest", version="2")
    config = ET.SubElement(root, "Configuration")
    for key, value in (("uid", str(uuid4())), ("name", "Planned overlays"),
                       ("remarks", _CREDIT + credit)):
        ET.SubElement(config, "Parameter", name=key, value=value)
    contents = ET.SubElement(root, "Contents")
    out = BytesIO()
    losses = Counter()
    with ZipFile(out, "w") as archive:
        for path, uid, payload in _payloads(rows, profile):
            entry = ET.SubElement(contents, "Content", zipEntry=path, ignore="false")
            if uid:
                ET.SubElement(entry, "Parameter", name="uid", value=uid)
            archive.writestr(ZipInfo(path), payload.data, compress_type=ZIP_DEFLATED)
            losses.update(payload.losses)
        archive.writestr(ZipInfo(_MANIFEST), ET.tostring(root, encoding="utf-8"),
                         compress_type=ZIP_DEFLATED)
    data = out.getvalue()
    read_package(data)
    return Export(data, dict(losses))
