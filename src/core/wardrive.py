"""Export GPS-tagged Wi-Fi beacon metadata as WiGLE CSV.

LAWFUL, OWNER-AUTHORIZED USE ONLY. This logs *broadcast* Wi-Fi beacon metadata
(SSID/BSSID/channel/ signal that every AP transmits openly) tagged with your own GPS position
— the same passive activity as WiGLE's app and ESP32 Marauder / Biscuit wardrive mode. It
does NOT deauth, capture handshakes, or touch traffic. Passive beacon wardriving is generally
lawful in the US; you are responsible for local law and for only operating equipment you
own/are authorized to use.

Only write ESP32 observations with a valid GGA or RMC fix. Keep the strongest RSSI per BSSID.
Output uses the WigleWifi-1.6 pre-header and standard 14 columns.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, Optional, TextIO

from src.core.field.codec import csv_field
from src.core.field.security import Security, parse_security

if TYPE_CHECKING:
    from src.core.field.observation import Observation

WIGLE_HEADER = ("MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,"
                "CurrentLongitude,AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type")
WIGLE_NUMERIC = (4, 5, 6, 7, 8, 9, 10, 12)


def wigle_preamble(app_version: str) -> str:
    return csv_line((
        "WigleWifi-1.6", f"appRelease={app_version}", "model=CyberController",
        f"release={app_version}", "device=cyber-controller", "display=", "board=",
        "brand=LxveAce", "star=Sol", "body=3", "subBody=0",
    ))


def wigle_preheader(app_version: str = "1.0") -> str:
    return wigle_preamble(app_version)


@dataclass
class GpsFix:
    lat: float
    lon: float
    alt: float = 0.0
    has_fix: bool = False
    utc: str = ""
    sats: int = 0        # satellites in use (GGA field 7); 0 when unknown (e.g. an RMC-only fix)
    hdop: float = 0.0    # horizontal dilution of precision (GGA field 8); 0.0 when unknown


@dataclass
class ApObservation:
    bssid: str
    ssid: str = ""
    channel: int = 0
    rssi: int = 0
    auth: str = ""
    kind: str = "WIFI"


def _dm_to_dd(dm: str, hemi: str, limit: float = 180.0) -> Optional[float]:
    """Convert NMEA degrees and minutes plus hemisphere to signed decimal degrees. Return None
    beyond the latitude (90) or longitude (180) limit. A single corrupt UART digit could
    otherwise put impossible fixes on the map and cause upload rejection.
    """
    if not dm:
        return None
    try:
        val = float(dm)
    except ValueError:
        return None
    deg = int(val // 100)
    minutes = val - deg * 100
    dd = deg + minutes / 60.0
    if hemi.upper() in ("S", "W"):
        dd = -dd
    if abs(dd) > limit:
        return None
    return dd


def parse_nmea(line: str) -> Optional[GpsFix]:
    """Parse a GGA or RMC NMEA sentence into a :class:`GpsFix`, or None if not parseable.

    Accepts any talker id (GP/GN/GL/...). ``has_fix`` reflects GGA fix-quality > 0 or RMC status 'A'.
    """
    line = line.strip()
    if not line.startswith("$"):
        return None
    body = line[1:].split("*", 1)[0]
    parts = body.split(",")
    if not parts or len(parts[0]) < 5:
        return None
    kind = parts[0][2:]
    try:
        if kind == "GGA" and len(parts) >= 10:
            utc = parts[1]
            lat = _dm_to_dd(parts[2], parts[3], 90.0)
            lon = _dm_to_dd(parts[4], parts[5], 180.0)
            # Receivers can report 0,0 while acquiring a fix and WiGLE rejects that pair.
            # Either coordinate can be zero on its own.
            if lat == 0.0 and lon == 0.0:
                lat = lon = None
            fix_q = parts[6]
            # Parse altitude, satellite count and HDOP independently. A damaged optional field
            # should not discard a valid position.
            try:
                alt = float(parts[9]) if parts[9] else 0.0
            except ValueError:
                alt = 0.0
            try:
                sats = int(parts[7]) if parts[7] else 0
            except ValueError:
                sats = 0
            try:
                hdop = float(parts[8]) if parts[8] else 0.0
            except ValueError:
                hdop = 0.0
            has_fix = bool(fix_q) and fix_q != "0" and lat is not None and lon is not None
            if lat is None or lon is None:
                return GpsFix(0.0, 0.0, alt, False, utc, sats, hdop)
            return GpsFix(lat, lon, alt, has_fix, utc, sats, hdop)
        if kind == "RMC" and len(parts) >= 7:
            utc = parts[1]
            status = parts[2]
            lat = _dm_to_dd(parts[3], parts[4], 90.0)
            lon = _dm_to_dd(parts[5], parts[6], 180.0)
            if lat == 0.0 and lon == 0.0:   # Null Island -> no position (see GGA note above)
                lat = lon = None
            has_fix = status.upper() == "A" and lat is not None and lon is not None
            if lat is None or lon is None:
                return GpsFix(0.0, 0.0, 0.0, False, utc)
            return GpsFix(lat, lon, 0.0, has_fix, utc)
    except (ValueError, IndexError):
        return None
    return None


def channel_to_frequency(ch: int) -> int:
    """Wi-Fi channel -> centre frequency in MHz (2.4 GHz + common 5 GHz)."""
    if ch <= 0:
        return 0
    if ch == 14:
        return 2484
    if 1 <= ch <= 13:
        return 2407 + ch * 5
    return 5000 + ch * 5  # 5 GHz (ch 32..177)


_MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")
# An SSID can look like a MAC address. Prefer the labelled BSSID so a network name cannot
# control the deduplication key. Unlabelled scanall rows put the address first.
_BSSID_LABELLED_RE = re.compile(r"\bBSSID[:=]?\s*([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", re.I)
_RSSI_RE = re.compile(r"RSSI[:=]?\s*(-?\d+)", re.I)
# What ESP32 Marauder prints for an access point during scanall and sniffbeacon, over the whole
# line (WiFiScan.cpp:7580-7678 and 9040-9083 at v1.20.0, and rows captured from hardware on an
# older build). An older build printed a hidden access point with nothing after the address.
_SCAN_ROW_RE = re.compile(
    r"(-?\d{1,3}) Ch: (\d{1,3}) ([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})(?: ESSID: ?(.*))?")
# After the name scanall prints two bytes of the beacon as upper-case hex, and only when it kept
# the access point in its list (WiFiScan.cpp:7631-7660). They are not part of the name.
_KEPT_TAIL_RE = re.compile(r" [0-9A-F]{2} [0-9A-F]{2}$")
# Rows that begin like a scan row, or carry an address, and are not access points: a station
# ("3: ap: <mac> -> sta: <mac>"), a probe request ("-66 Ch: 6 Client: <mac> Requesting: <name>")
# and a deauth frame that was seen ("-71 Ch: 11 <mac> -> <mac>"). WiFiScan.cpp:7791, 9093, 9410.
_OTHER_ROW_RE = re.compile(
    r"(?:(?:\d{1,6}: )?(?:ap|sta): [0-9a-fA-F:]{17} -> (?:sta|ap): [0-9a-fA-F:]{17}"
    r"|-?\d{1,3} Ch: \d{1,3} (?:Client: [0-9a-fA-F:]{17} Requesting: ?.*"
    r"|[0-9a-fA-F:]{17} -> [0-9a-fA-F:]{17}))")
_MAX_SSID = 32      # a network name is at most 32 octets


def _unprompted(line: str) -> str:
    """*line* without the prompt the firmware prints with no line end (CommandLine.cpp:87)."""
    line = line.strip()
    return line[1:].lstrip() if line.startswith(">") else line


def scan_row(line: str, *, capability_bytes: bool = True) -> Optional[Dict[str, object]]:
    """The access point a Marauder scan row shows, or None when *line* is not such a row.

    ``kept`` says the row carried the two bytes scanall prints for an access point it put in
    its list. Pass ``capability_bytes=False`` for sniffbeacon rows, which never have them, so a
    name that ends in two such words keeps them. A hidden name is printed as the address and
    comes back empty.
    """
    m = _SCAN_ROW_RE.fullmatch(_unprompted(line))
    if m is None:
        return None
    bssid, name = m.group(3).lower(), m.group(4) or ""
    kept = capability_bytes and _KEPT_TAIL_RE.search(name) is not None
    if kept:
        name = name[:-6]
    if name.strip().lower() == bssid:
        name = ""
    return {"bssid": bssid, "rssi": int(m.group(1)), "channel": int(m.group(2)),
            "ssid": name.strip()[:_MAX_SSID], "kept": kept}


_CH_RE = re.compile(r"\bCh(?:annel)?[:=]?\s*(\d+)", re.I)
# Space-separated rows lack pipes. Stop at the next field and require a word boundary so BSSID
# cannot double as an SSID label.
_SSID_RE = re.compile(
    r"\bE?SSID[:=]?\s*(.+?)(?:\s*\||\s+(?:B?SSID|Ch(?:annel)?|RSSI)[:=]|\s*$)", re.I
)
_AUTH_FIELD = re.compile(r"(?:^|\s)(?:Security|Auth|Enc|Encryption)\s*[:=]\s*", re.I)
_AUTH_VALUE = re.compile(
    r"WPA3(?:-SAE)?|WPA2(?:-Personal|-Enterprise|/WPA3)?|WPA(?:-PSK)?|WEP|OPEN", re.I
)
_NEXT_FIELD = re.compile(r"\s+(?:BSSID|Ch(?:annel)?|RSSI)\s*[:=]", re.I)


def _legacy_auth(line: str) -> str | None:
    """None leaves an earlier line intact. A blank marks inconclusive evidence."""
    # An SSID can itself contain "Security: OPEN". Ignore the name before
    # looking for named fields in a space-separated record.
    values = set()
    for part in line.split("|"):
        part = _SSID_RE.sub("", part).strip()
        if _AUTH_VALUE.fullmatch(part):
            values.add(part.upper())
            continue
        for detail in _AUTH_FIELD.split(part)[1:]:
            value = _NEXT_FIELD.split(detail, 1)[0].strip()
            if not _AUTH_VALUE.fullmatch(value):
                return ""
            values.add(value.upper())
    if not values:
        return None
    if len(values) > 1:
        return ""
    value = values.pop()
    return "[ESS]" if value == "OPEN" else f"[{value}][ESS]"


def _extract_ap_fields(line: str) -> Dict[str, object]:
    """Extract whatever AP fields appear on ONE serial line.

    Returns a dict holding only the keys found among ``bssid`` / ``rssi`` / ``channel`` / ``ssid`` /
    ``auth``. Shared by the single-line :func:`parse_marauder_ap` and the multi-line
    :class:`_ApAccumulator` so both read a given field identically.
    """
    row = scan_row(line)
    if row is not None:
        return {key: row[key] for key in ("bssid", "rssi", "channel", "ssid")}
    if _OTHER_ROW_RE.fullmatch(_unprompted(line)):
        return {}       # a station, a probe request or a deauth frame: not an access point
    fields: Dict[str, object] = {}
    bm = _BSSID_LABELLED_RE.search(line)
    m = bm or _MAC_RE.search(line)
    if m:
        fields["bssid"] = m.group(1).lower()
    rm = _RSSI_RE.search(line)
    if rm:
        fields["rssi"] = int(rm.group(1))
    cm = _CH_RE.search(line)
    if cm:
        fields["channel"] = int(cm.group(1))
    sm = _SSID_RE.search(line)
    if sm:
        fields["ssid"] = sm.group(1).strip()
    auth = _legacy_auth(line)
    if auth is not None:
        fields["auth"] = auth
    return fields


def _obs_from_fields(fields: Dict[str, object]) -> ApObservation:
    return ApObservation(
        bssid=str(fields["bssid"]),
        ssid=str(fields.get("ssid", "")),
        channel=int(fields.get("channel", 0)),   # type: ignore[arg-type]
        rssi=int(fields.get("rssi", 0)),          # type: ignore[arg-type]
        auth=str(fields.get("auth", "")),
    )


def parse_marauder_ap(line: str) -> Optional[ApObservation]:
    """Parse one complete ESP32/Marauder line into an ApObservation. Require a BSSID. Extract
    optional RSSI, channel, SSID and encryption by field because layouts vary. _ApAccumulator
    handles multiline output from v1.12.3 onward.
    """
    fields = _extract_ap_fields(line)
    if "bssid" not in fields:
        return None
    return _obs_from_fields(fields)


class _ApAccumulator:
    """Use one accumulator per serial stream. Marauder v1.12.3+ splits AP records across ESSID,
    BSSID, RSSI and optional Ch lines, so parsing each line alone loses fields. Start fresh
    at ESSID or SSID to prevent carryover. Emit an ApObservation once BSSID and RSSI are
    present. Complete legacy and GhostESP pipe records emit immediately.
    """

    def __init__(self) -> None:
        self._record: Optional[Dict[str, object]] = None

    def feed(self, line: str) -> Optional[ApObservation]:
        fields = _extract_ap_fields(line)
        if not fields:
            return None
        if "ssid" in fields or self._record is None:
            self._record = {}
        if "auth" in fields and "auth" in self._record and fields["auth"] != self._record["auth"]:
            fields["auth"] = ""
        self._record.update(fields)
        if "bssid" in self._record and "rssi" in self._record:
            obs = _obs_from_fields(self._record)
            self._record = None
            return obs
        return None


# An untrusted SSID can run a formula when Excel or Calc opens the file, even if the field
# needs no CSV quoting. This can execute commands or disclose data. See OWASP's CSV Injection
# guidance.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_field(s: str) -> str:
    s = "" if s is None else str(s)
    # Escape formula triggers before quoting delimiters so a leading carriage return gets both
    # protections.
    if s and s[0] in _FORMULA_PREFIXES:
        s = "'" + s
    if any(c in s for c in ',"\n\r'):
        return '"' + s.replace('"', '""') + '"'
    return s


_CSV_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")
_CSV_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def clean_csv_text(s: str) -> str:
    return _CSV_CONTROLS.sub(" ", s)


def csv_line(cells: Iterable[object], numeric: tuple[int, ...] = ()) -> str:
    """Keep signed numbers numeric without trusting arbitrary text in numeric columns."""
    fields = []
    for index, cell in enumerate(cells):
        value = "" if cell is None else clean_csv_text(str(cell))
        fields.append(value if index in numeric and _CSV_NUMBER.fullmatch(value) else csv_field(value))
    return ",".join(fields)


def _atomic_write_text(path, text: str, *, newline: str = "") -> None:
    """Sync a temporary sibling before replacing the destination with os.replace. Direct writes
    truncate immediately, so an interruption, full disk or lost drive could destroy a good
    export.
    """
    target = os.fspath(path)
    fd, tmp = tempfile.mkstemp(prefix=".cc-export-", suffix=".part",
                               dir=os.path.dirname(os.path.abspath(target)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:  # noqa: BLE001 - remove the temp on ANY failure, then re-raise (never swallow)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def to_wigle_row(obs: ApObservation, fix: GpsFix, first_seen: str) -> str:
    return ",".join([
        obs.bssid.upper(),
        _csv_field(obs.ssid),
        _csv_field(obs.auth),
        first_seen,
        str(obs.channel),
        str(channel_to_frequency(obs.channel)),
        str(obs.rssi),
        f"{fix.lat:.6f}",
        f"{fix.lon:.6f}",
        f"{fix.alt:.1f}",
        # WiGLE and Marauder estimate accuracy as 2.5 times HDOP. Zero means unknown.
        f"{2.5 * fix.hdop:.1f}" if fix.hdop > 0 else "0",
        "",           # RCOIs
        "",           # MfgrId
        obs.kind,
    ])


def wigle_time(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))


def to_wigle_row_full(obs: Observation) -> list[str] | None:
    """Return WiGLE 1.6 cells, or None when the required MAC is missing."""
    if not obs.address:
        return None
    wifi = obs.kind == "wifi"
    return [
        obs.address.lower(),
        clean_csv_text(obs.name or obs.label or ""),
        clean_csv_text(obs.auth) or ("" if wifi else "Misc [LE]"),
        wigle_time(obs.heard_at),
        str(obs.channel or 0) if wifi else "0",
        str(obs.frequency_mhz) if wifi and obs.frequency_mhz is not None else "",
        str(obs.rssi) if obs.rssi is not None else "",
        f"{obs.lat:.7f}" if obs.lat is not None else "",
        f"{obs.lon:.7f}" if obs.lon is not None else "",
        f"{obs.alt_m:.1f}" if obs.alt_m is not None else "",
        f"{obs.accuracy_m:.1f}" if obs.accuracy_m is not None else "",
        clean_csv_text(obs.rcois),
        str(obs.mfgr_id) if obs.mfgr_id is not None else "",
        obs.kind.upper(),
    ]


@dataclass(frozen=True)
class WardriveObservation:
    """An AP observation with its GPS fix and first-seen timestamp for display and WiGLE export.
    Passive/awareness-only: records broadcast metadata, transmits nothing.
    """

    ap: ApObservation
    fix: GpsFix
    first_seen: str = ""

    @property
    def bssid(self) -> str:
        return self.ap.bssid

    @property
    def ssid(self) -> str:
        return self.ap.ssid

    @property
    def channel(self) -> int:
        return self.ap.channel

    @property
    def rssi(self) -> int:
        return self.ap.rssi

    @property
    def auth(self) -> str:
        return self.ap.auth

    @property
    def kind(self) -> str:
        return self.ap.kind

    @property
    def lat(self) -> float:
        return self.fix.lat

    @property
    def lon(self) -> float:
        return self.fix.lon

    @property
    def alt(self) -> float:
        return self.fix.alt

    @property
    def has_fix(self) -> bool:
        return self.fix.has_fix

    def display_name(self) -> str:
        """SSID for the row, or a placeholder for a hidden/broadcast-suppressed network."""
        return self.ap.ssid if self.ap.ssid else "(hidden)"

    def to_wigle_row(self) -> str:
        """Use the module's to_wigle_row format."""
        return to_wigle_row(self.ap, self.fix, self.first_seen)


