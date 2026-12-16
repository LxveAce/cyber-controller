"""Aircraft drive summaries and their compressed position snapshots."""

import csv
import gzip
import io
import json
import re
import time
import zlib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from ..field import codec, files
from ..field.aircraft import Aircraft, AircraftPoint
from ..field.source import FileKind, SourceRef

STEM = r"quartermaster_[0-9]{8}-[0-9]{6}(?:-[0-9]+)?"
_UTC = "%Y-%m-%d %H:%M:%S"
_MAX_BYTES = 16 * 1024 * 1024
_POINT = ("Km", "Latitude", "Longitude", "AltitudeFt", "SpeedKt", "Track", "Time")
_HEADER = [
    "ICAO", "Callsign", "Squawk", "Category", "FirstSeen", "LastSeen",
    "StrongestRSSI", "WeakestRSSI",
    *(prefix + col for prefix in ("Closest", "Furthest") for col in _POINT),
]


def csv_number(value: float | None, spec: str = "") -> str:
    if value is None:
        return ""
    number = codec.number(value)
    if not spec and number.is_integer():
        number = int(number)
    # A validated negative number needs a minus sign without the spreadsheet text guard.
    return codec.csv_field(format(number, spec)).removeprefix("'")


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime(_UTC)


def _columns(point: AircraftPoint | None) -> list[str]:
    if point is None:
        return [""] * len(_POINT)
    return [
        csv_number(point.distance_km, ".2f"), csv_number(point.lat, ".6f"),
        csv_number(point.lon, ".6f"), csv_number(point.alt_ft), csv_number(point.gs_kt),
        csv_number(point.track_deg), _utc(point.time_utc),
    ]


def _summary(plane: Aircraft) -> str:
    return ",".join([
        plane.icao.lower(), codec.csv_field(plane.callsign), codec.csv_field(plane.squawk),
        codec.csv_field(plane.category), _utc(plane.first_seen), _utc(plane.last_seen),
        csv_number(plane.rssi_strongest, ".1f"), csv_number(plane.rssi_weakest, ".1f"),
        *_columns(plane.closest), *_columns(plane.furthest),
    ])


def _snapshot(plane: Aircraft, now: float) -> dict:
    row = {
        "hex": plane.icao.lower(), "seen": round(max(0.0, now - plane.last_seen), 1),
        "flight": plane.callsign, "squawk": plane.squawk, "category": plane.category,
        "alt_baro": plane.alt_baro_ft,
    }
    if plane.rssi_strongest is not None:
        row["rssi"] = round(plane.rssi_strongest, 1)
    if (point := plane.closest) is not None:
        row.update(lat=round(point.lat, 6), lon=round(point.lon, 6), alt_baro=point.alt_ft,
                   gs=point.gs_kt, track=point.track_deg,
                   seen_pos=round(max(0.0, now - point.time_utc), 1))
    return {key: value for key, value in row.items() if value not in ("", None)}


def stem_time(stem: str) -> float:
    if not re.fullmatch(STEM, stem):
        raise ValueError("invalid aircraft file name")
    stamp = datetime.strptime(stem.removeprefix("quartermaster_")[:15], "%Y%m%d-%H%M%S")
    return stamp.replace(tzinfo=UTC).timestamp()


def _encode(planes: list[Aircraft], stem: str, now: float) -> dict[str, bytes]:
    if not planes:
        return {}
    if not stem:
        start = min(p.first_seen for p in planes)
        stem = datetime.fromtimestamp(start, UTC).strftime("%Y%m%d-%H%M%S")
    stem = "quartermaster_" + stem.removeprefix("quartermaster_")
    stem_time(stem)
    planes.sort(key=lambda p: p.icao)
    lines = [",".join(_HEADER), *map(_summary, planes)]
    snapshot = {"now": now, "messages": 0, "aircraft": [_snapshot(p, now) for p in planes]}
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return {
        stem + ".aircraft.csv": ("\n".join(lines) + "\n").encode(),
        stem + ".aircraft.json.gz": gzip.compress(raw.encode(), mtime=int(now)),
    }


def write_drive_files(aircraft, stem: str) -> dict[str, bytes]:
    planes = [p if isinstance(p, Aircraft) else Aircraft.from_json(p) for p in aircraft]
    return _encode(planes, stem, time.time())


def _point(values) -> dict | None:
    if values is None:
        return None
    distance, lat, lon, alt, speed, track, when = values
    return dict(distance_km=distance, lat=lat, lon=lon, alt_ft=None if alt == "ground" else alt,
                gs_kt=speed, track_deg=track, time_utc=when, gap_before=False)


