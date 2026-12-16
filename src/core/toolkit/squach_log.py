"""Preview a supplied SD session without opening a path or reading a display."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from src.core import wardrive_import
from src.core.wardrive import WIGLE_HEADER, channel_to_frequency


_DUAL_BAND = {"marauder-v8", "ws-c5-35-gps"}
_SD_BUILDS = _DUAL_BAND | {
    "cyd-gps", "cyd-ili9341-gps", "cardputer-adv", "cardputer-adv-dev",
    "freenove-s3-gps", "freenove-s3-35-gps", "tdeck-plus",
}
_COORDINATE = re.compile(r"-?[0-9]{1,3}\.[0-9]{7}")
_EPOCH = datetime(1970, 1, 1)
_LAST_TIMESTAMP = _EPOCH + timedelta(seconds=2**32 - 1)


@dataclass(frozen=True)
class SquachLogPreview:
    file_board: str
    valid_rows: int
    rejected_rows: int
    schema: str = field(init=False, default="WigleWifi-1.6")
    storage_evidence: str = field(
        init=False,
        default="File matches the SD export layout. Card presence and internal history are unknown.",
    )


def _bounded_text(data: str | bytes | None) -> str:
    if data is None:
        raise ValueError("No SD file supplied. Card contents are unknown.")
    if not isinstance(data, (str, bytes)):
        raise ValueError("Provide the SD file as text or UTF-8 bytes.")
    limit = wardrive_import.TEXT_FILE_LIMIT
    try:
        if len(data) > limit or (isinstance(data, str) and len(data.encode()) > limit):
            raise ValueError("SD file exceeds the size limit.")
        text = data.decode() if isinstance(data, bytes) else data
    except UnicodeError:
        raise ValueError("SD file must be valid UTF-8.") from None
    if "\0" in text:
        raise ValueError("SD file contains a null character.")

    lines = io.StringIO(text, newline="")
    first = lines.readline(513)
    if not first.endswith("\n") or len(first.encode()) >= 512 or '"' in first:
        raise ValueError("Expected a complete SD preamble.")
    if lines.readline(513) not in (WIGLE_HEADER + "\n", WIGLE_HEADER + "\r\n"):
        raise ValueError("Expected a complete WiGLE 1.6 SD header.")
    for count, line in enumerate(lines, 1):
        if count > wardrive_import.ROW_LIMIT:
            raise ValueError("SD file exceeds the row limit.")
        if len(line) > 512 or len(line.encode()) > 512:
            raise ValueError("SD record exceeds the line limit.")
    return text


def _sd_build(metadata: dict[str, str]) -> str:
    board = metadata.get("board", "")
    if board not in _SD_BUILDS:
        raise ValueError("No supported SD writer identified. Internal history cannot be previewed.")
    release = metadata.get("release", "")
    expected = {
        "appRelease": release, "release": release, "board": board,
        "device": "SquachWatch", "display": "SquachWatch",
        "model": "ESP32-2432S028R", "brand": "Sunton",
        "star": "Sol", "body": "3", "subBody": "0",
    }
    if not release.isprintable() or not release.strip() or metadata != expected:
        raise ValueError("WiGLE metadata does not match the SD writer.")
    return board


def _integer(value: str, low: int, high: int) -> int:
    number = int(value)
    if str(number) != value or not low <= number <= high:
        raise ValueError("Invalid SD record number.")
    return number


def _valid_record(row: dict[str, str], board: str) -> bool:
    lat, lon = row["CurrentLatitude"], row["CurrentLongitude"]
    if not (_COORDINATE.fullmatch(lat) and _COORDINATE.fullmatch(lon)):
        return False
    if abs(float(lat)) > 90 or abs(float(lon)) > 180 or row["RCOIs"]:
        return False
    if len(row["SSID"].encode()) > 32 or re.search(r"[\x00-\x1f\x7f]", row["SSID"]):
        return False
    manufacturer = row["MfgrId"]
    try:
        channel = _integer(row["Channel"], 0, 255)
        _integer(row["AltitudeMeters"], -32768, 32767)
        _integer(row["AccuracyMeters"], 0, 255)
        if manufacturer:
            _integer(manufacturer, 0, 65535)
        stamp = datetime.fromisoformat(row["FirstSeen"])
    except ValueError:
        return False
    if stamp.tzinfo or stamp.isoformat(" ", timespec="seconds") != row["FirstSeen"]:
        return False
    if not _EPOCH < stamp <= _LAST_TIMESTAMP:
        return False
    if row["Type"] == "BLE":
        return channel == 0 and not row["Frequency"] and row["AuthMode"] == "Misc [LE]"
    if row["Type"] != "WIFI" or manufacturer:
        return False
    if not re.fullmatch(r"(?:\[[^\[\]\x00-\x1f]+\])*", row["AuthMode"]):
        return False
    known_band = 1 <= channel <= 14 or (board in _DUAL_BAND and 32 <= channel <= 177)
    return row["Frequency"] == (str(channel_to_frequency(channel)) if known_band else "")


def preview_squach_log(data: str | bytes | None, *, filename: str | None = None) -> SquachLogPreview:
    """Count complete SD records and damaged rows. An optional name is only a format check."""
    if filename is not None:
        if not isinstance(filename, str) or not re.fullmatch(r"/?wigle-[0-9]{8}-[0-9]{4}\.csv", filename):
            raise ValueError("Expected an SD session filename.")
        try:
            datetime.strptime(filename.lstrip("/"), "wigle-%Y%m%d-%H%M.csv")
        except ValueError:
            raise ValueError("Invalid date or time in SD session filename.") from None

    text = _bounded_text(data)
    try:
        survey = wardrive_import.read_wigle_file(text)
    except ValueError:
        raise ValueError("Expected a WiGLE 1.6 SD preamble and columns.") from None
    board = _sd_build(survey.preamble)
    if not survey.rows and not survey.bad:
        raise ValueError("SD file ends after the header. No records were supplied.")
    valid = sum(_valid_record(row, board) for row in survey.rows)
    return SquachLogPreview(board, valid, survey.bad + len(survey.rows) - valid)