def observations_at(aps, fix: GpsFix, first_seen: str = "") -> "list[WardriveObservation]":
    """Pair a batch of AP observations with the same GPS fix."""
    return [WardriveObservation(ap, fix, first_seen) for ap in aps]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _signal_key(rssi: int) -> int:
    """Rank missing RSSI (parser sentinel 0) below real readings, as flock._signal_key does.
    Actual Wi-Fi levels are negative, so sorting numerically would let a missing reading
    displace the strongest location.
    """
    return rssi if rssi != 0 else -9999


@dataclass
class WardriveSession:
    """Drive a wardrive run: feed GPS lines + scan lines; writes deduped WiGLE rows on a valid fix."""
    out: TextIO
    app_version: str = "1.0"
    fix: Optional[GpsFix] = None
    ap_count: int = 0
    seen: Dict[str, int] = field(default_factory=dict)  # bssid -> best RSSI
    _header_written: bool = False
    _parser: _ApAccumulator = field(default_factory=_ApAccumulator)  # stitches multi-line AP records

    def start(self) -> None:
        self.out.write(wigle_preheader(self.app_version) + "\n")
        self.out.write(WIGLE_HEADER + "\n")
        self.out.flush()
        self._header_written = True

    def update_gps(self, line: str) -> Optional[GpsFix]:
        f = parse_nmea(line)
        if f is not None:
            self.fix = f
        return f

    @property
    def has_fix(self) -> bool:
        return bool(self.fix and self.fix.has_fix)

    def observe(self, line: str, now: Optional[str] = None) -> bool:
        """Parse a scan line; if it is an AP and we have a GPS fix, write/refresh a WiGLE row.

        Returns True iff a row was written. De-duplicates by BSSID, keeping the strongest RSSI.
        """
        if not self._header_written:
            self.start()
        obs = self._parser.feed(line)
        if obs is None or not self.has_fix:
            return False
        prev = self.seen.get(obs.bssid)
        if prev is not None and _signal_key(obs.rssi) <= _signal_key(prev):
            return False  # already logged with an equal/stronger signal (a missing-RSSI 0 can't overwrite)
        self.seen[obs.bssid] = obs.rssi
        if prev is None:
            self.ap_count += 1
        self.out.write(to_wigle_row(obs, self.fix, now or _now()) + "\n")
        self.out.flush()
        return True


