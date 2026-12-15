"""Recognize completed handheld files and decode their survey records."""

import csv
import gzip
import io
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from itertools import batched

from src.core.aircraft import files as aircraft
from src.core.aircraft.captures import TRACK_HEADER
from src.core.alerts.evidence_log import read_jsonl
from src.core.drive import summary_csv
from src.core.field import codec
from src.core.field.alert import Alert
from src.core.field.observation import Observation
from src.core.field.radio_units import band_of
from src.core.field.source import FileKind, SourceFile, SourceRef
from src.core.lora import files as mesh
from src.core.wardrive_import import read_wigle_file


_SUFFIXES = {
    ".wigle.csv": FileKind.WIGLE,
    ".summary.csv": FileKind.SUMMARY,
    ".aircraft.csv": FileKind.AIRCRAFT_CSV,
    ".aircraft.json.gz": FileKind.AIRCRAFT_GZ,
    ".mesh.csv": FileKind.MESH_CSV,
    ".mesh.json.gz": FileKind.MESH_GZ,
    ".track.csv": FileKind.TRACK,
    ".frames.avr": FileKind.AVR,
}
_WAV = re.compile(r"_[0-9]{1,4}(?:\.[0-9]{1,5})?MHz_(?:AM|NFM|WFM)\.wav")
FORMATS = (*_SUFFIXES.values(), FileKind.RECON, FileKind.WAV)
ORIGINAL_ONLY = (FileKind.TRACK, FileKind.AVR, FileKind.WAV)


def filename_kind(name: str) -> FileKind:
    match = re.fullmatch(r"(quartermaster|recon)_([0-9]{8}-[0-9]{6})(.*)", name)
    if not match:
        return FileKind.UNKNOWN
    try:
        datetime.strptime(match[2], "%Y%m%d-%H%M%S")
    except ValueError:
        return FileKind.UNKNOWN
    if match[1] == "recon":
        return FileKind.RECON if match[3] == ".jsonl" else FileKind.UNKNOWN
    suffix = re.sub(r"^-[0-9]+", "", match[3])
    if _WAV.fullmatch(suffix):
        return FileKind.WAV
    return _SUFFIXES.get(suffix, FileKind.UNKNOWN)


def source_ref(file: SourceFile) -> SourceRef:
    return SourceRef("qm_file", file.sha256[:16], "", None, False)


