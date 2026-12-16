"""Preview saved StackChan surveys without retaining individual observations."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass

from src.core import wardrive_import
from src.core.wardrive import WIGLE_HEADER


_COLUMNS_16 = WIGLE_HEADER.split(",")
_LAYOUTS = {
    "WigleWifi-1.4": [name for name in _COLUMNS_16 if name not in {"Frequency", "RCOIs", "MfgrId"}],
    "WigleWifi-1.6": _COLUMNS_16,
}
_LINE_LIMIT = 8192


@dataclass(frozen=True)
class StackChanLogPreview:
    """Header fields are claims in the file. The caller supplies the source label."""

    source_label: str
    version: str
    file_model: str | None
    file_board: str | None
    file_release: str | None
    wifi_rows: int
    ble_rows: int
    missing_fixes: int

    @property
    def rows(self) -> int:
        return self.wifi_rows + self.ble_rows

    @property
    def fix_note(self) -> str:
        return (
            "Missing fixes count saved rows with blank or invalid coordinates or a zero pair. "
            "The log cannot show how many observations the recorder skipped before writing."
        )


def _decode(data: str | bytes) -> str:
    limit = wardrive_import.TEXT_FILE_LIMIT
    if not isinstance(data, (str, bytes)):
        raise ValueError("Provide the survey as text or UTF-8 bytes.")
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
    for number, line in enumerate(io.StringIO(text, newline=""), 1):
        if number > wardrive_import.ROW_LIMIT + 2:
            raise ValueError("Survey exceeds the observation limit.")
        if len(line) > _LINE_LIMIT:
            raise ValueError(f"Survey line {number} is too long.")
        if not line.endswith("\n"):
            raise ValueError(f"Unfinished record on line {number}.")
        try:
            yield next(csv.reader([line], strict=True))
        except csv.Error:
            raise ValueError(f"Invalid CSV on line {number}.") from None


def _check_layout(text: str) -> tuple[str, dict[str, str], int]:
    records = _records(text)
    first = next(records, [])
    if not first or first[0] not in _LAYOUTS:
        raise ValueError("Expected a WiGLE 1.4 or 1.6 preamble.")
    metadata = {}
    for item in first[1:]:
        key, separator, value = item.partition("=")
        if not key or not separator or key in metadata:
            raise ValueError("Invalid or repeated WiGLE metadata field.")
        metadata[key] = value

    columns = _LAYOUTS[first[0]]
    if next(records, []) != columns:
        raise ValueError("Survey columns do not match the declared WiGLE version.")
    count = 0
    for count, cells in enumerate(records, 1):
        if cells and (cells[0] == "MAC" or cells[0].startswith("WigleWifi-")):
            raise ValueError(f"Unexpected second header on line {count + 2}.")
        if len(cells) != len(columns):
            raise ValueError(f"Wrong number of columns on line {count + 2}.")
    if not count:
        raise ValueError("Survey contains no observations.")
    return first[0].removeprefix("WigleWifi-"), metadata, count


def _has_fix(row: dict[str, str]) -> bool:
    try:
        lat, lon = float(row["lat"]), float(row["lon"])
    except ValueError:
        return False
    return -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)


def preview_stackchan_log(data: str | bytes, *, source_label: str = "") -> StackChanLogPreview:
    """Count saved observations, including repeats and rows without a usable position."""
    if not isinstance(source_label, str) or len(source_label) > 256 or not source_label.isprintable():
        raise ValueError("Use a printable source label of at most 256 characters.")
    text = _decode(data)
    version, metadata, expected = _check_layout(text)
    counts = {"WIFI": 0, "BLE": 0}
    missing = 0
    for number, row in enumerate(wardrive_import.iter_wigle_rows(text, include_invalid=True), 3):
        if not row or row["type"] not in counts:
            raise ValueError(f"Invalid address or radio type on line {number}.")
        if not re.fullmatch(r"[0-9]+", row["channel"]) or not re.fullmatch(r"-?[0-9]+", row["rssi"]):
            raise ValueError(f"Invalid channel or signal level on line {number}.")
        counts[row["type"]] += 1
        if not _has_fix(row):
            missing += 1
    if sum(counts.values()) != expected:
        raise ValueError("Survey contains an unrecognized record or extra header.")
    return StackChanLogPreview(
        source_label=source_label,
        version=version,
        file_model=metadata.get("model"),
        file_board=metadata.get("board"),
        file_release=metadata.get("release"),
        wifi_rows=counts["WIFI"],
        ble_rows=counts["BLE"],
        missing_fixes=missing,
    )