def _plane(row) -> Aircraft:
    icao, flight, squawk, category, first, last, strong, weak, alt, near, far = row
    if codec.epoch(first) > codec.epoch(last):
        raise ValueError("aircraft seen before first contact")
    point = _point(near)
    data = dict(icao=codec.text(icao).upper(), callsign=flight, squawk=squawk, category=category,
                first_seen=first, last_seen=last, messages=0, rssi_strongest=strong,
                rssi_weakest=weak, alt_baro_ft=None if alt == "ground" else alt,
                position_valid=point is not None, source="import", closest=point, furthest=_point(far))
    if point:
        data.update(lat=point["lat"], lon=point["lon"], pos_time=point["time_utc"],
                    gs_kt=point["gs_kt"], track_deg=point["track_deg"])
    return Aircraft.from_json(data)


def _valid_rows(rows, parse) -> list[Aircraft]:
    planes = []
    for row in rows:
        try:
            planes.append(parse(row))
        except (ValueError, TypeError, OverflowError):
            continue
    return planes


def _timestamp(text: str) -> float:
    return datetime.strptime(text, _UTC).replace(tzinfo=UTC).timestamp()


def _numeric(text: str):
    return float(text) if text else None


def _csv_point(cells: list[str]):
    if not any(cells):
        return None
    if cells[3] == "ground":
        cells[3] = ""
    return [*map(_numeric, cells[:6]), _timestamp(cells[6])]


def _csv_record(cells: list[str]) -> Aircraft:
    if len(cells) != len(_HEADER):
        raise ValueError("wrong aircraft row width")
    near, far = _csv_point(cells[8:15]), _csv_point(cells[15:22])
    return _plane((*cells[:4], _timestamp(cells[4]), _timestamp(cells[5]),
                   _numeric(cells[6]), _numeric(cells[7]), near[3] if near else None, near, far))


def read_aircraft_csv(text: str) -> list[Aircraft]:
    rows = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""))
    if next(rows, None) != _HEADER:
        raise ValueError("invalid aircraft CSV header")
    return _valid_rows(rows, _csv_record)


def _document(raw: bytes) -> tuple[dict, float]:
    if len(raw) > _MAX_BYTES:
        raise ValueError("aircraft file too large")
    try:
        data = json.loads(raw)
    except RecursionError as exc:
        raise ValueError("aircraft file nested too deeply") from exc
    if not isinstance(data, dict) or not isinstance(data.get("aircraft"), list):
        raise ValueError("invalid aircraft file")
    now = codec.epoch(data.get("now"))
    if now >= 1 << 32:
        raise ValueError("time outside gzip timestamp range")
    return data, now


def read_aircraft_gz(data: bytes) -> list[Aircraft]:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as stream:
            doc, now = _document(stream.read(_MAX_BYTES + 1))
    except (OSError, EOFError, zlib.error) as exc:
        raise ValueError("invalid aircraft gzip") from exc

    def parse(item):
        if not isinstance(item, dict):
            raise ValueError("invalid aircraft entry")
        last = now - codec.nonnegative(item.get("seen"))
        alt = item.get("alt_baro")
        near = None
        if "lat" in item or "lon" in item:
            when = now - codec.nonnegative(item.get("seen_pos"))
            near = (None, item.get("lat"), item.get("lon"), alt, item.get("gs"), item.get("track"), when)
        return _plane((item.get("hex"), item.get("flight", ""), item.get("squawk"),
                       item.get("category", ""), last, last, item.get("rssi"), None, alt, near, None))

    return _valid_rows(doc["aircraft"], parse)


@dataclass(frozen=True)
class Companion:
    data: bytes
    rows: int
    journal_digest: str


@dataclass
class Recovery:
    inputs: list[tuple[str, str]]
    missing: dict[str, Companion] = field(default_factory=dict)
    present: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    planes: dict[str, Aircraft] = field(default_factory=dict)
    accepted: int = 0

    def preview(self) -> dict:
        review = dict(missing=list(self.missing), present=self.present, rejected=self.rejected,
                      conflicts=self.conflicts, accepted=self.accepted)
        outputs = {name: sha256(item.data).hexdigest() for name, item in self.missing.items()}
        revision = sha256(json.dumps([self.inputs, outputs, review]).encode()).hexdigest()
        return dict(review, revision=revision)

    def save(self, store):
        if self.conflicts or not self.missing:
            raise ValueError("no reviewed companions")
        session = store.create("import", "Recovered aircraft")
        originals = []
        sources = []
        for name, item in self.missing.items():
            saved = store.add_original(session.id, name, item.data)
            kind = FileKind.AIRCRAFT_CSV if name.endswith(".csv") else FileKind.AIRCRAFT_GZ
            note = f"Recovered from aircraft journal with SHA-256 {item.journal_digest}."
            originals.append(replace(saved, kind=kind, schema=kind.value, rows_ok=item.rows,
                                     notes=(note,)))
            sources.append(SourceRef("qm_file", saved.sha256[:16], "recovery", None, False))
        snapshot = [plane.to_json() for plane in self.planes.values()]
        store.write_snapshot(session.id, "aircraft", snapshot)
        saved = replace(session, files=tuple(originals), sources=tuple(sources), state="stopped",
                        stopped_at=time.time(), counts=dict(rows=0, aircraft=len(snapshot)),
                        row_policy="full")
        store.save(saved)
        return saved