@dataclass
class MultiWardriveSession:
    """Share one GPS fix across boards with a single receiver. Merge sightings by BSSID for the
    map and WiGLE CSV, keeping the strongest RSSI. ap_count counts unique APs. Keep
    first-seen source counts in per_board only so the CSV stays standard. No Qt or serial
    access.
    """
    out: TextIO
    app_version: str = "1.0"
    fix: Optional[GpsFix] = None
    seen: Dict[str, int] = field(default_factory=dict)          # bssid -> best RSSI (shared across boards)
    per_board: Dict[str, int] = field(default_factory=dict)     # port -> unique APs first seen by that board
    _header_written: bool = False
    # Each port needs its own accumulator or simultaneous multi-line reports could combine
    # fields from different boards.
    _parsers: Dict[str, _ApAccumulator] = field(default_factory=dict)

    def start(self) -> None:
        self.out.write(wigle_preheader(self.app_version) + "\n")
        self.out.write(WIGLE_HEADER + "\n")
        self.out.flush()
        self._header_written = True

    def add_board(self, port: str) -> None:
        """Register a board so it appears in :attr:`per_board` even before it contributes an AP."""
        self.per_board.setdefault(port, 0)

    def update_gps(self, line: str) -> Optional[GpsFix]:
        """Feed one NMEA line from the SHARED GPS; the resulting fix gates every board's rows."""
        f = parse_nmea(line)
        if f is not None:
            self.fix = f
        return f

    @property
    def has_fix(self) -> bool:
        return bool(self.fix and self.fix.has_fix)

    @property
    def ap_count(self) -> int:
        return len(self.seen)                                   # unique APs across every board

    def observe(self, port: str, line: str, now: Optional[str] = None) -> bool:
        """Feed one scan line from *port*. On a valid shared fix, write/refresh a merged WiGLE row.

        Returns True iff a row was written. De-duplicates by BSSID across ALL boards, keeping the strongest
        RSSI; the board that first sees a BSSID gets the per-board credit (a stronger re-sighting by another
        board refreshes the row but is not double-counted).
        """
        if not self._header_written:
            self.start()
        self.per_board.setdefault(port, 0)
        obs = self._parsers.setdefault(port, _ApAccumulator()).feed(line)
        if obs is None or not self.has_fix:
            return False
        prev = self.seen.get(obs.bssid)
        if prev is not None and _signal_key(obs.rssi) <= _signal_key(prev):
            return False  # a missing-RSSI 0 must not overwrite a real reading's merged row/location
        if prev is None:
            self.per_board[port] += 1
        self.seen[obs.bssid] = obs.rssi
        self.out.write(to_wigle_row(obs, self.fix, now or _now()) + "\n")
        self.out.flush()
        return True


