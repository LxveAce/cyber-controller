"""Read WiGLE fields by header name for summaries, maps and planning. Session imports use
read_wigle_file to preserve producer metadata and complete 1.6 rows.

WigleWifi-1.4 has 11 columns. Version 1.6 adds Frequency at index 5, shifting RSSI and
coordinates, and adds RCOIs and MfgrId. Header lookup handles both Kismet layouts and
reordered or extra columns. Without a usable header follow the declared version. Omit
ambiguous bare rows to avoid guessing locations.

Awareness-only: this reads already-captured broadcast metadata and transmits nothing.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from src.core import local_paths
from src.core.drive.summary_csv import HEADER as SUMMARY_HEADER
from src.core.field import codec
from src.core.field.source import FileKind
from src.core.wardrive import (
    _MAC_RE,
    WIGLE_HEADER,
    WIGLE_NUMERIC,
    csv_line,
)

TEXT_FILE_LIMIT = 16 * 1024 * 1024
DATABASE_FILE_LIMIT = 256 * 1024 * 1024
POINT_LIMIT = 5000
SQL_STEP_LIMIT = 20_000_000
ROW_LIMIT = 100_000
DEVICE_VALUE_LIMIT = 64 * 1024
_SQL_PROGRESS_INTERVAL = 1000

_WIGLE_COLUMNS = tuple(WIGLE_HEADER.split(","))


class PointLimitExceeded(Exception):
    pass


class ImportFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class WigleFile:
    preamble: dict[str, str]
    header: tuple[str, ...]
    rows: tuple[dict[str, str], ...]
    bad: int

    def to_csv(self) -> str:
        metadata = [f"{k}={v}" for k, v in self.preamble.items()]
        lines = [csv_line(["WigleWifi-1.6", *metadata]), csv_line(self.header)]
        lines.extend(csv_line((row[key] for key in self.header), WIGLE_NUMERIC) for row in self.rows)
        return "\n".join(lines) + "\n"


def _wigle_header(first: list[str], second: list[str]) -> dict[str, str]:
    if not first or first[0] != "WigleWifi-1.6" or tuple(second) != _WIGLE_COLUMNS:
        raise ValueError("expected WiGLE 1.6 preamble and header")
    metadata = {}
    for field in first[1:]:
        key, separator, value = field.partition("=")
        if not key or not separator or key in metadata:
            raise ValueError("invalid WiGLE preamble field")
        metadata[key] = value
    return metadata


def sniff_kind(name: str, head: str | bytes) -> FileKind:
    """A filename or MAC prefix alone cannot distinguish a summary from WiGLE."""
    if isinstance(head, bytes):
        head = head.decode("utf-8", errors="replace")
    lines = csv.reader(io.StringIO(head.lstrip("\ufeff"), newline=""), strict=True)
    try:
        first = next(lines, [])
        if tuple(first) == SUMMARY_HEADER:
            return FileKind.SUMMARY
        _wigle_header(first, next(lines, []))
    except (ValueError, csv.Error):
        return FileKind.UNKNOWN
    return FileKind.WIGLE


def read_wigle_file(text: str) -> WigleFile:
    """Preserve raw cells, counting damaged or unfinished physical rows separately."""
    lines = io.StringIO(text.lstrip("\ufeff"), newline="")
    header = csv.reader(lines, strict=True)
    try:
        preamble = _wigle_header(next(header, []), next(header, []))
    except csv.Error as exc:
        raise ValueError("invalid WiGLE header") from exc

    rows = []
    bad = 0
    for line in lines:
        try:
            if not line.endswith("\n"):
                raise ValueError("unfinished WiGLE row")
            cells = next(csv.reader([line], strict=True))
            row = dict(zip(_WIGLE_COLUMNS, cells, strict=True))
            codec.mac(row["MAC"])
            if row["Type"] not in ("WIFI", "BLE", "BT") or not re.fullmatch(r"-?[0-9]+", row["RSSI"]):
                raise ValueError("invalid WiGLE type or RSSI")
            codec.rssi(int(row["RSSI"]))
            if row["AccuracyMeters"]:
                codec.nonnegative(float(row["AccuracyMeters"]))
        except (ValueError, csv.Error):
            bad += 1
            continue
        rows.append(row)
    return WigleFile(preamble, _WIGLE_COLUMNS, tuple(rows), bad)


# Canonical field -> its index in the WigleWifi-1.6 / 14-col layout.
_DEFAULT_INDEX: Dict[str, int] = {
    "mac": 0, "ssid": 1, "auth": 2, "first_seen": 3, "channel": 4, "frequency": 5,
    "rssi": 6, "lat": 7, "lon": 8, "alt": 9, "accuracy": 10, "rcois": 11, "mfgrid": 12, "type": 13,
}
_INDEX_14 = {**_DEFAULT_INDEX, "rssi": 5, "lat": 6, "lon": 7, "alt": 8,
             "accuracy": 9, "type": 10}
_VERSION_INDEX = {"WigleWifi-1.4": (_INDEX_14, 11),
                  "WigleWifi-1.6": (_DEFAULT_INDEX, 14)}

# WiGLE column-header name (upper, stripped, BOM-stripped) -> canonical field.
_HEADER_NAME: Dict[str, str] = {
    "MAC": "mac", "SSID": "ssid", "AUTHMODE": "auth", "FIRSTSEEN": "first_seen",
    "CHANNEL": "channel", "FREQUENCY": "frequency", "RSSI": "rssi",
    "CURRENTLATITUDE": "lat", "CURRENTLONGITUDE": "lon", "ALTITUDEMETERS": "alt",
    "ACCURACYMETERS": "accuracy", "RCOIS": "rcois", "MFGRID": "mfgrid", "TYPE": "type",
}

# A header row is trusted when it resolves the fields needed to place a point.
_REQUIRED = ("mac", "channel", "rssi", "lat", "lon")

# Missing fields, such as Frequency in WiGLE 1.4, default to empty strings. Keep type so Wi-Fi
# views can exclude other radios.
_YIELD = ("mac", "ssid", "auth", "first_seen", "channel", "rssi", "lat", "lon", "type")


def _map_from_header(fields: List[str]) -> Optional[Dict[str, int]]:
    """Build a canonical-field -> column-index map from a WiGLE column-header row, or None if the row
    isn't a usable header (doesn't resolve all of ``_REQUIRED``). First occurrence wins on a duplicate."""
    idx: Dict[str, int] = {}
    for i, raw in enumerate(fields):
        canon = _HEADER_NAME.get(raw.strip().lstrip("﻿").upper())
        if canon is not None and canon not in idx:
            idx[canon] = i
    return idx if all(k in idx for k in _REQUIRED) else None


def _div_map_from_header(fields: List[str]) -> Optional[Dict[str, int]]:
    cols = {name.strip().lstrip("﻿").strip().lower(): i
            for i, name in enumerate(fields)}
    return cols if {"epoch_ms", "lat", "lon", "ssid", "bssid"} <= cols.keys() else None


def _csv_rows(text: str) -> Iterator[List[str]]:
    return csv.reader(io.StringIO(text, newline=""))


def _fits_layout(row: List[str], idx: Dict[str, int], size: int) -> bool:
    if len(row) < size:
        return False
    try:
        rssi = float(row[idx["rssi"]])
        lat, lon = float(row[idx["lat"]]), float(row[idx["lon"]])
    except (IndexError, ValueError):
        return False
    return (math.isfinite(rssi) and -200 <= rssi <= 0 and
            math.isfinite(lat) and math.isfinite(lon) and
            -90 <= lat <= 90 and -180 <= lon <= 180)


def _first_text_row(text: str) -> Optional[List[str]]:
    at = 0
    while at < len(text) and (text[at].isspace() or text[at] == "﻿"):
        at += 1
    fields = next(_csv_rows(text[at:]), None)
    if not fields:
        return None
    fields[0] = fields[0].strip().lstrip("﻿").strip()
    return fields


def _without_leading_marks_and_blanks(body: bytes) -> bytes:
    at = 0
    while at < len(body):
        if body.startswith(b"\xef\xbb\xbf", at):
            at += 3
        elif body[at] in b" \t\r\n":
            at += 1
        else:
            break
    return body[at:]


def _reject(stats: dict | None, number: int) -> None:
    if stats is None:
        return
    stats["rejected"] = stats.get("rejected", 0) + 1
    if stats["rejected"] <= 10:
        stats.setdefault("rejected_rows", []).append(number)


def _usable_fix(lat: float, lon: float) -> bool:
    return (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0
            and (lat != 0.0 or lon != 0.0))


def iter_wigle_rows(text: str, *, include_invalid: bool = False) -> Iterator[Dict[str, str]]:
    """Yield one dict per DATA row of a WiGLE CSV, keyed by canonical field name -> raw string value.

    Decoded rows have exactly the ``_YIELD`` keys. An absent field comes back "".
    With include_invalid, an empty dict holds the position of an undecodable data row.
    A column header binds fields by name before a data row is checked, including when MAC is not first.
    Without a header, a known version binds its layout; otherwise a row must fit one known layout.
    Short rows never raise; an out-of-range field yields "".
    """
    idx: Dict[str, int] | None = None
    first_row = _first_text_row(text)
    named_layout = _VERSION_INDEX.get(first_row[0]) if first_row else None
    first = True
    for row in _csv_rows(text):
        if first:
            first = False
            if row and row[0][:1] == "﻿":
                row[0] = row[0][1:]
        if not row:
            continue
        if tuple(row) == SUMMARY_HEADER:
            return
        header = _map_from_header(row)
        if header is not None:
            idx = header
            continue
        row_idx = idx
        if row_idx is None and _MAC_RE.fullmatch(row[0].strip()):
            if named_layout is not None:
                candidate, size = named_layout
                if _fits_layout(row, candidate, size):
                    row_idx = candidate
            else:
                candidates = [candidate for candidate, size in _VERSION_INDEX.values()
                              if _fits_layout(row, candidate, size)]
                if len(candidates) == 1:
                    row_idx = candidates[0]
        if (row_idx is not None and row_idx["mac"] < len(row) and
                _MAC_RE.fullmatch(row[row_idx["mac"]].strip())):
            yield {k: (row[row_idx[k]] if (row_idx.get(k) is not None and
                                      row_idx[k] < len(row)) else "")
                   for k in _YIELD}
        elif include_invalid and not row[0].startswith("WigleWifi-") and (len(row) > 1 or row[0].strip()):
            yield {}


def _wigle_rejections(text: str, stats: dict) -> None:
    # A repeated sighting with a usable fix is valid even if a stronger one won.
    for number, row in enumerate(iter_wigle_rows(text, include_invalid=True), 1):
        if row and row["type"].strip().upper() in ("", "WIFI"):
            try:
                if _usable_fix(float(row["lat"]), float(row["lon"])):
                    continue
            except ValueError:
                pass
        _reject(stats, number)


def netxml_to_points(text: str | bytes, *, stats: dict | None = None
                     ) -> "list[tuple[float, float, str, str]]":
    """Read Kismet .netxml into (lat, lon, ssid, bssid) map points as for WiGLE. Use one valid
    in-range fix per BSSID. Kismet aggregates sightings in gps-info. Prefer avg-, then peak-,
    then min-, and skip its 0/0 no-fix sentinel. Use defusedxml against external entities and
    expansion. A document type without entities needs no fetch. Malformed files return [].
    Awareness-only: reads captured metadata, transmits nothing.
    """
    from defusedxml import ElementTree as ET  # safe parse: forbids entities + external resolution

    # Bytes let the parser honor the file's encoding declaration. String callers already decoded it.
    body = (text if isinstance(text, bytes) else
            re.sub(r"<\?xml[^>]*\?>", "", text.lstrip("﻿ \t\r\n"), count=1))
    try:
        root = ET.fromstring(body)
    except Exception:  # noqa: BLE001 — a malformed / hostile file imports as no points, never crashes
        return []

    best: Dict[str, tuple] = {}
    for number, net in enumerate(root.iter("wireless-network"), 1):
        bssid = (net.findtext("BSSID") or "").strip()
        gps = net.find("gps-info")
        if not _MAC_RE.fullmatch(bssid) or gps is None:
            _reject(stats, number)
            continue
        lat: Optional[float] = None
        lon: Optional[float] = None
        for la, lo in (("avg-lat", "avg-lon"), ("peak-lat", "peak-lon"), ("min-lat", "min-lon")):
            a, o = gps.findtext(la), gps.findtext(lo)
            if not (a and o):
                continue
            try:
                fa, fo = float(a), float(o)
            except ValueError:
                continue
            if fa == 0.0 and fo == 0.0:
                continue  # No fix for this aggregate.
            lat, lon = fa, fo
            break
        if lat is None or lon is None or not _usable_fix(lat, lon):
            _reject(stats, number)
            continue
        b = bssid.upper()
        ssid = net.findtext("SSID/essid") or ""
        best.setdefault(b, (lat, lon, ssid, b))  # one point per network (Kismet pre-aggregates)
    return list(best.values())


def sniff_wardrive_format(text: str) -> str:
    """Format of a wardrive log by content: ``netxml`` | ``div_native`` | ``wigle`` | ``unknown``.

    Content, not extension (a file may be misnamed; Biscuit/Kismet export plain WiGLE CSVs). Kismet
    ``.netxml`` is XML (``<detection-run>``); an ESP32-DIV native SD log has the DIV header names
    in any order; a WiGLE CSV has its pre-header, named fields, or a MAC-first row.
    """
    head = text[:4096]
    opening = next((char for char in head if not (char.isspace() or char == "﻿")), "")
    if opening == "<" and ("<detection-run" in head or "<wireless-network" in head):
        return "netxml"
    try:
        fields = _first_text_row(head)
        if fields is None:
            return "unknown"
        first = fields[0]
        if first.startswith("WigleWifi-"):
            return "wigle"
        if _div_map_from_header(fields) is not None:
            return "div_native"
        if tuple(fields) == SUMMARY_HEADER:
            return "unknown"
        if _map_from_header(fields) is not None or _MAC_RE.fullmatch(first):
            return "wigle"
    except csv.Error:
        return "unknown"
    return "unknown"


def wardrive_points(text: str) -> "list[tuple[float, float, str, str]]":
    """Detect WiGLE CSV (including Biscuit and Kismet .wiglecsv) or Kismet .netxml by content.
    Return (lat, lon, ssid, bssid) points or [] for unknown input without raising.
    Awareness-only.
    """
    from src.core.wardrive import wigle_csv_to_points  # lazy: keeps the module import acyclic

    fmt = sniff_wardrive_format(text)
    if fmt == "netxml":
        return netxml_to_points(text)
    if fmt == "div_native":
        return div_native_to_points(text)   # ESP32-DIV has its own CSV format.
    # Biscuit and Kismet .wiglecsv use the WiGLE reader too. Unrecognized input yields no
    # points.
    return wigle_csv_to_points(text)


def div_native_to_points(text: str, *, stats: dict | None = None
                         ) -> "list[tuple[float, float, str, str]]":
    """Read persistent ESP32-DIV SD logs by header name. The first column is epoch_ms rather
    than a WiGLE MAC (cifertech/ESP32-DIV ``gps.cpp:3447``). The firmware removes its
    temporary WiGLE file. Return (lat, lon, ssid, bssid) for valid BSSIDs and in-range,
    nonzero-pair fixes, deduplicated by BSSID. Stop previews on CSV read errors so rejection
    counts remain complete.
    """
    best: Dict[str, tuple] = {}
    number = 0
    try:
        reader = _csv_rows(text)
        cols: Optional[Dict[str, int]] = None
        for row in reader:
            if not row or (len(row) == 1 and not row[0].strip()):
                continue
            header = _div_map_from_header(row)
            if header is not None:
                cols = header
                continue
            if cols is None:
                continue
            number += 1
            try:
                lat = float(row[cols["lat"]])
                lon = float(row[cols["lon"]])
                bssid = row[cols["bssid"]].strip()
                ssid = row[cols["ssid"]]
            except (KeyError, IndexError, ValueError):
                _reject(stats, number)
                continue
            if not _MAC_RE.fullmatch(bssid) or not _usable_fix(lat, lon):
                _reject(stats, number)
                continue
            best[bssid.upper()] = (lat, lon, ssid, bssid.upper())
    except csv.Error:
        if stats is not None:
            raise
    return list(best.values())


#: Only synthetic fixtures cover this reader. Before marking it verified, check SSID nesting
#: and coordinates against a real GPS-tagged Kismet capture. Version 4 stores degrees scaled by
#: 100000 as integers. Version 5 and later use floating point degrees.
KISMET_READER_HW_VERIFIED = False


def _kismet_ssid(device_json: str) -> str:
    """Try last_beaconed_ssid_record, then last_beaconed_ssid, then the first
    advertised_ssid_map entry. Return an empty string on failure so a corrupt or oversized
    record loses only the name and keeps the location.
    """
    try:
        d11 = (json.loads(device_json).get("dot11.device")) or {}
        rec = d11.get("dot11.device.last_beaconed_ssid_record") or {}
        ssid = rec.get("dot11.advertisedssid.ssid") or d11.get("dot11.device.last_beaconed_ssid")
        if not ssid:
            amap = d11.get("dot11.device.advertised_ssid_map")
            if isinstance(amap, list) and amap:
                ssid = (amap[0] or {}).get("dot11.advertisedssid.ssid")
        return str(ssid) if ssid else ""
    except Exception:  # noqa: BLE001 — a bad blob blanks the name, never drops the point
        return ""


# Kismet's phy_80211.cc also counts WDS and Ad-Hoc/IBSS cells as access points.
_KISMET_AP_TYPES = frozenset({"Wi-Fi AP", "Wi-Fi WDS AP", "Wi-Fi Ad-Hoc"})


def _device_bytes_sql(sqlite_version: tuple[int, int, int]) -> str:
    if sqlite_version >= (3, 43, 0):
        return "octet_length(device)"
    return "length(CAST(device AS BLOB))"


def kismet_db_to_points(path: str, *, max_points: Optional[int] = None,
                        strict: bool = False, stats: dict | None = None
                        ) -> "list[tuple[float, float, str, str]]":
    """Read ordinary Kismet tables with bounded SQLite work and device values."""
    import sqlite3

    best: Dict[str, tuple] = {}
    con = None
    steps = 0
    rows_seen = 0
    skipped_oversize = 0

    def progress() -> int:
        nonlocal steps
        steps += _SQL_PROGRESS_INTERVAL
        return int(steps > SQL_STEP_LIMIT)

    try:
        try:
            con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1",
                                  uri=True, timeout=1.0)
        except (OSError, sqlite3.Error) as error:
            raise ImportFailure("unreadable", "The app cannot read that file.") from error
        con.set_progress_handler(progress, _SQL_PROGRESS_INTERVAL)
        for name in ("KISMET", "devices"):
            schema = con.execute(
                "SELECT type, substr(sql, 1, 100) FROM sqlite_master "
                "WHERE name = ? COLLATE NOCASE LIMIT 1",
                (name,)).fetchone()
            if (schema is None or schema[0] != "table" or
                    (schema[1] or "").lstrip().upper().startswith("CREATE VIRTUAL TABLE")):
                raise ImportFailure(
                    "unsupported", "This file is not a Kismet capture as Kismet writes one.")
        version_row = con.execute("SELECT db_version FROM KISMET LIMIT 1").fetchone()
        db_version = (int(version_row[0]) if version_row and version_row[0] is not None
                      else None)
        device_bytes = _device_bytes_sql(sqlite3.sqlite_version_info)
        cursor = con.execute(
            "SELECT rowid, devmac, avg_lat, avg_lon, type, "
            f"{device_bytes} FROM devices WHERE phyname = ?",
            ("IEEE802.11",))
        while True:
            row = cursor.fetchone()
            if row is None:
                break
            rows_seen += 1
            if rows_seen > ROW_LIMIT:
                raise ImportFailure(
                    "too_many_rows", "The capture has too many device rows to read; nothing was mapped.")
            rowid, devmac, raw_lat, raw_lon, dtype, value_bytes = row
            if value_bytes is not None and value_bytes > DEVICE_VALUE_LIMIT:
                skipped_oversize += 1
                _reject(stats, rows_seen)
                continue
            if (dtype or "") not in _KISMET_AP_TYPES:
                _reject(stats, rows_seen)
                continue
            mac = (devmac or "").strip()
            if not _MAC_RE.fullmatch(mac):
                _reject(stats, rows_seen)
                continue
            try:
                lat, lon = float(raw_lat), float(raw_lon)
            except (TypeError, ValueError):
                _reject(stats, rows_seen)
                continue
            if db_version is not None and db_version < 5:
                lat, lon = lat / 100000.0, lon / 100000.0
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) and (
                    abs(lat) >= 1000 or abs(lon) >= 1000):
                slat, slon = lat / 100000.0, lon / 100000.0
                if -90.0 <= slat <= 90.0 and -180.0 <= slon <= 180.0:
                    lat, lon = slat, slon
            if not _usable_fix(lat, lon):
                _reject(stats, rows_seen)
                continue
            b = mac.upper()
            if b in best:
                continue
            if max_points is not None and len(best) >= max_points:
                raise PointLimitExceeded
            value = con.execute("SELECT device FROM devices WHERE rowid = ?",
                                (rowid,)).fetchone()
            blob = value[0] if value else None
            ssid = _kismet_ssid(
                bytes(blob).decode("utf-8", "replace") if isinstance(blob, (bytes, bytearray))
                else str(blob)) if blob is not None else ""
            best[b] = (lat, lon, ssid, b)
    except PointLimitExceeded:
        raise
    except ImportFailure:
        if strict:
            raise
        return []
    except sqlite3.Error as error:
        if steps > SQL_STEP_LIMIT:
            failure = ImportFailure(
                "read_too_long", "The file took too long to read; nothing was mapped.")
        elif isinstance(error, sqlite3.OperationalError) and any(
                word in str(error).lower() for word in
                ("disk i/o", "locked", "unable to open", "readonly", "permission")):
            failure = ImportFailure("unreadable", "The app cannot read that file.")
        else:
            failure = ImportFailure("parse_error", "The file could not be parsed.")
        if strict:
            raise failure from error
        return []
    except (OSError, ValueError, TypeError) as error:
        if strict:
            raise ImportFailure("unreadable", "The app cannot read that file.") from error
        return []
    finally:
        if stats is not None:
            stats.update(steps=steps, rows=rows_seen, skipped_oversize=skipped_oversize)
        if con is not None:
            con.close()
    return list(best.values())


def _wal_has_content(path: Path) -> bool:
    try:
        return Path(str(path) + "-wal").stat().st_size > 0
    except FileNotFoundError:
        return False


def _same_file(first, second) -> bool:
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _has_wigle_header(text: str) -> bool:
    return any(_map_from_header(row) is not None
               for row in _csv_rows(text))


def verify_saved_log(path: Path, info, expected: tuple[int, str], digest: str) -> None:
    after = path.lstat()
    if (not _same_file(info, after) or not stat.S_ISREG(after.st_mode)
            or info.st_nlink != 1 or after.st_nlink != 1 or info.st_mtime_ns != after.st_mtime_ns
            or info.st_size != after.st_size or (info.st_size, digest) != expected):
        raise ImportFailure("changed", "The log changed. Open it again.")


def import_text(body: bytes, *, wigle_only: bool = False) -> dict:
    """Read a bounded copy of a text log, including the saved-file row diagnostics."""
    if len(body) > TEXT_FILE_LIMIT:
        return {"ok": False, "code": "too_large", "message": "Text file exceeds 16 MiB."}
    stats: dict = {}
    try:
        body = _without_leading_marks_and_blanks(body)
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = body.decode("latin-1")
        fmt = sniff_wardrive_format(text)
        if fmt == "unknown" or (wigle_only and fmt != "wigle"):
            return {"ok": False, "code": "unsupported",
                    "message": "Unsupported wardrive format."}
        if fmt == "netxml":
            points = netxml_to_points(body, stats=stats)
        elif fmt == "div_native":
            points = div_native_to_points(text, stats=stats)
        else:
            points = wardrive_points(text)
        if len(points) > POINT_LIMIT:
            raise PointLimitExceeded
        if fmt == "wigle":
            _wigle_rejections(text, stats)
            if not points and not _has_wigle_header(text):
                return {"ok": False, "code": "unsupported", "format": fmt, **stats,
                        "message": "This WiGLE list has no usable header; add one to place its points."}
    except PointLimitExceeded:
        return {"ok": False, "code": "too_many_points", "format": fmt,
                "message": f"File exceeds the {POINT_LIMIT}-point limit."}
    return _point_result(fmt, points, stats)


def _point_result(fmt, points, stats):
    answer = {"ok": bool(points), "format": fmt}
    for key in ("rejected", "rejected_rows", "skipped_oversize"):
        if stats.get(key):
            answer[key] = stats[key]
    if points:
        answer.update(count=len(points), points=[list(point) for point in points])
    else:
        answer.update(code="no_points", message="No mappable points found.")
    return answer


def import_file(path: str, *, expected: tuple[int, str] | None = None) -> dict:
    """Read one held local file and return points for the web map."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return {"ok": False, "code": "invalid_path", "message": "Choose a local file path."}
    why = local_paths.refusal(path)
    if why is not None:
        return {"ok": False, "code": "invalid_path", "message": why}
    chosen = Path(path)
    try:
        earlier = chosen.lstat()
    except FileNotFoundError:
        return {"ok": False, "code": "not_found", "message": "That file was not found."}
    except OSError:
        return {"ok": False, "code": "unreadable", "message": "The app cannot read that file."}
    if not stat.S_ISREG(earlier.st_mode):
        return {"ok": False, "code": "not_file", "message": "Choose a regular file."}

    stats: dict = {}
    try:
        with open(chosen, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                return {"ok": False, "code": "not_file", "message": "Choose a regular file."}
            if info.st_size > DATABASE_FILE_LIMIT:
                return {"ok": False, "code": "too_large",
                        "message": f"File exceeds {DATABASE_FILE_LIMIT} bytes (256 MiB)."}
            if not _same_file(earlier, info):
                raise ImportFailure("changed", "The file changed while it was read; nothing was mapped.")
            head = source.read(16)
            if head == b"SQLite format 3\x00":
                fmt = "kismet"
                if _wal_has_content(chosen):
                    raise ImportFailure(
                        "capture_open",
                        "The capture is still open in Kismet or was not closed. Close Kismet "
                        "or copy the capture first; nothing was mapped.")
                if expected:
                    source.seek(0)
                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                    verify_saved_log(chosen, info, expected, digest)
                points = kismet_db_to_points(
                    path, max_points=POINT_LIMIT, strict=True, stats=stats)
                if _wal_has_content(chosen):
                    raise ImportFailure(
                        "capture_open",
                        "The capture is still open in Kismet or was not closed. Close Kismet "
                        "or copy the capture first; nothing was mapped.")
                try:
                    after = chosen.stat()
                except FileNotFoundError as error:
                    raise ImportFailure(
                        "changed", "The file changed while it was read; nothing was mapped.") from error
                if expected:
                    verify_saved_log(chosen, info, expected, digest)
                if not _same_file(info, after):
                    raise ImportFailure(
                        "changed", "The file changed while it was read; nothing was mapped.")
            else:
                if info.st_size > TEXT_FILE_LIMIT:
                    return {"ok": False, "code": "too_large",
                            "message": f"Text file exceeds {TEXT_FILE_LIMIT} bytes (16 MiB)."}
                body = head + source.read(TEXT_FILE_LIMIT - len(head) + 1)
                if len(body) > TEXT_FILE_LIMIT:
                    return {"ok": False, "code": "too_large",
                            "message": f"Text file exceeds {TEXT_FILE_LIMIT} bytes (16 MiB)."}
                if expected:
                    verify_saved_log(chosen, info, expected, hashlib.sha256(body).hexdigest())
                return import_text(body)
    except PointLimitExceeded:
        return {"ok": False, "code": "too_many_points", "format": fmt,
                "message": f"File exceeds the {POINT_LIMIT}-point limit."}
    except ImportFailure as failure:
        return {"ok": False, "code": failure.code, "message": failure.message}
    except OSError:
        return {"ok": False, "code": "unreadable", "message": "The app cannot read that file."}
    except Exception:
        return {"ok": False, "code": "parse_error", "message": "The file could not be parsed."}
    return _point_result(fmt, points, stats)
