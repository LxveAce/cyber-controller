"""Offline survey file normalization with explicit schema and row provenance."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from src.core.field.observation import Observation
from src.core.field.source import SourceRef


WIGLE_14 = ("MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
            "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters", "Type")
WIGLE_16 = ("MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "Frequency", "RSSI",
            "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters",
            "RCOIs", "MfgrId", "Type")
RECORDER_CSV = ("kind", "address", "name", "auth", "channel", "frequency_mhz",
                "band", "rssi", "heard_at", "lat", "lon", "alt_m", "accuracy_m",
                "mfgr_id", "rcois", "label")
MAX_TEXT = 16 * 1024 * 1024
MAX_ROWS = 100_000


@dataclass(frozen=True, slots=True)
class SessionRow:
    observation: Observation
    row_number: int
    header_version: str
    source: str
    gps_status: str


@dataclass(frozen=True, slots=True)
class RejectedRow:
    row_number: int
    reason: str


@dataclass(frozen=True, slots=True)
class SurveyFile:
    format: str
    header_version: str
    source: str
    rows: tuple[SessionRow, ...]
    rejected: tuple[RejectedRow, ...]


def _bounded(text: str) -> str:
    if type(text) is not str or len(text.encode("utf-8")) > MAX_TEXT:
        raise ValueError("survey file exceeds text limit")
    return text.lstrip("\ufeff")


def _number(value: str, cast):
    return None if value == "" else cast(value)


def _time(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        try:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
            return instant.timestamp()
        except ValueError as exc:
            raise ValueError("invalid timestamp") from exc


def _gps(lat, lon) -> str:
    if (lat is None) != (lon is None):
        raise ValueError("incomplete position")
    if lat is None or (lat == 0 and lon == 0):
        return "no_fix"
    return "fix"


def _observation(values: dict, source: SourceRef) -> tuple[Observation, str]:
    lat = _number(str(values.get("lat", "")), float)
    lon = _number(str(values.get("lon", "")), float)
    gps = _gps(lat, lon)
    if gps == "no_fix":
        lat = lon = None
    alt = _number(str(values.get("alt_m", "")), float) if gps == "fix" else None
    accuracy = _number(str(values.get("accuracy_m", "")), float) if gps == "fix" else None
    heard = _time(str(values["heard_at"]))
    kind = str(values["kind"]).lower()
    channel = _number(str(values.get("channel", "")), int)
    frequency = _number(str(values.get("frequency_mhz", "")), int)
    band = str(values.get("band", ""))
    if not band and frequency is not None:
        band = "2.4" if frequency < 3000 else "5" if frequency < 5925 else "6"
    data = dict(kind=kind, address=values["address"], address_type="", name=values.get("name", ""),
                name_hex=None, auth=values.get("auth", ""), auth_raw=None, channel=channel,
                frequency_mhz=frequency, band=band, rssi=_number(str(values.get("rssi", "")), int),
                rssi_estimated=False, flags=None, mfgr_id=_number(str(values.get("mfgr_id", "")), int),
                rcois=values.get("rcois", ""), heard_at=heard, received_at=heard,
                lat=lat, lon=lon, alt_m=alt, accuracy_m=accuracy, source=source.to_json(),
                session_id=None, seq=None, advertisement_hex=None,
                label=values.get("label") or None)
    return Observation.from_json(data), gps


def _collect(format_name: str, version: str, source: str, records) -> SurveyFile:
    accepted = []
    rejected = []
    ref = SourceRef("import", source, "", None, False)
    for number, values in records:
        if len(accepted) + len(rejected) >= MAX_ROWS:
            raise ValueError("survey row limit exceeded")
        try:
            if type(values) is not dict:
                raise ValueError("invalid row")
            row_source = ref
            if format_name == "recorder_json":
                row_source = SourceRef.from_json(values["source"])
                obs = Observation.from_json(values)
                gps = _gps(obs.lat, obs.lon)
            else:
                obs, gps = _observation(values, row_source)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            reason = "missing_field" if isinstance(exc, KeyError) else "invalid_field"
            rejected.append(RejectedRow(number, reason))
            continue
        accepted.append(SessionRow(obs, number, version, row_source.id, gps))
    return SurveyFile(format_name, version, source, tuple(accepted), tuple(rejected))


def _csv_rows(text: str):
    try:
        return list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise ValueError("invalid CSV") from exc


def read_survey_csv(text: str) -> SurveyFile:
    lines = _csv_rows(_bounded(text))
    if not lines:
        raise ValueError("unsupported survey schema")
    first = lines[0]
    if first and first[0] in {"WigleWifi-1.4", "WigleWifi-1.6"}:
        version = first[0]
        expected = WIGLE_14 if version.endswith("1.4") else WIGLE_16
        if len(lines) < 2 or len(lines[1]) != len(expected) or set(lines[1]) != set(expected):
            raise ValueError("unsupported WiGLE columns")
        metadata = dict(cell.split("=", 1) for cell in first[1:] if cell.count("=") == 1)
        source = metadata.get("model") or "unknown"
        if not source or len(source) > 64 or any(ch in source for ch in "\r\n\0"):
            source = "unknown"
        header = lines[1]
        def records():
            for number, cells in enumerate(lines[2:], 3):
                if len(cells) != len(header):
                    yield number, {}
                    continue
                raw = dict(zip(header, cells))
                yield number, dict(kind=raw["Type"], address=raw["MAC"], name=raw["SSID"],
                                   auth=raw["AuthMode"], heard_at=raw["FirstSeen"],
                                   channel=raw["Channel"], frequency_mhz=raw.get("Frequency", ""),
                                   rssi=raw["RSSI"], lat=raw["CurrentLatitude"],
                                   lon=raw["CurrentLongitude"], alt_m=raw["AltitudeMeters"],
                                   accuracy_m=raw["AccuracyMeters"], rcois=raw.get("RCOIs", ""),
                                   mfgr_id=raw.get("MfgrId", ""))
        return _collect("wigle", version, source, records())
    if tuple(first) == RECORDER_CSV:
        def records():
            for number, cells in enumerate(lines[1:], 2):
                yield number, dict(zip(RECORDER_CSV, cells)) if len(cells) == len(RECORDER_CSV) else {}
        return _collect("recorder_csv", "recorder-csv-1", "unknown", records())
    raise ValueError("unsupported survey schema")


def read_survey_json(text: str) -> SurveyFile:
    try:
        data = json.loads(_bounded(text))
    except json.JSONDecodeError as exc:
        raise ValueError("invalid survey JSON") from exc
    if type(data) is not dict or type(data.get("observations")) is not list or type(data.get("session")) is not dict:
        raise ValueError("unsupported survey schema")
    version = data["session"].get("app_version")
    if type(version) is not str or not version:
        raise ValueError("unsupported recorder version")
    return _collect("recorder_json", version, "unknown", enumerate(data["observations"], 1))