@dataclass(frozen=True)
class ScanCommands:
    """The native wardrive scan commands + line terminator for one firmware."""
    start: tuple                # commands to send, in order, to begin an AP scan (pre-commands + the verb)
    stop: str                   # command that halts the scan
    line_ending: str            # terminator the firmware's shell expects (LF for most, CR for Flipper, …)


# Firmware can be unknown until identification. The Marauder fallback records AP beacons only.
_DEFAULT_SCAN = ScanCommands(("scanap",), "stopscan", "\n")


def scan_commands_for(firmware: str) -> ScanCommands:
    """Return firmware-specific start and stop commands and the line terminator. Use
    BROADCAST_CAPABILITIES so mixed boards get their own verbs. Unknown firmware or missing
    capabilities use the Marauder default. Lazy imports keep this module independently
    importable.
    """
    fw = (firmware or "").strip()
    if not fw:
        return _DEFAULT_SCAN
    try:
        from src.core.broadcast import BroadcastVerb
        from src.protocols import get_protocol_module, line_ending_for
    except Exception:  # noqa: BLE001 — resolver deps unavailable -> safe default
        return _DEFAULT_SCAN
    mod = get_protocol_module(fw)
    caps = getattr(mod, "BROADCAST_CAPABILITIES", {}) if mod else {}
    try:
        line_ending = line_ending_for(fw) or "\n"
    except Exception:  # noqa: BLE001
        line_ending = "\n"
    start, stop = _DEFAULT_SCAN.start, _DEFAULT_SCAN.stop
    find = caps.get(BroadcastVerb.FIND_APS)
    if find is not None:
        pre, cmd = find
        start = tuple(pre) + (cmd,)
    stop_cap = caps.get(BroadcastVerb.STOP_ALL)
    if stop_cap is not None:
        stop = stop_cap[1]
    return ScanCommands(start, stop, line_ending)


