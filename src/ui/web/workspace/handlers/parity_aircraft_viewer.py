"""Read a receiver snapshot or replay local aircraft evidence without claiming the feed."""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from itertools import islice
from time import time

from flask import abort, current_app, request, session

from src.core import install
from src.core.aircraft import avr, modes
from src.core.aircraft.captures import TRACK_HEADER, CaptureLibrary
from src.core.aircraft.tracker import AircraftTracker, range_bearing
from src.core.field import codec
from src.core.field.aircraft import Aircraft, AircraftPoint
from src.core.field.geo import Fix

FRAME_LIMIT = 2000
TRACK_LIMIT = 20000
CONTACT_LIMIT = 400
STALE = 60
EXPIRE = 300


def _classify(call):
    event = request.get_json()
    document = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    registry = current_app.view_functions["workspace.commands"]().get_json()
    if (call.document_id != document or call.document.revision != event["revision"]
            or registry.get("registry", registry)["revision"] != event["registryRevision"]):
        abort(409, "Aircraft document changed. Reopen the viewer.")
    if not re.fullmatch(r"(?:[A-F0-9]{6})?", call.request["selected"]):
        abort(400, "Choose a listed aircraft.")
    if not re.fullmatch(r"current|[a-f0-9]{64}", call.request["source"]):
        abort(400, "Choose a listed source.")
    return {"READ"}, set()


@dataclass
class Evidence:
    planes: list[Aircraft] = field(default_factory=list)
    routes: dict[str, list[AircraftPoint]] = field(default_factory=dict)
    emergency: dict[str, int] = field(default_factory=dict)
    rejected: int = 0
    dropped: int = 0
    checked: int = 0
    state: str = ""
    track_file: bool = False
    end: float = 0


def _replies(evidence, frames, *, replay):
    histories = {}
    tracker = AircraftTracker() if replay else None
    for stamp, frame in frames:
        evidence.checked += 1
        msg = modes.decode(frame, stamp)
        if msg is None or msg.icao in ("000000", "FFFFFF"):
            evidence.rejected += 1
            continue
        history = histories.get(msg.icao)
        if history is None:
            history = histories[msg.icao] = modes.ReplyHistory()
        if not history.admit(msg):
            evidence.rejected += 1
            continue
        if msg.emergency is not None:
            evidence.emergency[msg.icao] = msg.emergency
        if replay:
            for report in history.reports(stamp):
                tracker.update(report, now=stamp, source="rtl_adsb")
    if replay:
        evidence.planes = tracker.snapshot()
        evidence.routes = {p.icao: tracker.route(p.icao) for p in evidence.planes}
        evidence.dropped += tracker.dropped


def _session(service):
    if service is None:
        return Evidence(state="Receiver unavailable. Choose a saved source.")
    # Keep frame counts, routes and contacts on the same batch boundary.
    with service._lock:
        status = service.status()
        tracker = service._tracker
        planes = tracker.snapshot()
        routes = {p.icao: tracker.route(p.icao) for p in planes}
        frames = service._frames.since(max(0, status["frames"] - FRAME_LIMIT))
        state = status["detail"]
        if status["drive"]:
            state += " Shared with drive recorder."
        evidence = Evidence(planes, routes, state=state,
                            dropped=tracker.dropped + status["frames"] - len(frames.rows))
    _replies(evidence, frames.rows, replay=False)
    return evidence


def _frames(data, start):
    evidence = Evidence(state="Saved Mode S replies", end=start)
    frames = []
    count = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
    evidence.dropped = max(0, count - FRAME_LIMIT)
    for raw in islice(io.BytesIO(data), FRAME_LIMIT):
        line = raw.rstrip(b"\r\n")
        parsed = avr.parse(line) if len(line) <= 42 else None
        if not parsed or not line.endswith(b";") or line.count(b";") != 1:
            evidence.rejected += 1
            continue
        ticks, frame = parsed
        stamp = start + ticks / 12_000_000
        if stamp < evidence.end:
            evidence.rejected += 1
            continue
        evidence.end = stamp
        frames.append((stamp, frame))
    _replies(evidence, frames, replay=True)
    return evidence


