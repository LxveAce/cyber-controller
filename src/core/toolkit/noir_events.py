"""Read experimental XIAO ESP32-S3 Sense observations from a saved event CSV."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

MAX_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 100_000
_MAX_RECORD_CHARS = 4096
_MAX_MS = 2**32 - 1
_COLUMNS = (
    "iso_utc uptime_ms source lat lon alt_m sats hdop freq_hz duty confidence "
    "blob_x blob_y blob_frac level_pp evidence logged_uptime_ms detection_method "
    "category assessment mac rssi radio_method radio_tier ir_timing_match camera_pattern "
    "ir_pulse_ms ir_sample_hz camera_sample_hz camera_timing scan_mode"
).split()
_EVIDENCE = {
    "camera": {"camera_pattern", "ir_timing_match", "optical_radio_nearby"},
    "ir": {"ir_timing_match", "optical_radio_nearby"},
    "wifi": {"radio_candidate", "optical_radio_nearby"},
    "ble": {"radio_candidate", "optical_radio_nearby"},
}


@dataclass(frozen=True)
class NoirObservation:
    """Both millisecond counters wrap at 32 bits. GPS time is sampled during logging."""

    record_number: int
    source: str
    evidence: str
    uptime_ms: int
    logged_uptime_ms: int
    gps_utc: str | None
    nofix_seconds: int | None


@dataclass(frozen=True)
class ParseLoss:
    record_number: int
    reason: str


@dataclass(frozen=True)
class NoirEvents:
    """Only event records. Survey counts and hardware health require separate sources."""

    optical: tuple[NoirObservation, ...]
    radio: tuple[NoirObservation, ...]
    losses: tuple[ParseLoss, ...]


def _decode(data: str | bytes) -> str:
    if not isinstance(data, (str, bytes)):
        raise ValueError("Provide the event CSV as text or UTF-8 bytes.")
    try:
        if len(data) > MAX_BYTES or (isinstance(data, str) and len(data.encode()) > MAX_BYTES):
            raise ValueError("Event CSV exceeds the file size limit.")
        text = data.decode() if isinstance(data, bytes) else data
    except UnicodeError:
        raise ValueError("Event CSV must be valid UTF-8.") from None
    if "\x00" in text:
        raise ValueError("Event CSV contains a null character.")
    return text.removeprefix("\ufeff")


def _record_lines(stream: io.StringIO) -> Iterator[str]:
    start = stream.tell()
    while line := stream.readline(_MAX_RECORD_CHARS + 1):
        if stream.tell() - start > _MAX_RECORD_CHARS:
            raise ValueError("Event CSV record is too long.")
        yield line


def _records(text: str) -> Iterator[list[str]]:
    stream = io.StringIO(text, newline="")
    while stream.tell() < len(text):
        try:
            yield next(csv.reader(_record_lines(stream), strict=True))
        except csv.Error:
            yield []


def _milliseconds(value: str) -> int:
    if re.fullmatch(r"[0-9]{1,10}", value):
        ms = int(value)
        if ms <= _MAX_MS:
            return ms
    raise ValueError("Invalid uptime.")


def _log_clock(value: str) -> tuple[str | None, int | None]:
    fallback = re.fullmatch(r"nofix\+([0-9]{1,7})s", value)
    if fallback:
        seconds = int(fallback[1])
        if seconds <= _MAX_MS // 1000:
            return None, seconds
    if re.fullmatch(r"20[2-9]\d-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value, re.ASCII):
        datetime.fromisoformat(value)
        return value, None
    raise ValueError("Invalid log time.")


def read_noir_events(data: str | bytes) -> NoirEvents:
    """Number data records from one, including losses. Preserve repeated observations.

    Refuse unknown headers and over-limit files. Report malformed records without
    retaining the original text, identifiers, coordinates or free-form descriptions.
    """
    records = _records(_decode(data))
    if next(records, None) != _COLUMNS:
        raise ValueError("Expected the XIAO optical event CSV header.")

    optical = []
    radio = []
    losses = []
    for number, cells in enumerate(records, 1):
        if number > MAX_RECORDS:
            raise ValueError("Event CSV exceeds the record limit.")
        if len(cells) != len(_COLUMNS):
            losses.append(ParseLoss(number, "Malformed CSV or wrong column count."))
            continue
        row = dict(zip(_COLUMNS, cells))
        source, evidence = row["source"], row["evidence"]
        if source not in _EVIDENCE or evidence not in _EVIDENCE[source]:
            losses.append(ParseLoss(number, "Unknown source or incompatible evidence."))
            continue
        try:
            observed = _milliseconds(row["uptime_ms"])
            logged = _milliseconds(row["logged_uptime_ms"])
            utc, seconds = _log_clock(row["iso_utc"])
        except ValueError:
            losses.append(ParseLoss(number, "Invalid observation or log time."))
            continue
        group = optical if source in ("ir", "camera") else radio
        group.append(NoirObservation(number, source, evidence, observed, logged, utc, seconds))
    return NoirEvents(tuple(optical), tuple(radio), tuple(losses))