def summarize_wigle_csv(text: str) -> dict:
    """Summarize networks, open/WPA/WEP/other counts, 2.4 and 5 GHz bands, fix coverage, RSSI range
    and busiest channels. The shared reader skips headers and unusable rows so partial files
    remain readable. Ignore the missing RSSI sentinel (0) when finding extremes.
    """
    from collections import Counter

    from src.core.wardrive_import import iter_wigle_rows  # lazy: keeps the module import acyclic

    summary: dict = {
        "networks": 0, "open": 0, "wpa": 0, "wep": 0,
        "band_24ghz": 0, "band_5ghz": 0, "with_gps": 0,
        "top_channels": [], "rssi_strongest": None, "rssi_weakest": None,
    }
    channels: "Counter[int]" = Counter()
    rssis = []

    def _rssi(s: str) -> Optional[int]:
        try:
            v = int(s)
        except (ValueError, TypeError):
            return None
        return v if v != 0 else None  # 0 is the "no reading" sentinel, not a real strength

    # Each stronger sighting appends a row. Count a BSSID once, using its strongest signal as
    # the session does. Read columns by name for older and reordered layouts.
    best: dict = {}
    gps_macs: set = set()
    for r in iter_wigle_rows(text):
        mac = r["mac"].strip().upper()
        # with_gps counts a BSSID sighted with a GPS fix on ANY row, not just the RSSI winner.
        if r["lat"].strip():
            gps_macs.add(mac)
        prev = best.get(mac)
        if prev is None:
            best[mac] = r
            continue
        cur_r, prev_r = _rssi(r["rssi"]), _rssi(prev["rssi"])
        if cur_r is not None and (prev_r is None or cur_r > prev_r):
            best[mac] = r  # a real, stronger reading beats the 0 sentinel / a weaker one

    for mac, r in best.items():
        summary["networks"] += 1
        wifi = r["type"].strip().upper() in ("", "WIFI")
        security = parse_security(r["auth"]) if wifi else Security.UNKNOWN
        if security.is_open:
            summary["open"] += 1
        elif security is Security.WEP:
            summary["wep"] += 1
        elif security in (Security.WPA, Security.WPA2, Security.WPA3, Security.ENTERPRISE):
            summary["wpa"] += 1
        try:
            ch = int(r["channel"])
        except (ValueError, TypeError):
            ch = 0
        if ch:
            channels[ch] += 1
            summary["band_24ghz" if ch <= 14 else "band_5ghz"] += 1
        rssi = _rssi(r["rssi"])
        if rssi is not None:
            rssis.append(rssi)
        if mac in gps_macs:  # this BSSID had a GPS fix on at least one sighting
            summary["with_gps"] += 1
    summary["other"] = summary["networks"] - summary["open"] - summary["wpa"] - summary["wep"]
    summary["top_channels"] = channels.most_common(5)
    if rssis:
        summary["rssi_strongest"], summary["rssi_weakest"] = max(rssis), min(rssis)
    return summary