def _track(data):
    rows = csv.reader(io.StringIO(data.decode("ascii")), strict=True)
    if next(rows, []) != TRACK_HEADER.strip().split(","):
        abort(400, "Unrecognized aircraft track.")
    tracker = AircraftTracker()
    evidence = Evidence(state="Saved track", track_file=True)
    for index, row in enumerate(rows):
        if index >= TRACK_LIMIT:
            evidence.dropped += 1
            continue
        try:
            utc, address, flight, lat, lon, alt, speed, course, climb, code = row
            if not utc.endswith("Z"):
                raise ValueError
            stamp = codec.epoch(datetime.fromisoformat(utc).timestamp())
            report = dict(hex=address, flight=flight, lat=codec.latitude(float(lat)),
                          lon=codec.longitude(float(lon)), squawk=code)
            # The capture writer stores track_deg in its historical Heading column.
            for key, value in (("alt_baro", alt), ("gs", speed), ("track", course),
                               ("baro_rate", climb)):
                if value:
                    report[key] = codec.number(float(value))
            plane = tracker.update(report, now=stamp)
            if not plane or not tracker.last_added:
                evidence.rejected += 1
            else:
                evidence.end = max(evidence.end, stamp)
        except (ValueError, OverflowError, OSError):
            evidence.rejected += 1
    evidence.planes = tracker.snapshot()
    for plane in evidence.planes:
        points = tracker.route(plane.icao)
        evidence.routes[plane.icao] = points
        evidence.dropped += plane.placements - len(points)
    evidence.dropped += tracker.dropped
    return evidence


def _drive(store, record, end):
    page = store.read(record, "aircraft", 0, TRACK_LIMIT + 1)
    if len(page.rows) > TRACK_LIMIT:
        abort(413, "This drive exceeds the aircraft record limit.")
    evidence = Evidence(state="Saved drive summary", end=end, rejected=page.dropped)
    for row in page.rows:
        try:
            plane = Aircraft.from_json(row)
            if plane.first_seen > plane.last_seen:
                raise ValueError
        except (ValueError, OverflowError):
            evidence.rejected += 1
            continue
        evidence.planes.append(plane)
        evidence.end = max(plane.last_seen, evidence.end)
    evidence.planes.sort(key=lambda p: -p.last_seen)
    evidence.dropped = max(0, len(evidence.planes) - CONTACT_LIMIT)
    return evidence


def _sources(store, library):
    sources = {}
    if store:
        for run in store.list():
            if run.state in ("stopped", "incomplete") and run.counts.get("aircraft"):
                key = sha256(f"drive:{run.id}:{run.started_at}".encode()).hexdigest()
                sources[key] = ("Drive", run.id, run.stopped_at or run.started_at)
    if library:
        for item in library.list():
            if item["epoch"] is None:
                continue
            for kind in item["types"]:
                key = sha256(f"{kind}:{item['stem']}:{item['bytes']}".encode()).hexdigest()
                sources[key] = (kind, item["stem"], item["epoch"])
    return sources


def _saved(store, library, source):
    if not source:
        abort(409, "Recording changed or unavailable. Refresh the current session.")
    kind, record, stamp = source
    if kind == "Drive":
        return _drive(store, record, stamp)
    with library._lock:
        with library._final(record, kind).open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        abort(413, "Choose a recording up to 4 MiB.")
    return _frames(data, stamp) if kind == "avr" else _track(data)


def _trail(points, now, fix, evidence):
    previous = None
    broken = False
    route = []
    for point in points:
        elapsed = point.time_utc - previous.time_utc if previous else None
        if (point.time_utc > now or max(abs(point.lat), abs(point.lon)) <= 0.000001
                or point.distance_km is not None and point.distance_km > 600
                or previous and (elapsed <= 0 or
                    range_bearing(previous, point.lat, point.lon)[0] > 2 + 0.6 * elapsed)):
            broken = True
            evidence.rejected += 1
            continue
        distance = point.distance_km
        if fix:
            distance = range_bearing(fix, point.lat, point.lon)[0]
        gap = broken or point.gap_before or bool(previous and elapsed > STALE)
        route.append(dict(time=point.time_utc, lat=point.lat, lon=point.lon,
                          altitude=point.alt_ft, range=distance, gap=gap))
        previous = point
        broken = False
    return route


