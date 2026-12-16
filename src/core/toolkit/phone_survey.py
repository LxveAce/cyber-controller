"""Summarize one saved MakerPhone 2 survey without retaining target details."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field


_HEADER = b"uptime_ms,radio,address,address_type,channel,rssi_dbm,family,confidence,name,evidence"
_BYTE_LIMIT = 16 * 1024 * 1024
_ROW_LIMIT = 100_000
_LINE_LIMIT = 640


@dataclass(frozen=True)
class PhoneSurvey:
    """Each row describes a saved snapshot. The same target can appear repeatedly."""

    recording_ref: str = field(repr=False)
    wifi_rows: int
    ble_rows: int
    missing_uptime_rows: int
    uptime_decreases: int

    @property
    def rows(self) -> int:
        return self.wifi_rows + self.ble_rows

    @property
    def clock_basis(self) -> str:
        return "Device uptime at save" if self.precision_ms is not None else "Unknown"

    @property
    def precision_ms(self) -> int | None:
        return 1 if self.rows > self.missing_uptime_rows else None

    @property
    def time_uncertainty(self) -> tuple[str, ...]:
        notes = ["No UTC time or shared clock with another recording is established."]
        if self.precision_ms is not None:
            notes.append("The last observation may precede the save by up to 15 seconds.")
        if self.missing_uptime_rows:
            notes.append("Some rows lack a save time.")
        if self.uptime_decreases:
            notes.append("A decrease can indicate a reset, counter wrap or out-of-order rows.")
        return tuple(notes)


def _snapshot(line: bytes, number: int) -> tuple[str, int | None]:
    if len(line) > _LINE_LIMIT or not line.endswith(b"\n"):
        raise ValueError(f"Survey line {number} is too long or unfinished.")
    try:
        row = next(csv.reader([line.decode("utf-8")], strict=True))
    except (UnicodeError, csv.Error):
        raise ValueError(f"Expected UTF-8 CSV on line {number}.") from None
    if len(row) != 10 or re.search(rb"[\x00-\x1f]", line.removesuffix(b"\n").removesuffix(b"\r")):
        raise ValueError(f"Invalid survey row on line {number}.")
    clock, radio, address, kind, channel, signal, family, confidence, _, _ = row
    if (
        radio not in ("WiFi", "BLE")
        or not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address)
        or not all(re.fullmatch(r"[0-9]{1,3}", s) and int(s) <= 255 for s in (kind, channel))
        or not re.fullmatch(r"-[0-9]{1,3}", signal)
        or not -127 <= int(signal) < 0
        or not family
        or confidence not in ("0", "1", "2", "3")
    ):
        raise ValueError(f"Invalid survey fields on line {number}.")
    if not clock:
        return radio, None
    if not re.fullmatch(r"[0-9]{1,10}", clock) or int(clock) > 0xFFFFFFFF:
        raise ValueError(f"Invalid device uptime on line {number}.")
    return radio, int(clock)


def read_phone_survey(data: str | bytes, *, recording_ref: str) -> PhoneSurvey:
    """Supply a session-specific reference. It is opaque and never used as a path."""
    if (
        not isinstance(recording_ref, str)
        or len(recording_ref) > 256
        or not recording_ref.strip()
        or not recording_ref.isprintable()
    ):
        raise ValueError("Provide a printable recording reference of 1 to 256 characters.")
    if not isinstance(data, (str, bytes)):
        raise ValueError("Provide the survey as text or UTF-8 bytes.")
    if len(data) > _BYTE_LIMIT:
        raise ValueError("Survey exceeds the file size limit.")
    if isinstance(data, str):
        try:
            data = data.encode("utf-8")
        except UnicodeError:
            raise ValueError("Expected UTF-8 survey text.") from None
        if len(data) > _BYTE_LIMIT:
            raise ValueError("Survey exceeds the file size limit.")
    stream = io.BytesIO(data)
    if stream.readline(_LINE_LIMIT) not in (_HEADER + b"\r\n", _HEADER + b"\n"):
        raise ValueError("Expected the MakerPhone 2 survey CSV header with uptime_ms.")

    counts = {"WiFi": 0, "BLE": 0}
    missing = decreases = 0
    previous = None
    lines = iter(lambda: stream.readline(_LINE_LIMIT + 1), b"")
    for number, line in enumerate(lines, 2):
        if number > _ROW_LIMIT + 1:
            raise ValueError("Survey exceeds the row limit.")
        radio, uptime = _snapshot(line, number)
        counts[radio] += 1
        if uptime is None:
            missing += 1
            continue
        if previous is not None and uptime < previous:
            decreases += 1
        previous = uptime
    return PhoneSurvey(recording_ref, counts["WiFi"], counts["BLE"], missing, decreases)
