"""Read one saved UNO Q survey from UTF-8 JSON in memory."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar


MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 50_000
_COMMON = {"kind", "address", "name", "time", "lat", "lon", "oui_vendor"}
_WIFI = _COMMON | {"channel", "frequency", "signal", "security", "band"}
_BLE = _COMMON | {
    "rssi", "address_type", "tx_power", "appearance", "uuids", "manufacturer_data",
    "service_data", "signals", "fingerprint", "identity_verified", "oui_note", "metadata_source",
}


@dataclass(frozen=True, slots=True)
class _Observation:
    time: datetime
    position: tuple[float, float] | None = field(repr=False)
    address: str = field(repr=False)
    name: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WifiObservation(_Observation):
    kind: ClassVar[str] = "wifi"
    channel: int
    frequency: int
    signal: int
    security: str


@dataclass(frozen=True, slots=True)
class BleObservation(_Observation):
    kind: ClassVar[str] = "ble"
    rssi: int | None


@dataclass(frozen=True, slots=True)
class SurveyCoverage:
    saved_rows: int
    unknown_positions: int
    earliest: datetime
    latest: datetime

    @property
    def positioned_rows(self) -> int:
        return self.saved_rows - self.unknown_positions


@dataclass(frozen=True, slots=True)
class UnoSurvey:
    source_schema: ClassVar[str] = "UNO Q survey JSON (unversioned array)"
    time_basis: ClassVar[str] = "UTC at batch storage"
    session_key: str | None = field(repr=False)
    rows: tuple[WifiObservation | BleObservation, ...] = field(repr=False)
    coverage: SurveyCoverage


def _check_structure(text: str) -> None:
    # Bound allocations before decoding. BLE metadata can add one container inside a row.
    quoted = escaped = False
    depth = separators = row_items = 0
    for char in text:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif char in "[{":
            depth += 1
            if depth > 3:
                raise ValueError("Survey JSON is nested too deeply.")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Invalid survey JSON.")
        elif char == "," and depth == 1:
            separators += 1
            row_items = 0
            if separators >= MAX_ROWS:
                raise ValueError("Survey exceeds the row limit.")
        elif char == ",":
            row_items += 1
            if row_items >= 4096:
                raise ValueError("Survey observation contains too many fields.")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Survey contains a duplicate JSON key.")
    return obj


def _integer(token: str) -> int:
    if len(token) > 20:
        raise ValueError("Survey integer is too large.")
    return int(token)


def _finite(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Nonfinite JSON number.")
    return value


def _decode(data: str | bytes) -> list:
    if not isinstance(data, (bytes, str)):
        raise ValueError("Provide survey text or UTF-8 bytes.")
    try:
        if len(data) > MAX_BYTES or (isinstance(data, str) and len(data.encode()) > MAX_BYTES):
            raise ValueError("Survey exceeds the byte limit.")
        text = data.decode() if isinstance(data, bytes) else data
    except UnicodeError:
        raise ValueError("Survey must use UTF-8.") from None
    _check_structure(text)
    try:
        rows = json.loads(
            text, object_pairs_hook=_unique_object, parse_int=_integer,
            parse_float=_finite, parse_constant=_finite,
        )
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("Invalid survey JSON.") from None
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty, unversioned array of survey observations.")
    return rows


def _position(lat: object, lon: object) -> tuple[float, float] | None:
    if lat is None and lon is None:
        return None
    if (type(lat) in (int, float) and type(lon) in (int, float)
            and -90 <= lat <= 90 and -180 <= lon <= 180):
        return float(lat), float(lon)
    raise ValueError("Expected two coordinates in range or two nulls.")


def _timestamp(stamp: object) -> datetime:
    if isinstance(stamp, str) and stamp.endswith("+00:00"):
        try:
            time = datetime.fromisoformat(stamp)
        except ValueError:
            pass
        else:
            if time.isoformat() == stamp:
                return time
    raise ValueError("Expected a UTC survey timestamp.")


def _valid_text(value: object) -> bool:
    return isinstance(value, str) and not re.search(r"[\ud800-\udfff]", value)


def _observation(row: object) -> WifiObservation | BleObservation:
    if not isinstance(row, dict) or row.get("kind") not in ("wifi", "ble"):
        raise ValueError("Expected a Wi-Fi or BLE survey observation.")
    wifi = row["kind"] == "wifi"
    if row.keys() - (_WIFI if wifi else _BLE):
        raise ValueError("Unsupported survey schema or version.")
    if not {"lat", "lon"} <= row.keys():
        raise ValueError("Missing survey position fields.")
    position = _position(row["lat"], row["lon"])
    time = _timestamp(row.get("time"))
    name, address = row.get("name"), row.get("address")
    if not isinstance(address, str) or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address):
        raise ValueError("Invalid survey address.")
    if not _valid_text(name):
        raise ValueError("Invalid survey name.")
    if wifi:
        if not all(type(row.get(key)) is int for key in ("channel", "frequency", "signal")):
            raise ValueError("Expected Wi-Fi channel, frequency and signal as integers.")
        if not 0 <= row["signal"] <= 100 or not _valid_text(row.get("security")):
            raise ValueError("Invalid Wi-Fi signal percentage or security field.")
        return WifiObservation(
            time, position, address, name, row["channel"], row["frequency"], row["signal"], row["security"]
        )
    if "rssi" not in row or (row["rssi"] is not None and type(row["rssi"]) is not int):
        raise ValueError("Expected a BLE signal level or null.")
    return BleObservation(time, position, address, name, row["rssi"])


def read_uno_survey_json(data: str | bytes, *, session_key: str | None = None) -> UnoSurvey:
    """Return the fields shared with CSV, in saved order, for one export.

    Supply a session key only from separate provenance. Coverage describes
    saved observations only. Rows in one batch share a clock reading and fix.
    """
    if session_key is not None and (
        not isinstance(session_key, str) or not re.fullmatch("[0-9a-f]{32}", session_key)
    ):
        raise ValueError("Invalid survey session key.")
    rows = tuple(_observation(row) for row in _decode(data))
    if any(row.kind != rows[0].kind for row in rows):
        raise ValueError("Expected one survey type per session.")
    coverage = SurveyCoverage(
        saved_rows=len(rows),
        unknown_positions=sum(row.position is None for row in rows),
        earliest=min(row.time for row in rows),
        latest=max(row.time for row in rows),
    )
    return UnoSurvey(session_key, rows, coverage)
