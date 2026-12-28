"""Map a saved or staged log and review local WiGLE exports."""

import csv
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import Annotated
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree as safe_xml

from src.core import map_logs, wardrive_import
from src.core.field.codec import latitude, longitude
from src.core.field.source import FileKind
from src.core.geo import place_kml

from .kit import staging
from .kit.commands import Offer, Refused, Shown, Subject
from .kit.web_context import STAGED

FORMATS = {"kml": "KML", "wigle": "WiGLE CSV", "div_native": "ESP32-DIV CSV",
           "netxml": "Kismet NetXML", "kismet": "Kismet database"}
EXPORTS = {"library.saveKML": "KML", "library.saveGPX": "GPX", "library.saveGeoJSON": "GeoJSON"}
WARNING = ("Exports include network names, addresses and locations. "
           "Each copy stays in the app's local folder.")
CHANGED = "The log changed. Open it again."


@dataclass(frozen=True)
class Point:
    id: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Plot:
    batches: list[list[Point]]


@dataclass(frozen=True)
class Preview:
    name: str
    format: str
    map: Annotated[Plot, Shown(view="log-map")]
    count: Annotated[int, Shown(label="Unique points")]
    rejected: Annotated[int, Shown(label="Rejected rows")]
    rejected_rows: Annotated[list[int], Shown(hidden=True)]
    skipped_oversize: Annotated[int, Shown(label="Of those, over 64 KiB")]
    note: Annotated[str, Shown(label="")]
    analyze: Offer | None


@dataclass(frozen=True)
class Channel:
    channel: int
    count: int


@dataclass(frozen=True)
class Summary:
    networks: int
    with_gps: Annotated[int, Shown(label="With GPS")]
    open: int
    wpa: Annotated[int, Shown(label="WPA")]
    wep: Annotated[int, Shown(label="WEP")]
    other: int
    band_24ghz: Annotated[int, Shown(label="2.4 GHz")]
    band_5ghz: Annotated[int, Shown(label="5 GHz")]
    rssi_weakest: Annotated[int | None, Shown(label="Weakest", unit="dBm")]
    rssi_strongest: Annotated[int | None, Shown(label="Strongest", unit="dBm")]
    top_channels: list[Channel]


@dataclass(frozen=True)
class Report:
    name: str
    count: Annotated[int, Shown(label="Mappable points")]
    summary: Summary
    plan: Annotated[str, Shown(label="Channel coverage plan")]
    note: Annotated[str, Shown(label="", tone="warning")]
    kml: Offer | None
    gpx: Offer | None
    geojson: Offer | None


@dataclass(frozen=True)
class Saved:
    format: str
    name: str
    message: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Log:
    name: str
    path: str
    expected: tuple[int, str]
    body: bytes | None = field(default=None, repr=False)

    def subject(self, request, kind):
        facts = (("session", request.session), ("digest", self.expected[1]),
                 ("format", kind), ("folder", "map-exports"))
        return Subject("map-log", request.ref, facts)

    def convert(self, **options):
        if self.body is not None:
            return map_logs._convert_body(options, self.body, self.expected[1])
        return map_logs._convert_file(dict(path=self.path, **options), expected=self.expected)


@dataclass(frozen=True)
class Staged:
    ref: str
    session: str = "staged"


@contextmanager
def _staged(call, request):
    from .handlers import drivefiles

    owner = staging.Owner(staging.session_id(), call.user, call.document_id,
                          "library.browse", "file", call.revision)
    with call.services.get(STAGED).borrow(owner, request.ref) as item:
        body = item.handle.read(wardrive_import.TEXT_FILE_LIMIT + 1)
        if len(body) != item.ref.size or sha256(body).hexdigest() != item.digest:
            raise Refused("conflict", CHANGED)
        if not isinstance(request, Staged) and (not item.previewed or request.digest != item.digest):
            raise Refused("conflict", CHANGED)
        log = Log(drivefiles._clean(item.ref.name), "", (item.ref.size, item.digest), body)
        if call.command["id"] not in EXPORTS:
            yield log
            return
    # A clear after this point cannot undo a confirmed save of the verified bytes.
    # Releasing the borrow first keeps that save from being reported as refused.
    yield log


