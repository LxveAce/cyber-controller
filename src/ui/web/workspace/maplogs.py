"""Map a saved or staged log and review local WiGLE exports."""

import csv
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import chain
from pathlib import Path
from stat import S_ISREG
from typing import Annotated

from src.core import map_logs, wardrive_import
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


def _overlay(body):
    try:
        review = place_kml.read_kml(body)
    except ValueError:
        raise Refused("invalid", "Choose a readable KML (up to 8 MiB) or WiGLE CSV.") from None
    points = []
    skipped = sum(review.losses.get(key, 0) for key in ("null_geometry", "misaligned_track", "empty_tracks"))
    for item in review.items:
        for feature in getattr(item, "vertices", (item,)):
            shape = feature.position.geometry
            if not shape or shape.type not in ("Point", "MultiPoint", "LineString", "MultiLineString"):
                skipped += 1
                continue
            locations = shape.coordinates
            if shape.type == "Point":
                locations = (locations,)
            elif shape.type == "MultiLineString":
                locations = chain.from_iterable(locations)
            for lon, lat in locations:
                points.append((lat, lon))
                if len(points) > wardrive_import.POINT_LIMIT:
                    raise Refused("invalid", f"File exceeds the {wardrive_import.POINT_LIMIT}-point limit.")
    if not points:
        raise Refused("invalid", "No mappable points in this KML.")
    return dict(ok=True, format="kml", points=points, rejected=skipped,
                message="Only point locations are shown. Other KML details are omitted.")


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