def wigle_csv_to_points(text: str) -> "list[tuple[float, float, str, str]]":
    """Return (lat, lon, ssid, bssid) for the strongest located sighting per BSSID. Use the
    shared WiGLE reader for both layouts. Ignore explicit non-Wi-Fi rows and skip malformed,
    nonfinite, out-of-range or (0, 0) fixes so stronger unlocated readings cannot hide valid
    points. No Qt dependency. Awareness-only: reads metadata, transmits nothing.
    """
    import math

    from src.core.wardrive_import import iter_wigle_rows  # lazy: keeps the module import acyclic

    def _rssi(s: str) -> Optional[int]:
        try:
            v = int(s)
        except (ValueError, TypeError):
            return None
        return v if v != 0 else None  # 0 is the "no reading" sentinel, not a real strength

    # A stronger reading without a fix must not hide a mappable one. Keep the strongest
    # located sighting per address.
    best: dict = {}  # mac -> (rssi_or_None, lat, lon, ssid)
    for r in iter_wigle_rows(text):
        # Exclude Bluetooth and cellular records from the Wi-Fi layer. Older files can lack a
        # type column, so require an explicit non-Wi-Fi type to discard a row.
        if r["type"].strip().upper() not in ("", "WIFI"):
            continue
        try:
            lat, lon = float(r["lat"]), float(r["lon"])
        except (ValueError, TypeError):
            continue
        if not (math.isfinite(lat) and math.isfinite(lon)):
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue  # out-of-range (garbled): world_px would blow the map extent to a speck
        if lat == 0.0 and lon == 0.0:   # Null Island -> the "no fix" sentinel, not a place
            continue
        mac = r["mac"].strip().upper()
        rssi = _rssi(r["rssi"])
        prev = best.get(mac)
        if prev is None or (rssi is not None and (prev[0] is None or rssi > prev[0])):
            best[mac] = (rssi, lat, lon, r["ssid"])

    return [(lat, lon, ssid, mac) for mac, (_r, lat, lon, ssid) in best.items()]