def eligible(item, name):
    if not item.sha256:
        return False
    if item.kind == FileKind.UNKNOWN:
        return name.lower().endswith((".csv", ".xml", ".netxml", ".kismet"))
    return item.kind == FileKind.WIGLE


@contextmanager
def selected(call, request):
    from .handlers import drivefiles

    try:
        if request.session == "staged":
            with _staged(call, request) as log:
                yield log
            return
        store = drivefiles._store(call)
        with store._io:
            session = drivefiles._session(call, request)
            group, name, item = drivefiles._file(session, request)
            if not eligible(item, name):
                raise Refused("invalid", "Unsupported wardrive format.")
            path = store._saved_file(session, group, name)
        # Appends to other recordings need the same lock while this log is being read.
        info = path.lstat()
        if not S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != item.bytes:
            raise Refused("conflict", CHANGED)
        digest = item.sha256.lower()
        if getattr(request, "digest", digest) != digest:
            raise Refused("conflict", "The log changed. Analyze it again before saving.")
        yield Log(drivefiles._clean(name), str(path), (item.bytes, digest))
    except wardrive_import.ImportFailure as error:
        raise Refused("conflict", error.message) from error
    except FileNotFoundError as error:
        raise Refused("missing", "That log was not found.") from error
    except OSError as error:
        raise Refused("conflict", "The app cannot read that log.") from error
    except (csv.Error, ValueError, OverflowError) as error:
        raise Refused("invalid", "Could not read this WiGLE CSV.") from error


def subjects(call, request):
    with selected(call, request) as log:
        if log.body is None:
            map_logs._read_log(log.path, expected=log.expected)
        return (log.subject(request, EXPORTS[call.command["id"]]),)


def checked(call, request, log):
    kind = EXPORTS[call.command["id"]]
    if log.subject(request, kind).encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    return kind


def question(call, request):
    with selected(call, request) as log:
        kind = checked(call, request, log)
        return f"Save {log.name} ({request.ref[:10]}) as {kind}? {WARNING}"


def save(call, request) -> Saved:
    with selected(call, request) as log:
        kind = checked(call, request, log)
        reply = log.convert(digest=request.digest, format=kind.lower())
    name = Path(reply["saved"]).name
    return Saved(kind, name, f"Saved {name} in the app's map-exports folder.")


# A preview needs only the positions. Styles, links, labels and extension data
# must neither supply coordinates nor veto a placemark because of their text.
_CONTAINERS = {"Document", "Folder", "Placemark"}
_SHAPES = {"Point", "LineString", "MultiGeometry", "gx:Track", "gx:MultiTrack"}
_MAP_CHILDREN = {
    "kml": _CONTAINERS, "Document": _CONTAINERS, "Folder": _CONTAINERS,
    "Placemark": _SHAPES, "MultiGeometry": _SHAPES,
    "Point": {"coordinates"}, "LineString": {"coordinates"},
    "gx:MultiTrack": {"gx:Track"}, "gx:Track": {"gx:coord"},
}


