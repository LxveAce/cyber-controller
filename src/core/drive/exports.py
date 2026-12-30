"""In-memory downloads of stored survey observations and tracks."""

import gzip
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from src.core.aircraft import files as aircraft
from src.core.field.codec import export_epoch
from src.core.field.drive import DriveSession
from src.core.field.source import FileKind
from src.core.field.streams import AIRCRAFT, MESH_NODES, OBSERVATIONS, TRACK
from src.core.lora.files import write_mesh_files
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
from .front import Front

SNAPSHOTS = {AIRCRAFT.name: AIRCRAFT, "mesh": MESH_NODES}


@dataclass
class _RowCounts:
    readable: int = 0
    damaged: int = 0

    def read(self, front, id, source, *, part=None, date_field=None):
        records = front.records(id, source, part=part)
        for item in records:
            if date_field:
                try:
                    export_epoch(getattr(item, date_field))
                except ValueError:
                    self.damaged += 1
                    continue
            self.readable += 1
            yield item
        self.damaged += records.damaged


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


def export(front: Front, id: str, fmt: str,
           part: int | None = None) -> tuple[str, bytes, str, int | None] | None:
    """Return the download and unread count, or None if every input row was damaged."""
    session = front.session(id)
    if part is not None:
        if fmt != "wigle" or type(part) is not int:
            raise ValueError("expected a WiGLE part index")
        if not any(p.index == part and p.kind == FileKind.WIGLE for p in session.parts):
            raise ValueError("unknown WiGLE part")

    counts = _RowCounts()
    observations = counts.read(front, id, OBSERVATIONS, part=part,
                               date_field="heard_at" if fmt in ("wigle", "summary") else None)
    track = counts.read(front, id, TRACK, date_field="time_utc" if fmt == "gpx" else None)

    def attachment(name, text, mime):
        if counts.damaged and not counts.readable:
            return None
        unread = counts.damaged if part is None or counts.damaged else None
        return name, text.encode(), mime, unread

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
        # The database makes the next index explicit even when the parts already imply it.
        implicit = replace(session, next_part=None)
        if session.next_index() == implicit.next_index():
            session = implicit
        data = {
            "session": session.to_json(),
            OBSERVATIONS.name: [obs.to_json() for obs in observations],
            TRACK.name: [point.to_json() for point in track],
        }
        mime = "application/json"
    else:
        raise ValueError("unknown survey format")
    return attachment(f"{id}.{fmt}", json.dumps(data, allow_nan=False), mime)


def snapshot_files(front: Front, id: str, fmt: str, *,
                   at: float | None = None) -> tuple[dict[str, bytes], int] | None:
    """Return the unzipped members and unread count, or None for wholly damaged data."""
    table = SNAPSHOTS.get(fmt)
    if table is None:
        raise ValueError("unknown snapshot format")
    stem = "quartermaster_" + id
    kept = front.kept(id, table, limit=20_000)
    rows = list(kept)
    damaged = kept.damaged

    def write(records):
        stored = [one.row for one in records]
        if table is AIRCRAFT:
            return aircraft.write_drive_files(stored, stem)
        return write_mesh_files(stored, (), stem)

    try:
        files = write(rows)
    except (ValueError, OSError, OverflowError):
        # The system date formatter may refuse a valid stored timestamp.
        readable = []
        for row in rows:
            try:
                write([row])
            except (ValueError, OSError, OverflowError):
                damaged += 1
            else:
                readable.append(row)
        rows = readable
        files = write(rows)
    if not files:
        if damaged:
            return None
        raise FileNotFoundError
    if at is not None:
        _at_export_time(files, stem, fmt, rows, at)
    return files, damaged


def _at_export_time(files, stem, fmt, rows, at):
    # The writers stamp both the gzip header and the snapshot. Compare at one instant.
    name = f"{stem}.{fmt}.json.gz"
    raw = gzip.decompress(files[name])
    now = json.loads(raw)["now"]
    if fmt == AIRCRAFT.name:
        # Aircraft ages are relative to the stamp. Only replace bytes the encoder reproduces.
        planes = [one.record for one in rows]
        if aircraft._encode(planes, stem, now)[name] == files[name]:
            files[name] = aircraft._encode(planes, stem, at)[name]
    else:
        stamp = b'"now":' + str(now).encode()
        raw = raw.replace(stamp, b'"now":' + str(at).encode(), 1)
        files[name] = gzip.compress(raw, mtime=int(at))
