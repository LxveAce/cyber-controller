"""Read one saved UNO Q survey from UTF-8 CSV data."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone


_COLUMNS = (
    "time kind address name channel frequency signal rssi security lat lon "
    "action state interface bssid monitor_frequency received decoded frames "
    "beacons deauth_seen stations sent probe_responses capture_observed "
    "injection_observed note error"
).split()
_MAX_BYTES = 16 * 1024 * 1024
_MAX_ROWS = 100_000
_MAX_RECORD = 64 * 1024


@dataclass(frozen=True, slots=True)
class UnoObservation:
    recorded_at: datetime = field(repr=False)
    kind: str
    address: str = field(repr=False)
    name: str = field(repr=False)
    position: tuple[float, float] | None = field(repr=False)
    channel: int | None = None
    frequency_mhz: int | None = None
    signal_percent: int | None = None
    security: str | None = field(default=None, repr=False)
    rssi_dbm: int | None = None

    @property
    def gps_valid(self) -> bool:
        """Only coordinate validity can be checked after export."""
        return self.position is not None


@dataclass(frozen=True)
class UnoSurvey:
    session_id: str | None = field(repr=False)
    rows: tuple[UnoObservation, ...] = field(repr=False)
    rejected: int
    time_basis: str = field(default="UTC observation storage time", init=False)

    @property
    def session_source(self) -> str:
        return "unknown" if self.session_id is None else "caller"

    @property
    def accepted(self) -> int:
        return len(self.rows)

    @property
    def missing_fixes(self) -> int:
        return sum(not row.gps_valid for row in self.rows)


def _decode(data: str | bytes) -> str:
    if not isinstance(data, (str, bytes)):
        raise ValueError("Provide CSV text or UTF-8 bytes.")
    try:
        if len(data) > _MAX_BYTES or (isinstance(data, str) and len(data.encode()) > _MAX_BYTES):
            raise ValueError("Survey exceeds the byte limit.")
        text = data.decode() if isinstance(data, bytes) else data
    except UnicodeError:
        raise ValueError("Survey must be valid UTF-8.") from None
    if "\x00" in text:
        raise ValueError("Survey contains a null character.")
    return text.removeprefix("\ufeff")


def _position(lat: str, lon: str) -> tuple[float, float] | None:
    if lat == lon == "":
        return None
    for value in (lat, lon):
        if len(value) > 32 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?", value):
            raise ValueError("Incomplete or invalid GPS fix.")
    pair = float(lat), float(lon)
    if not (-90 <= pair[0] <= 90 and -180 <= pair[1] <= 180):
        raise ValueError("Coordinates outside GPS bounds.")
    return pair


def _integer(value: str) -> int:
    if not re.fullmatch(r"-?[0-9]{1,9}", value):
        raise ValueError("Expected an integer measurement.")
    return int(value)


def _observation(cells: list[str]) -> UnoObservation:
    row = dict(zip(_COLUMNS, cells, strict=True))
    recorded = datetime.fromisoformat(row["time"])
    if recorded.tzinfo != timezone.utc or recorded.isoformat() != row["time"]:
        raise ValueError("Expected a UTC observation time.")
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", row["address"]):
        raise ValueError("Invalid survey address.")
    position = _position(row["lat"], row["lon"])
    if row["kind"] == "ble":
        if any(row[key] for key in ("channel", "frequency", "signal", "security")):
            raise ValueError("Unexpected Wi-Fi fields in a BLE observation.")
        rssi = _integer(row["rssi"]) if row["rssi"] else None
        return UnoObservation(recorded, "ble", row["address"], row["name"], position, rssi_dbm=rssi)
    if row["kind"] != "wifi" or row["rssi"]:
        raise ValueError("Expected a Wi-Fi or BLE survey observation.")
    channel = _integer(row["channel"])
    frequency = _integer(row["frequency"])
    quality = _integer(row["signal"])
    if channel <= 0 or frequency <= 0 or not 0 <= quality <= 100:
        raise ValueError("Invalid Wi-Fi measurement.")
    return UnoObservation(
        recorded, "wifi", row["address"], row["name"], position,
        channel=channel, frequency_mhz=frequency, signal_percent=quality, security=row["security"] or None,
    )


def _records(text: str) -> Iterator[list[str]]:
    stream = io.StringIO(text, newline="")
    start = 0

    def lines() -> Iterator[str]:
        while line := stream.readline(_MAX_RECORD + 1):
            if stream.tell() - start > _MAX_RECORD:
                raise ValueError("Survey record exceeds the length limit.")
            yield line

    try:
        reader = csv.reader(lines(), strict=True)
        if next(reader, None) != _COLUMNS:
            raise ValueError("Expected the exact UNO Q survey CSV header.")
        start = stream.tell()
        header_tail = _COLUMNS[1:]
        for number, cells in enumerate(reader, 1):
            start = stream.tell()
            if number > _MAX_ROWS:
                raise ValueError("Survey exceeds the row limit.")
            # A cut-off last row can run straight into the next export's header.
            if cells[-len(header_tail):] == header_tail or (cells and cells[0] == "time"):
                raise ValueError("Repeated survey header. Read each session separately.")
            yield cells if text[start - 1] == "\n" else []
    except csv.Error:
        raise ValueError("Invalid or unfinished CSV quoting.") from None


def read_uno_survey_csv(data: str | bytes, *, session_id: str | None = None) -> UnoSurvey:
    """Read one Wi-Fi and BLE export. Only the caller can supply its session key.

    Keep text as exported, including protective apostrophes. A blank coordinate
    pair means no fix. Reject malformed observations and refuse ambiguous files.
    """
    if session_id is not None and (
        not isinstance(session_id, str) or not re.fullmatch(r"[0-9a-f]{32}", session_id)
    ):
        raise ValueError("Expected a 32-digit lowercase hexadecimal session ID.")
    rows = []
    rejected = 0
    for cells in _records(_decode(data)):
        try:
            rows.append(_observation(cells))
        except ValueError:
            rejected += 1
    return UnoSurvey(session_id, tuple(rows), rejected)