def _observation(row, source):
    seen = datetime.strptime(row["FirstSeen"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
    frequency = int(row["Frequency"] or 0) or None
    return Observation.from_json(dict(
        kind=row["Type"].lower(), address=row["MAC"], address_type="", name=row["SSID"],
        auth=row["AuthMode"], channel=int(row["Channel"] or 0) or None,
        frequency_mhz=frequency, band=band_of(frequency), rssi=int(row["RSSI"]),
        rssi_estimated=False, rcois=row["RCOIs"],
        mfgr_id=int(row["MfgrId"]) if row["MfgrId"] else None,
        heard_at=seen, received_at=seen,
        lat=float(row["CurrentLatitude"]) if row["CurrentLatitude"] else None,
        lon=float(row["CurrentLongitude"]) if row["CurrentLongitude"] else None,
        alt_m=float(row["AltitudeMeters"]) if row["AltitudeMeters"] else None,
        accuracy_m=float(row["AccuracyMeters"]) if row["AccuracyMeters"] else None,
        source=source.to_json(),
    ))


def _wigle(file, text, emit):
    lines = io.StringIO(text, newline="")
    header = lines.readline() + lines.readline()
    preamble = read_wigle_file(header).preamble
    source = source_ref(file)
    good = bad = 0
    for batch in batched(lines, 1024):
        parsed = read_wigle_file(header + "".join(batch))
        bad += parsed.bad
        for row in parsed.rows:
            try:
                obs = _observation(row, source)
            except (ValueError, OverflowError, OSError):
                bad += 1
                continue
            good += 1
            if emit:
                emit(obs)
    return replace(file, schema="WigleWifi-1.6", preamble=preamble, rows_ok=good, rows_bad=bad)


def _evidence(line, source, index):
    row = json.loads(line)
    if not isinstance(row, dict):
        raise ValueError("invalid evidence")
    if "time_utc" in row:
        return replace(read_jsonl(line)[0], sources=(source,))
    receiver = row.get("receiver")
    if receiver is not None:
        receiver = dict(lat=receiver["latitude"], lon=receiver["longitude"])
    alert = Alert.from_json(dict(
        id=f"{source.id}-{index}", time_utc=row["time"], transport=row["transport"],
        key=row["address"], name=row.get("name", ""), category=row["category"],
        confidence=row["confidence"], label=row.get("label") or row["category"],
        evidence=[row["evidence"]] if row.get("evidence") else [], vendor=row.get("vendor", ""),
        rssi_peak=row.get("rssi_dbm"), count=1, first_seen=row["time"], last_seen=row["time"],
        sources=[source.to_json()], receiver=receiver, priority=0, state="shown", incident="",
    ))
    return alert if codec.boolean(row["alert"]) else None


def _recon(file, text, emit):
    good = bad = 0
    source = source_ref(file)
    for index, line in enumerate(io.StringIO(text), 1):
        if not line.strip():
            continue
        try:
            if len(line) > 65536:
                raise ValueError("oversized evidence line")
            alert = _evidence(line, source, index)
        except (KeyError, TypeError, ValueError, RecursionError):
            bad += 1
            continue
        good += 1
        if alert and emit:
            emit(alert)
    return replace(file, rows_ok=good, rows_bad=bad, schema="recon-jsonl",
                   notes=("Only alerts enter the session. All evidence stays in the original.",))


def _snapshot(file, data, emit):
    if file.kind in (FileKind.AIRCRAFT_GZ, FileKind.MESH_GZ):
        if file.kind == FileKind.AIRCRAFT_GZ:
            records = aircraft.read_aircraft_gz(data)
            key = "aircraft"
        else:
            records = mesh.read_mesh_gz(data)
            key = "nodes"
        # Both readers bound decompression and return only valid entries.
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as raw:
            total = len(json.load(raw)[key])
    else:
        text = data.decode("utf-8-sig")
        reader = aircraft.read_aircraft_csv if file.kind == FileKind.AIRCRAFT_CSV else mesh.read_mesh_csv
        records = reader(text)
        total = sum(1 for _ in csv.reader(io.StringIO(text, newline=""))) - 1
    if emit:
        for record in records:
            emit(record)
    return replace(file, rows_ok=len(records), rows_bad=total - len(records))


def _check_original(kind, data):
    if kind == FileKind.TRACK:
        return data[:256].partition(b"\n")[0].rstrip(b"\r") == TRACK_HEADER.strip().encode()
    if kind == FileKind.AVR:
        return re.fullmatch(rb"(?:@[0-9a-fA-F]{12}|\*)(?:[0-9a-fA-F]{14}){1,2};",
                            data[:64].partition(b"\n")[0].strip()) is not None
    return (len(data) >= 44 and data.startswith(b"RIFF") and data[8:16] == b"WAVEfmt "
            and data[36:40] == b"data" and int.from_bytes(data[4:8], "little") + 8 == len(data)
            and int.from_bytes(data[40:44], "little") + 44 == len(data))


def read(file: SourceFile, data: bytes, emit=None) -> SourceFile:
    kind = filename_kind(file.name)
    file = replace(file, kind=kind, schema=kind.value)
    if kind == FileKind.UNKNOWN:
        return replace(file, notes=("Expected a complete Quartermaster filename.",))
    if kind in ORIGINAL_ONLY:
        if not _check_original(kind, data):
            raise ValueError("invalid capture header")
        return replace(file, notes=("Original only. No stream is created.",))
    if kind == FileKind.WIGLE:
        return _wigle(file, data.decode("utf-8-sig"), emit)
    if kind == FileKind.SUMMARY:
        summary = summary_csv.read(data.decode("utf-8-sig"))
        return replace(file, rows_ok=len(summary.rows), rows_bad=summary.bad,
                       notes=("Summary only. No additional observations.",))
    if kind == FileKind.RECON:
        return _recon(file, data.decode("utf-8-sig"), emit)
    return _snapshot(file, data, emit)
