"""In-memory downloads of stored survey observations and tracks."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice

from src.core.field.codec import export_epoch
from src.core.field.drive import DriveSession
from src.core.field.geo import TrackPoint
from src.core.field.observation import Observation
from src.core.field.source import FileKind
from src.core.wardrive import (
    WIGLE_HEADER,
    WIGLE_NUMERIC,
    _xml_text,
    csv_line,
    to_wigle_row_full,
    wigle_preamble,
)

from . import summary_csv
from .board_feed import session_ports
from .store import SessionStore


@dataclass
class _RowCounts:
    readable: int = 0
    damaged: int = 0


def _records(store, session_id, stream, record, counts=None, *, date_field: str | None = None):
    cursor = 0
    while True:
        page = store.read(session_id, stream, cursor, 4096)
        if counts is not None:
            counts.damaged += page.dropped
        for row in page.rows:
            try:
                item = record.from_json(row)
                if date_field is not None:
                    export_epoch(getattr(item, date_field))
            except ValueError:
                if counts is None:
                    raise
                counts.damaged += 1
                continue
            if counts is not None:
                counts.readable += 1
            yield item
        if not page.rows or page.next_cursor <= cursor:
            return
        cursor = page.next_cursor


def _combined(placed):
    strongest = {}
    for obs in placed:
        if obs.source.family != "board" or not obs.address:
            yield obs
            continue
        key = (obs.kind, obs.key)
        if key not in strongest or obs.rssi > strongest[key].rssi:
            strongest[key] = obs
    yield from strongest.values()


def _wigle(session: DriveSession, observations, part: int | None) -> str:
    placed = (obs for obs in observations if obs.lat is not None and obs.rssi is not None)
    if part is None and len(session_ports(session)) > 1:
        placed = _combined(placed)
    if part is not None:
        start = 0
        for entry in session.parts:
            if entry.kind != FileKind.WIGLE:
                continue
            if entry.index == part:
                placed = islice(placed, start, start + entry.rows)
                break
            start += entry.rows
        else:
            raise ValueError("unknown WiGLE part")
    lines = [wigle_preamble(session.app_version), WIGLE_HEADER]
    omitted = 0
    for obs in placed:
        row = to_wigle_row_full(obs)
        if row is None:
            omitted += 1
        else:
            lines.append(csv_line(row, WIGLE_NUMERIC))
    if omitted:
        lines[0] += f",omittedNoAddress={omitted}"
    return "\n".join(lines) + "\n"


def _csv(observations) -> str:
    columns = (
        "kind", "address", "name", "auth", "channel", "frequency_mhz", "band",
        "rssi", "heard_at", "lat", "lon", "alt_m", "accuracy_m", "mfgr_id", "rcois", "label",
    )
    lines = [csv_line(columns)]
    for obs in observations:
        lines.append(csv_line((getattr(obs, key) for key in columns), (7, 9, 10, 11)))
    return "\n".join(lines) + "\n"


def _geojson(observations, track) -> dict:
    features = []
    for obs in observations:
        if obs.lat is None:
            continue
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [obs.lon, obs.lat]},
            "properties": {"address": obs.address, "name": obs.name, "label": obs.label, "kind": obs.kind,
                           "rssi": obs.rssi, "heard_at": obs.heard_at},
        })
    points = [[p.lon, p.lat] for p in track]
    if points:
        geometry = ({"type": "LineString", "coordinates": points} if len(points) > 1
                    else {"type": "Point", "coordinates": points[0]})
        features.append({"type": "Feature", "geometry": geometry, "properties": {"kind": "track"}})
    return {"type": "FeatureCollection", "features": features}


def _kml(observations, track) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
    ]
    for obs in observations:
        if obs.lat is None:
            continue
        lines.append(
            f"<Placemark><name>{_xml_text(obs.label or obs.name or obs.address)}</name>"
            f"<description>{obs.address or ''}</description>"
            f"<Point><coordinates>{obs.lon},{obs.lat}</coordinates></Point></Placemark>"
        )
    points = [f"{p.lon},{p.lat}" for p in track]
    if points:
        shape = "LineString" if len(points) > 1 else "Point"
        lines.append(f"<Placemark><name>Track</name><{shape}><coordinates>"
                     f"{' '.join(points)}</coordinates></{shape}></Placemark>")
    lines.append("</Document></kml>")
    return "\n".join(lines)


def _gpx(track) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="Cyber Controller" xmlns="http://www.topografix.com/GPX/1/1">',
        "<trk><trkseg>",
    ]
    for p in track:
        instant = datetime.fromtimestamp(p.time_utc, UTC).isoformat().removesuffix("+00:00")
        height = "" if p.alt_m is None else f"<ele>{p.alt_m}</ele>"
        lines.append(f'<trkpt lat="{p.lat}" lon="{p.lon}">{height}<time>{instant}Z</time></trkpt>')
    lines.append("</trkseg></trk></gpx>")
    return "\n".join(lines)


def export(store: SessionStore, id: str, fmt: str,
           part: int | None = None) -> tuple[str, bytes, str, int | None] | None:
    """Return the download and unread count, or None if every input row was damaged."""
    session = store.load(id)
    counts = _RowCounts() if part is None else None
    observations = _records(store, id, "observations", Observation, counts,
                            date_field="heard_at" if fmt in ("wigle", "summary") else None)
    track = _records(store, id, "track", TrackPoint, counts,
                     date_field="time_utc" if fmt == "gpx" else None)

    def attachment(name, text, mime):
        if counts is not None and counts.damaged and not counts.readable:
            return None
        return name, text.encode(), mime, counts.damaged if counts is not None else None

    if part is not None and (fmt != "wigle" or type(part) is not int):
        raise ValueError("expected a WiGLE part index")
    if fmt == "wigle":
        text = _wigle(session, observations, part)
        stem = id if part is None else f"{id}-{part}"
        return attachment(f"{stem}.wigle.csv", text, "text/csv")
    if fmt == "summary":
        return attachment(f"{id}.summary.csv", summary_csv.summarize(observations), "text/csv")
    if fmt == "csv":
        return attachment(f"{id}.csv", _csv(observations), "text/csv")
    if fmt == "kml":
        return attachment(f"{id}.kml", _kml(observations, track),
                          "application/vnd.google-earth.kml+xml")
    if fmt == "gpx":
        return attachment(f"{id}.gpx", _gpx(track), "application/gpx+xml")
    if fmt == "geojson":
        data = _geojson(observations, track)
        mime = "application/geo+json"
    elif fmt == "json":
        data = {
            "session": session.to_json(),
            "observations": [obs.to_json() for obs in observations],
            "track": [point.to_json() for point in track],
        }
        mime = "application/json"
    else:
        raise ValueError("unknown survey format")
    return attachment(f"{id}.{fmt}", json.dumps(data, allow_nan=False), mime)