def wardrive_summary_cli(csv_path: str) -> int:
    """CLI for ``--wardrive-summary``: print headline stats for a WiGLE CSV, then exit (0 on success, 1 if
    the file is missing). Read-only, ASCII-only output for console safety."""
    if not os.path.isfile(csv_path):
        print(f"[wardrive] no such file: {csv_path}")
        return 1
    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        s = summarize_wigle_csv(f.read())
    print(f"[wardrive] {csv_path}")
    print(f"  networks: {s['networks']}  (open {s['open']} / WPA {s['wpa']} / WEP {s['wep']}"
          f" / Other or unknown {s['other']})")
    print(f"  band: 2.4GHz {s['band_24ghz']} / 5GHz {s['band_5ghz']}")
    print(f"  logged with a GPS fix: {s['with_gps']}")
    if s["rssi_strongest"] is not None:
        print(f"  RSSI: strongest {s['rssi_strongest']} dBm / weakest {s['rssi_weakest']} dBm")
    if s["top_channels"]:
        print("  busiest channels: " + ", ".join(f"ch{ch} x{n}" for ch, n in s["top_channels"]))
    return 0


def _xml_text(s: str) -> str:
    """Drop characters forbidden in XML 1.0 before escaping & < >. A single invalid SSID
    character can make the document unreadable. Exclude C0 except tab, LF and CR, surrogates
    and U+FFFE/U+FFFF.
    """
    from xml.sax.saxutils import escape

    def _ok(c: str) -> bool:
        o = ord(c)
        return (o in (0x09, 0x0A, 0x0D)
                or 0x20 <= o <= 0xD7FF
                or 0xE000 <= o <= 0xFFFD
                or 0x10000 <= o <= 0x10FFFF)

    return escape("".join(c for c in s if _ok(c)))