def _journal_rows(rows: list, index: int, rejected: list[str]) -> list[Aircraft]:
    valid = []
    bad = 0
    sample = []
    for number, row in enumerate(rows, 1):
        try:
            if not isinstance(row, list):
                raise ValueError("expected aircraft row")
            plane = _plane(row)
            plane.callsign.encode()
            plane.category.encode()
            valid.append(plane)
        except (ValueError, TypeError, OverflowError):
            bad += 1
            if bad <= 10:
                sample.append(str(number))
    if bad:
        more = f" and {bad - 10} more" if bad > 10 else ""
        rejected.append(f"File {index} has invalid rows {', '.join(sample)}{more}.")
    return valid


def preview_recovery(staged: list[tuple[str, bytes]], sessions) -> Recovery:
    """Only the staged journal's own stem may supply companion names."""
    plan = Recovery([(name, sha256(data).hexdigest()) for name, data in staged])
    known = {}
    for session in sessions:
        for source in session.files:
            known.setdefault(source.name.casefold(), set()).add(source.sha256)
    selected = set()
    for index, (name, _) in enumerate(staged, 1):
        if name.casefold() in selected:
            plan.conflicts.append(f"File {index} has a duplicate name.")
        selected.add(name.casefold())

    for index, (name, raw) in enumerate(staged, 1):
        if re.fullmatch(STEM + r"\.aircraft\.(csv|json\.gz)", name, re.IGNORECASE):
            continue
        match = re.fullmatch(r"\.(" + STEM + r")\.aircraft\.json\.part", name)
        if not match:
            plan.rejected.append(f"File {index} is not an aircraft journal or companion.")
            continue
        stem = match[1]
        try:
            codec.filename(name)
            stem_time(stem)
            doc, now = _document(raw)
            expected = stem + ".aircraft.json.gz"
            if doc.get("name", expected) != expected:
                plan.rejected.append(f"File {index} names a different companion.")
                continue
            valid = _journal_rows(doc["aircraft"], index, plan.rejected)
            if not valid:
                plan.rejected.append(f"File {index} has no complete aircraft records.")
                continue
            outputs = _encode(valid, stem, now)
        except (ValueError, OSError, OverflowError):
            plan.rejected.append(f"File {index} has an invalid or incomplete journal.")
            continue
        plan.accepted += len(valid)
        for filename, content in outputs.items():
            existing = known.get(filename.casefold(), set())
            if filename.casefold() in selected or sha256(content).hexdigest() in existing:
                plan.present.append(filename)
            elif existing:
                plan.conflicts.append(filename)
            else:
                plan.missing[filename] = Companion(content, len(valid), plan.inputs[index - 1][1])
                plan.planes.update((plane.icao, plane) for plane in valid)
    return plan


def recover_drive_files(root: Path) -> list[str]:
    """Publish missing companions from interrupted drive journals. Leave failures for retry."""
    recovered = []
    for journal in Path(root).glob(".quartermaster_*.aircraft.json.part"):
        if journal.is_symlink() or not journal.is_file():
            continue
        try:
            with journal.open("rb") as stream:
                doc, now = _document(stream.read(_MAX_BYTES + 1))
            name = doc.get("name")
            if isinstance(name, str) and re.fullmatch(STEM + r"\.aircraft\.json\.gz", name):
                stem = name.removesuffix(".aircraft.json.gz")
            else:
                stem = journal.name[1:].removesuffix(".aircraft.json.part")
            outputs = _encode(_valid_rows(doc["aircraft"], _plane), stem, now)
        except (ValueError, OverflowError):
            continue
        for filename, content in outputs.items():
            target = journal.with_name(filename)
            if target.exists():
                continue
            part = journal.with_name(f".{uuid4().hex}.part")
            files.atomic_write(part, content)
            try:
                files.promote(part, target)
            except OSError:
                files.remove_file(part, reason="unpublished copy retained in drive journal")
                raise
            recovered.append(filename)
        if outputs:
            files.remove_file(journal, reason="drive companions recovered")
    return recovered
