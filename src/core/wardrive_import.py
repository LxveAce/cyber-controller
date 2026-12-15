"""Read WiGLE fields by header name for summaries, maps and planning. Session imports use
read_wigle_file to preserve producer metadata and complete 1.6 rows.

The summarizer, map and channel planner use the tolerant iterator. Session imports use
read_wigle_file to preserve the producer metadata and every field of a complete 1.6 row.

The point of the seam is version tolerance. The WigleWifi CSV ships in two column layouts we care about:

  * WigleWifi-1.4 (11 cols): MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,
    AltitudeMeters,AccuracyMeters,Type — what most ESP32/Marauder/M5 wardrivers and older Kismet emit.
  * WigleWifi-1.6 (14 cols): MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,
    CurrentLongitude,AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type — what the WiGLE app and current
    Kismet emit.

1.6 inserts a Frequency column at index 5, so RSSI and both coordinates shift one place right. A reader
that assumes one layout silently mis-reads the other — and this app used to require 14 columns outright,
so it dropped every row of a 1.4 file. The fix is to read the column-HEADER row and map each field by
NAME, so 1.4, 1.6, Kismet's .wiglecsv (either version), and reordered/extra columns all read correctly.
When there is no usable header (a hand-edited or synthetic file), we fall back to the 1.6 positions —
exactly what the callers assumed before, so their existing behaviour is unchanged.

Awareness-only: this reads already-captured broadcast metadata and transmits nothing.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional

from src.core.drive.summary_csv import HEADER as SUMMARY_HEADER
from src.core.field import codec
from src.core.field.source import FileKind
from src.core.wardrive import (
    WIGLE_HEADER, WIGLE_NUMERIC, csv_line,
    _MAC_RE,  # a row is DATA iff field 0 is a colon MAC — reuse the one validator
)

_WIGLE_COLUMNS = tuple(WIGLE_HEADER.split(","))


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


# Canonical field -> its index in the WigleWifi-1.6 / 14-col layout. This is the positional FALLBACK used
# until (and unless) a real column-header row rebinds the mapping.
_DEFAULT_INDEX: Dict[str, int] = {
    "mac": 0, "ssid": 1, "auth": 2, "first_seen": 3, "channel": 4, "frequency": 5,
    "rssi": 6, "lat": 7, "lon": 8, "alt": 9, "accuracy": 10, "rcois": 11, "mfgrid": 12, "type": 13,
}

# WiGLE column-header name (upper, stripped, BOM-stripped) -> canonical field.
_HEADER_NAME: Dict[str, str] = {
    "MAC": "mac", "SSID": "ssid", "AUTHMODE": "auth", "FIRSTSEEN": "first_seen",
    "CHANNEL": "channel", "FREQUENCY": "frequency", "RSSI": "rssi",
    "CURRENTLATITUDE": "lat", "CURRENTLONGITUDE": "lon", "ALTITUDEMETERS": "alt",
    "ACCURACYMETERS": "accuracy", "RCOIS": "rcois", "MFGRID": "mfgrid", "TYPE": "type",
}

# A header row is only TRUSTED (name-mapped) if it resolves every field a caller keys on; otherwise it is
# junk that happens to share a token or two, and we keep the positional fallback.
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


def iter_wigle_rows(text: str) -> Iterator[Dict[str, str]]:
    """Yield one dict per DATA row of a WiGLE CSV, keyed by canonical field name -> raw string value.

    Always yields exactly the ``_YIELD`` keys; a field the active layout doesn't carry comes back "".
    Callers keep their own ``int()``/``float()`` parsing and try/except, so tolerance is unchanged. The
    ``WigleWifi`` pre-header and the column-header row are skipped by the MAC-in-field-0 gate; a real
    column header re-binds the mapping — so a 1.4 file reads at 1.4 positions, a 1.6 file at 1.6
    positions, and a concatenated mixed-version file switches at each header. Short rows never raise; an
    out-of-range index just yields "".
    """
    idx = dict(_DEFAULT_INDEX)  # 1.6 positions until a usable header rebinds them
    first = True
    for row in csv.reader(io.StringIO(text, newline="")):
        if first:
            first = False
            if row and row[0][:1] == "﻿":
                row[0] = row[0][1:]
        if not row:
            continue
        if _MAC_RE.fullmatch(row[0].strip()):  # a DATA row iff field 0 is a colon MAC
            yield {k: (row[idx[k]] if (idx.get(k) is not None and idx[k] < len(row)) else "")
                   for k in _YIELD}
            continue
        if tuple(row) == SUMMARY_HEADER:
            return
        header = _map_from_header(row)  # otherwise it might be a (re-)binding column header
        if header is not None:
            idx = header
        # a pre-header line / junk / an unusable header: ignore it and keep the current mapping


def netxml_to_points(text: str) -> "list[tuple[float, float, str, str]]":
    """Parse a Kismet ``.netxml`` (its legacy XML export) into map points ``[(lat, lon, ssid, bssid)]``,
    one per network — the same 4-tuple shape :func:`~src.core.wardrive.wigle_csv_to_points` returns, so
    the map's AP layer plots both the same way.

    Mirrors the CSV path's guarantees: only a network with a real, in-range, non-Null-Island fix is
    emitted, deduped by BSSID. Kismet pre-aggregates each network's sightings, so the position is read
    from ``<gps-info>`` — preferring ``avg-`` (then ``peak-``, then ``min-``); a ``0/0`` aggregate is
    Kismet's no-fix sentinel and is skipped. Parsed with ``defusedxml`` (no external-entity or
    entity-expansion exposure). Tolerant: a malformed file yields ``[]`` rather than raising.
    Awareness-only: reads captured metadata, transmits nothing.
    """
    import math
    import re

    from defusedxml import ElementTree as ET  # safe parse: forbids entities + external resolution

    # ElementTree rejects a `str` still carrying an `<?xml encoding=...?>` declaration (the caller
    # already decoded the bytes, so the declared encoding is moot); drop the declaration so it parses.
    body = re.sub(r"<\?xml[^>]*\?>", "", text, count=1)
    try:
        root = ET.fromstring(body)
    except Exception:  # noqa: BLE001 — a malformed / hostile file imports as no points, never crashes
        return []

    best: Dict[str, tuple] = {}
    for net in root.iter("wireless-network"):
        bssid = (net.findtext("BSSID") or "").strip()
        if not _MAC_RE.fullmatch(bssid):
            continue
        gps = net.find("gps-info")
        if gps is None:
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
        if lat is None or lon is None:
            continue
        if not (math.isfinite(lat) and math.isfinite(lon)):
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue
        b = bssid.upper()
        ssid = (net.findtext("SSID/essid") or "").strip()
        best.setdefault(b, (lat, lon, ssid, b))  # one point per network (Kismet pre-aggregates)
    return list(best.values())


def sniff_wardrive_format(text: str) -> str:
    """Format of a wardrive log by content: ``netxml`` | ``div_native`` | ``wigle`` | ``unknown``.

    Content, not extension (a file may be misnamed; Biscuit/Kismet export plain WiGLE CSVs). Kismet
    ``.netxml`` is XML (``<detection-run>``); an ESP32-DIV native SD log opens with an ``epoch_ms``
    header (its own CSV); a WiGLE CSV opens with a ``WigleWifi-`` pre-header or a MAC-first row.
    """
    head = text[:4096]
    if "<detection-run" in head or "<wireless-network" in head:
        return "netxml"
    for line in io.StringIO(head):
        s = line.strip().lstrip("﻿").strip()
        if not s:
            continue
        if s.startswith("WigleWifi-"):
            return "wigle"
        first = s.split(",", 1)[0].strip().strip('"')
        if first.lower().startswith("epoch_ms"):   # ESP32-DIV native SD log (its own CSV)
            return "div_native"
        if first.upper() == "MAC" and sniff_kind("", s) is FileKind.SUMMARY:
            return "unknown"
        if first.upper() == "MAC" or _MAC_RE.fullmatch(first):
            return "wigle"
        break  # the first non-empty line settles it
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


def div_native_to_points(text: str) -> "list[tuple[float, float, str, str]]":
    """Parse an ESP32-DIV **native** wardrive SD log into ``[(lat, lon, ssid, bssid)]``.

    DIV's persistent on-SD log is its OWN CSV (``epoch_ms,utc,date,lat,lon,...,ssid,bssid,...`` --
    cifertech/ESP32-DIV ``gps.cpp:3447``; the firmware keys on ``strncmp(line,"epoch_ms",8)``), NOT
    WiGLE. Its WiGLE file is a transient ``SD.remove``'d temp, so the file a user pulls off the card
    is THIS one, which the WiGLE reader (field 0 is a numeric epoch, not a MAC) drops entirely.
    Columns resolve BY HEADER NAME. Same guards as the sibling readers (in-range, non-Null-Island,
    valid BSSID, deduped by BSSID); tolerant -- a malformed file yields ``[]``, never raises.
    """
    import csv
    import math

    best: Dict[str, tuple] = {}
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        cols: Optional[Dict[str, int]] = None
        for row in reader:
            if not row:
                continue
            if cols is None:                      # skip until (and including) the epoch_ms header
                if row[0].strip().lstrip("﻿").lower().startswith("epoch_ms"):
                    cols = {name.strip().lower(): i for i, name in enumerate(row)}
                continue
            try:
                lat = float(row[cols["lat"]])
                lon = float(row[cols["lon"]])
                bssid = row[cols["bssid"]].strip()
                ssid = row[cols["ssid"]].strip()
            except (KeyError, IndexError, ValueError):
                continue
            if not _MAC_RE.fullmatch(bssid):
                continue
            if not (math.isfinite(lat) and math.isfinite(lon)):
                continue
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                continue
            if lat == 0.0 and lon == 0.0:
                continue                          # DIV's no-fix sentinel (0/0)
            best[bssid.upper()] = (lat, lon, ssid, bssid.upper())
    except Exception:  # noqa: BLE001 — a huge-field / hostile file imports as no points, never raises
        pass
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
        return str(ssid).strip() if ssid else ""
    except Exception:  # noqa: BLE001 — a bad blob blanks the name, never drops the point
        return ""


# Kismet's phy_80211.cc also counts WDS and Ad-Hoc/IBSS cells as access points.
_KISMET_AP_TYPES = frozenset({"Wi-Fi AP", "Wi-Fi WDS AP", "Wi-Fi Ad-Hoc"})


def kismet_db_to_points(path: str) -> "list[tuple[float, float, str, str]]":
    """Parse a Kismet ``.kismet`` SQLite log (its native format) into map points ``[(lat, lon, ssid,
    bssid)]`` — the same 4-tuple the CSV/netxml readers return. Kismet aggregates one row per device, so
    one AP -> one point; read READ-ONLY and streamed (a multi-GB log never loads whole), with the same
    guarantees as :func:`wigle_csv_to_points` (AP-type networks only, see :data:`_KISMET_AP_TYPES`;
    dedup by BSSID; drop Null-Island / out-of-range / non-finite). Tolerant: a
    non-Kismet / corrupt / locked / missing file yields ``[]``.

    ⚠️ **HW-UNVERIFIED** (see :data:`KISMET_READER_HW_VERIFIED`) — grounded on the documented schema + a
    synthetic fixture, not a real capture; the v4 int-decode and the SSID JSON nesting are unproven until a
    real GPS-tagged ``.kismet`` confirms them. Awareness-only: opens the DB read-only, never writes it,
    transmits nothing. (A ``.kismet`` is binary SQLite, so it takes a PATH — it can't ride the text
    :func:`wardrive_points` dispatcher; the file-import UI sniffs the SQLite magic / extension and calls
    this directly.)
    """
    import math
    import sqlite3
    from pathlib import Path

    best: Dict[str, tuple] = {}
    con = None
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
        try:
            row = con.execute("SELECT db_version FROM KISMET LIMIT 1").fetchone()
            db_version: Optional[int] = int(row[0]) if row and row[0] is not None else None
        except Exception:  # noqa: BLE001 — absent/unknown version -> the magnitude heuristic below decodes
            db_version = None
        cur = con.execute(
            "SELECT devmac, avg_lat, avg_lon, type, device FROM devices WHERE phyname = ?",
            ("IEEE802.11",))
        while True:
            try:
                r = cur.fetchone()
            except sqlite3.DatabaseError:
                break  # mid-stream corruption: keep the points read so far
            if r is None:
                break
            devmac, raw_lat, raw_lon, dtype, blob = r
            if (dtype or "") not in _KISMET_AP_TYPES:
                continue
            mac = (devmac or "").strip()
            if not _MAC_RE.fullmatch(mac):
                continue
            try:
                lat, lon = float(raw_lat), float(raw_lon)
            except (TypeError, ValueError):
                continue
            if db_version is not None and db_version < 5:
                lat, lon = lat / 100000.0, lon / 100000.0   # v4-: degrees×100000 INT
            # One-way rescue when the version was unreadable: a scaled int read as a double is huge
            # (deg×1e5), so ÷1e5 only rescues a scaled value — a genuine in-range double is never shrunk.
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) and (abs(lat) >= 1000 or abs(lon) >= 1000):
                slat, slon = lat / 100000.0, lon / 100000.0
                if -90.0 <= slat <= 90.0 and -180.0 <= slon <= 180.0:
                    lat, lon = slat, slon
            if not (math.isfinite(lat) and math.isfinite(lon)):
                continue
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                continue
            if lat == 0.0 and lon == 0.0:
                continue  # Kismet no-fix sentinel (also covers a device whose location object is omitted)
            b = mac.upper()
            if b in best:
                continue  # kismetdb UNIQUE(phyname,devmac) already gives one row/AP; first wins
            ssid = _kismet_ssid(
                bytes(blob).decode("utf-8", "replace") if isinstance(blob, (bytes, bytearray))
                else str(blob)) if blob is not None else ""
            best[b] = (lat, lon, ssid, b)
    except Exception:  # noqa: BLE001 — bad/locked/non-kismet/missing file imports as [], never crashes
        return list(best.values())
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass
    return list(best.values())