def _view(evidence, now, fix, selected, nearest, live):
    rows = []
    trail = []
    for plane in evidence.planes[:CONTACT_LIMIT]:
        age = now - plane.last_seen
        if age < 0 or live and age > EXPIRE:
            continue
        points = evidence.routes.get(plane.icao, [])
        if not points and plane.position_valid and None not in (plane.pos_time, plane.lat, plane.lon):
            points = [AircraftPoint(plane.pos_time, plane.lat, plane.lon, plane.alt_baro_ft,
                                    plane.gs_kt, plane.track_deg, plane.vert_rate_fpm,
                                    plane.squawk, None, None, False)]
        route = _trail(points, now, fix, evidence)
        last = route[-1] if route else None
        position_age = now - last["time"] if last else None
        stale = last is not None and position_age > STALE
        distance = bearing = None
        if fix and last and not stale:
            distance, bearing = range_bearing(fix, last["lat"], last["lon"])
        rows.append(dict(icao=plane.icao, flight=plane.callsign, age=age, posAge=position_age,
                         stale=stale, range=distance, bearing=bearing))
        if plane.icao == selected:
            trail = route
            detail = dict(first=plane.first_seen, last=plane.last_seen,
                          source="Saved track" if evidence.track_file else plane.source,
                          category=plane.category, squawk=plane.squawk,
                          messages=None if evidence.track_file else plane.messages,
                          baro=plane.alt_baro_ft, geometric=plane.alt_geom_ft,
                          speed=plane.gs_kt, airspeed=plane.airspeed_kt, climb=plane.vert_rate_fpm,
                          heading=plane.mag_heading_deg, course=plane.track_deg,
                          strongest=plane.rssi_strongest, weakest=plane.rssi_weakest,
                          emergency=evidence.emergency.get(plane.icao) if plane.source == "rtl_adsb" else None)
            rows[-1]["detail"] = detail
    rows.sort(key=lambda row: (row["range"] if nearest and row["range"] is not None
                               else float("inf"), row["age"], row["icao"]))
    return dict(kind="aircraftView", rows=rows, trail=trail, now=now, state=evidence.state,
                origin=[fix.lat, fix.lon] if fix else None, checked=evidence.checked,
                rejected=evidence.rejected, dropped=evidence.dropped, staleAfter=STALE,
                expireAfter=EXPIRE, live=live, nearest=nearest, selected=selected,
                trackFile=evidence.track_file)


def bind(services):
    def inspect(call):
        field = services.field
        store = field.service("drive_store")
        # Building the aircraft services can recover unfinished files. current() starts GPS.
        active = field._services.copy()
        library = active.get("capture_library") or CaptureLibrary(install.aircraft_dir() / "captures")
        position = active.get("position")
        status = position.status() if position else {}
        fix = Fix.from_json(status["fix"]) if status.get("usable") and status.get("fix") else None
        key = call.request["source"]
        live = key == "current"
        try:
            sources = _sources(store, library)
            evidence = (_session(active.get("aircraft")) if live else
                        _saved(store, library, sources.get(key)))
        except (ValueError, OSError, OverflowError, csv.Error, RecursionError):
            abort(409, "Could not read aircraft evidence. Refresh the current session.")
        result = _view(evidence, time() if live else evidence.end, fix,
                       call.request["selected"], call.request["nearest"], live)
        labels = {"Drive": "Drive", "track": "Track", "avr": "Mode S"}
        result["sources"] = [dict(key=ref, label=labels[kind], time=stamp)
                             for ref, (kind, _, stamp) in sources.items()]
        result["source"] = key
        return result

    inspect.classify = _classify
    return {"aircraft.inspect": inspect}