def _kml_locations(body):
    if len(body) > place_kml.MAX_BYTES:
        raise ValueError("KML too large")
    events = safe_xml.iterparse(BytesIO(body), events=("start", "end"),
                                forbid_dtd=True, forbid_entities=True, forbid_external=True)
    stack = []
    points = {}
    elements = marks = vertices = skipped = 0
    mark_start = 0
    for event, node in events:
        if event == "start":
            elements += 1
            if elements > place_kml.MAX_ROWS * 10 or len(stack) >= place_kml.MAX_DEPTH:
                raise ValueError("Excessive KML")
            tag = node.tag.removeprefix("{" + place_kml._KML + "}")
            if tag.startswith("{" + place_kml._GX + "}"):
                tag = "gx:" + tag.partition("}")[2]
            if not stack and tag != "kml":
                raise ValueError("Expected KML")
            if stack and tag not in _MAP_CHILDREN.get(stack[-1], ()):
                tag = None
            stack.append(tag)
            if tag == "Placemark":
                marks += 1
                if marks > place_kml.MAX_ROWS:
                    raise ValueError("Too many placemarks")
                mark_start = vertices
            continue

        tag = stack.pop()
        if tag == "Placemark" and vertices == mark_start:
            skipped += 1
        if tag in ("coordinates", "gx:coord"):
            text = (node.text or "").strip()
            track = tag == "gx:coord"
            tokens = (text,) if track and text else text.split(None, wardrive_import.POINT_LIMIT)
            if len(node) or (stack[-1] == "Point" and len(tokens) != 1):
                raise ValueError("Invalid coordinates")
            # Count all vertices against the reader limit before merging duplicates.
            vertices += len(tokens)
            if vertices > wardrive_import.POINT_LIMIT:
                raise Refused("invalid", f"File exceeds the {wardrive_import.POINT_LIMIT}-point limit.")
            for token in tokens:
                (lon, lat), _ = place_kml._coordinate(token, None if track else ",")
                points[latitude(lat), longitude(lon)] = None
        node.clear()
    return list(points), skipped


def _overlay(body):
    try:
        points, skipped = _kml_locations(body)
    except (ValueError, LookupError, ParseError):
        raise Refused("invalid", "Choose a readable KML (up to 8 MiB) or WiGLE CSV.") from None
    if not points:
        raise Refused("invalid", "No mappable points in this KML.")
    return dict(ok=True, format="kml", points=points, rejected=skipped,
                message="Repeated locations are shown once. Other KML details are omitted.")


def browse(call, key, analyze) -> Preview:
    request = Staged(key)
    with selected(call, request) as log:
        if wardrive_import._without_leading_marks_and_blanks(log.body).startswith(b"<"):
            data = _overlay(log.body)
        else:
            data = wardrive_import.import_text(log.body, wigle_only=True)
        return _preview(log, data, request, analyze)


def preview(call, request, analyze) -> Preview:
    with selected(call, request) as log:
        data = wardrive_import.import_file(log.path, expected=log.expected)
    return _preview(log, data, request, analyze)


def _preview(log, data, request, analyze):
    if not data["ok"] and data["code"] != "no_points":
        raise Refused("missing" if data["code"] == "not_found" else "conflict", data["message"])
    fmt = data["format"]
    points = [Point(str(i), lat, lon)
              for i, (lat, lon, *_) in enumerate(data.get("points", []), 1)]
    plot = Plot([points[i:i + 500] for i in range(0, len(points), 500)])
    offer = None
    if fmt == "wigle":
        offer = analyze.offer(session=request.session, ref=request.ref, digest=log.expected[1])
    rejected = data.get("rejected_rows", [])
    note = data.get("message", "")
    if rejected:
        unit = {"netxml": "networks", "kismet": "Wi-Fi records"}.get(fmt, "data rows")
        note += f" First rejected {unit}: " + ", ".join(map(str, rejected)) + "."
    return Preview(log.name, FORMATS[fmt], plot, len(points), data.get("rejected", 0),
                   rejected, data.get("skipped_oversize", 0), note.strip(), offer)


def analyze(call, request, actions) -> Report:
    with selected(call, request) as log:
        reply = log.convert(nodes=3 if request.nodes is None else request.nodes)
    summary = reply["summary"]
    summary["top_channels"] = [Channel(*pair) for pair in summary["top_channels"]]
    count = reply["count"]
    note = WARNING if count else "Export needs at least one Wi-Fi point with a valid location."
    offers = {EXPORTS[action.id].lower(): action.offer(
        session=request.session, ref=request.ref, digest=reply["digest"]) if count else None
        for action in actions}
    return Report(log.name, count, Summary(**summary), reply["plan"], note, **offers)