def wigle_csv_to_kml(text: str) -> str:
    """Convert a WiGLE wardrive CSV into KML (Google Earth): one ``<Placemark>`` per network at its
    strongest-RSSI position (via :func:`wigle_csv_to_points`, so it inherits the header-aware
    1.4/1.6 parsing + dedup + no-fix drops), SSID as the placemark name, BSSID in the description.

    Pure + Qt-free. The SSID/BSSID are attacker-controlled (they come off the air), so every value
    is XML-escaped to prevent KML/XML injection (the XML analog of the CSV-injection export rule).
    Awareness-only: reads metadata, transmits nothing.
    """
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
        "<name>Cyber Controller wardrive</name>",
    ]
    for lat, lon, ssid, bssid in wigle_csv_to_points(text):
        name = _xml_text(ssid) or "(hidden)"
        out.append(
            "<Placemark>"
            f"<name>{name}</name>"
            f"<description>BSSID {_xml_text(bssid)}</description>"
            f"<Point><coordinates>{lon:.7f},{lat:.7f},0</coordinates></Point>"
            "</Placemark>"
        )
    out.append("</Document></kml>")
    return "\n".join(out) + "\n"


def wigle_csv_to_gpx(text: str) -> str:
    """Convert a WiGLE wardrive CSV into GPX 1.1 waypoints: one ``<wpt>`` per network at its
    strongest-RSSI position, the SSID as ``<name>`` and the BSSID as ``<desc>``. Reuses
    :func:`wigle_csv_to_points`. Pure; SSID/BSSID XML-escaped (attacker-controlled). Awareness-only.
    """
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="Cyber Controller" '
        'xmlns="http://www.topografix.com/GPX/1/1">',
    ]
    for lat, lon, ssid, bssid in wigle_csv_to_points(text):
        name = _xml_text(ssid) or "(hidden)"
        out.append(
            f'<wpt lat="{lat:.7f}" lon="{lon:.7f}">'
            f"<name>{name}</name>"
            f"<desc>BSSID {_xml_text(bssid)}</desc>"
            "</wpt>"
        )
    out.append("</gpx>")
    return "\n".join(out) + "\n"


def wigle_csv_to_geojson(text: str) -> str:
    """Return a GeoJSON FeatureCollection sorted by BSSID. Each network gets one Point at its
    strongest signal with ssid and bssid properties. Use RFC 7946 [lon, lat] order.
    json.dumps escapes strings so they cannot inject markup. Awareness-only: reads metadata,
    transmits nothing.
    """
    import json

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(lon, 7), round(lat, 7)]},
            "properties": {"ssid": ssid, "bssid": bssid},
        }
        for lat, lon, ssid, bssid in sorted(wigle_csv_to_points(text), key=lambda p: p[3])
    ]
    return json.dumps({"type": "FeatureCollection", "features": features}, indent=2) + "\n"


def wardrive_export_cli(csv_path: str, fmt: str) -> int:
    """CLI for ``--wardrive-kml`` / ``--wardrive-gpx`` / ``--wardrive-geojson``: convert a WiGLE CSV
    to KML/GPX/GeoJSON on stdout, then exit (0 ok, 1 on a missing file / bad format). Read-only."""
    if not os.path.isfile(csv_path):
        print(f"[wardrive] no such file: {csv_path}")
        return 1
    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if fmt == "kml":
        print(wigle_csv_to_kml(text), end="")
    elif fmt == "gpx":
        print(wigle_csv_to_gpx(text), end="")
    elif fmt == "geojson":
        print(wigle_csv_to_geojson(text), end="")
    else:
        print(f"[wardrive] unknown export format: {fmt}")
        return 1
    return 0
