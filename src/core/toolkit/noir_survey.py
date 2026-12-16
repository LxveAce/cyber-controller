"""Preview saved Flock Noir surveys (recorder licensed under MIT with an experimental notice).

The file header describes the format. It cannot verify hardware identity or health.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass

from src.core import wardrive_import
from src.core.wardrive import WIGLE_HEADER


_COLUMNS = [key for key in WIGLE_HEADER.split(",") if key not in {"Frequency", "RCOIs", "MfgrId"}]
_METADATA = {
    "device": "FlockNoir",
    "model": "XIAO ESP32S3 Sense",
    "board": "ESP32S3",
    "brand": "Seeed",
    "accuracy": "HDOPx5mEstimate",
    "display": "",
}


@dataclass(frozen=True)
class NoirSurveyPreview:
    """Missing fixes count saved rows only. The recorder skips observations without a fix."""

    version: str
    wifi_rows: int
    ble_rows: int
    missing_fixes: int

    @property
    def rows(self) -> int:
        return self.wifi_rows + self.ble_rows


def _decode(data: str | bytes) -> str:
    if not isinstance(data, (str, bytes)):
        raise ValueError("Provide survey text or UTF-8 bytes.")
    limit = wardrive_import.TEXT_FILE_LIMIT
    try:
        if len(data) > limit or (isinstance(data, str) and len(data.encode()) > limit):
            raise ValueError("Survey exceeds the file size limit.")
        text = data.decode() if isinstance(data, bytes) else data
    except UnicodeError:
        raise ValueError("Survey must be valid UTF-8.") from None
    if "\x00" in text:
        raise ValueError("Survey contains a null character.")
    return text.removeprefix("\ufeff")


def _records(text: str) -> Iterator[list[str]]:
    # The recorder removes embedded newlines and writes each row from a 512-byte buffer.
    for number, line in enumerate(io.StringIO(text, newline=""), 1):
        if number > wardrive_import.ROW_LIMIT + 2:
            raise ValueError("Survey exceeds the observation limit.")
        if not line.endswith("\n"):
            raise ValueError(f"Unfinished survey record on line {number}.")
        if len(line) > 512 or len(line.rstrip("\r\n").encode()) > 510:
            raise ValueError(f"Survey line {number} is too long.")
        try:
            yield next(csv.reader([line], strict=True))
        except csv.Error:
            raise ValueError(f"Invalid CSV on line {number}.") from None


def _read_header(records: Iterator[list[str]]) -> str:
    first = next(records, [])
    if not first or first[0] != "WigleWifi-1.4":
        raise ValueError("Expected the WiGLE 1.4 survey preamble.")
    metadata = {}
    for item in first[1:]:
        key, sep, value = item.partition("=")
        if not sep or key in metadata:
            raise ValueError("Malformed or repeated survey metadata.")
        metadata[key] = value
    release = metadata.pop("release", "")
    if not release or metadata.pop("appRelease", "") != release or metadata != _METADATA:
        raise ValueError("Expected Flock Noir XIAO survey metadata.")
    if next(records, []) != _COLUMNS:
        raise ValueError("Expected the WiGLE 1.4 survey columns.")
    return first[0].removeprefix("WigleWifi-")


def _has_fix(fields: list[str]) -> bool:
    if not all(re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value) for value in fields):
        return False
    lat, lon, altitude, accuracy = map(float, fields)
    return (
        -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)
        and math.isfinite(altitude) and 0 < accuracy < math.inf
    )


def preview_noir_survey(data: str | bytes) -> NoirSurveyPreview:
    """Count Wi-Fi and BLE observations in one complete survey, including repeats."""
    text = _decode(data)
    records = _records(text)
    version = _read_header(records)
    expected = missing = 0
    # The shared iterator tolerates short rows and omits altitude and accuracy.
    for expected, cells in enumerate(records, 1):
        if len(cells) != len(_COLUMNS):
            raise ValueError(f"Wrong number of survey columns on line {expected + 2}.")
        if not _has_fix(cells[6:10]):
            missing += 1

    counts = {"WIFI": 0, "BLE": 0}
    for number, row in enumerate(wardrive_import.iter_wigle_rows(text, include_invalid=True), 3):
        if not row or row["type"] not in counts:
            raise ValueError(f"Invalid address or radio type on line {number}.")
        if not re.fullmatch(r"[0-9]+", row["channel"]) or not re.fullmatch(r"-?[0-9]+", row["rssi"]):
            raise ValueError(f"Invalid channel or signal level on line {number}.")
        if row["type"] == "BLE" and row["channel"] != "0":
            raise ValueError(f"Invalid BLE channel on line {number}.")
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", row["first_seen"]):
            raise ValueError(f"Invalid observation time on line {number}.")
        counts[row["type"]] += 1
    if sum(counts.values()) != expected:
        raise ValueError("Survey contains an extra header or an unrecognized record.")
    return NoirSurveyPreview(version, counts["WIFI"], counts["BLE"], missing)
