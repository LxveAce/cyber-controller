"""Wardriving subsystem — GPS-tagged Wi-Fi capture exported as WiGLE CSV.

LAWFUL, OWNER-AUTHORIZED USE ONLY. This logs *broadcast* Wi-Fi beacon metadata (SSID/BSSID/channel/
signal that every AP transmits openly) tagged with your own GPS position — the same passive activity as
WiGLE's app and ESP32 Marauder / Biscuit wardrive mode. It does NOT deauth, capture handshakes, or
touch traffic. Passive beacon wardriving is generally lawful in the US; you are responsible for local
law and for only operating equipment you own/are authorized to use.

Pipeline (mirrors the Marauder/Biscuit flow):
  * Parse GPS **NMEA** (GGA/RMC) for a position; a row is written ONLY when there is a valid fix
    (matching Marauder's "No Fix" gating — no fix, no row).
  * Parse the ESP32 serial scan output for access points.
  * Emit **WiGLE CSV** (``WigleWifi-1.6`` pre-header + the standard 14-column row) for upload to
    wigle.net, de-duplicated by BSSID (strongest RSSI kept).
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, TextIO

WIGLE_HEADER = ("MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,"
                "CurrentLongitude,AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type")


def wigle_preheader(app_version: str = "1.0") -> str:
    return (f"WigleWifi-1.6,appRelease={app_version},model=CyberController,release={app_version},"
            "device=cyber-controller,display=,board=,brand=LxveAce,star=Sol,body=3,subBody=0")


# ── data ─────────────────────────────────────────────────────────────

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
    auth: str = "[ESS]"
    kind: str = "WIFI"


# ── NMEA GPS parsing ─────────────────────────────────────────────────

def _dm_to_dd(dm: str, hemi: str, limit: float = 180.0) -> Optional[float]:
    """Convert an NMEA ddmm.mmmm / dddmm.mmmm value + hemisphere to signed decimal degrees.

    Returns None for an out-of-range magnitude (pass ``limit=90`` for latitude, ``180`` for longitude).
    A single glitched degree digit on the UART (e.g. 4807.038 -> 9807.038 = 98.1 deg) would otherwise
    yield an impossible-but-``has_fix`` coordinate stamped onto every logged WiGLE/Flock row — points
    that corrupt the map/heatmap and are rejected by wigle.net on upload. Reject them as "no position".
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
    kind = parts[0][2:]  # strip talker id (GP/GN/...)
    try:
        if kind == "GGA" and len(parts) >= 10:
            utc = parts[1]
            lat = _dm_to_dd(parts[2], parts[3], 90.0)
            lon = _dm_to_dd(parts[4], parts[5], 180.0)
            # A fix reported at exactly 0,0 ("Null Island") is the GPS null sentinel, not a real
            # position: receivers emit it during acquisition before convergence, and wigle.net
            # rejects 0,0 rows on upload. A real equator/prime-meridian fix has only ONE coordinate
            # at 0.0, never both — so collapse both-zero to no-position (via the None no-fix path).
            if lat == 0.0 and lon == 0.0:
                lat = lon = None
            fix_q = parts[6]
            # Altitude (field 9), satellites (field 7) and HDOP (field 8) are ancillary — each is guarded on
            # its own so a garbled one never discards an otherwise-valid position fix, only leaves that figure
            # unknown (0). Only lat/lon/fix-quality decide whether we have a usable position.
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


# ── channel / frequency ──────────────────────────────────────────────

def channel_to_frequency(ch: int) -> int:
    """Wi-Fi channel -> centre frequency in MHz (2.4 GHz + common 5 GHz)."""
    if ch <= 0:
        return 0
    if ch == 14:
        return 2484
    if 1 <= ch <= 13:
        return 2407 + ch * 5
    return 5000 + ch * 5  # 5 GHz (ch 32..177)


# ── Marauder/ESP32 scan-line parsing ─────────────────────────────────

_MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")
# BSSID anchored to its OWN label. A bare `_MAC_RE.search` returns the FIRST MAC on the line, so a
# MAC-format SSID (e.g. "aa:aa:aa:aa:aa:aa") in the SSID-before-BSSID single-line forms (legacy
# "SSID: X BSSID: Y" and GhostESP "SSID: X | BSSID: Y | ...") hijacked the BSSID -- steering the
# WiGLE row / dedup key to an attacker-chosen MAC. Prefer the MAC after a literal `BSSID` label;
# fall back to first-MAC only with no label -- the scanall form prints a BARE bssid before the
# ESSID, so first-MAC is already the real bssid there. `\bBSSID` never matches the `SSID` label, so
# an SSID value can no longer supply the BSSID.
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
# SSID capture is BOUNDED: the non-greedy value stops at the next key token (BSSID/SSID/Ch/RSSI) or a
# '|' delimiter, not just at end-of-line. Without that bound a space-separated single-line record with
# no pipe (the legacy Marauder form 'SSID: MyNet BSSID: .. Ch: .. RSSI: ..') lets the group run to EOL
# and swallow the trailing fields into the SSID. Leading \b keeps 'BSSID' from matching as an 'SSID'.
_SSID_RE = re.compile(
    r"\bE?SSID[:=]?\s*(.+?)(?:\s*\||\s+(?:B?SSID|Ch(?:annel)?|RSSI)[:=]|\s*$)", re.I
)
_AUTH_RE = re.compile(r"\b(WPA3|WPA2|WPA|WEP|OPEN)\b", re.I)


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
    # Prefer the labelled BSSID (so a MAC-format SSID can't hijack it); fall back to first-MAC only
    # when no BSSID label is present (the label-less scanall form, where the bare bssid leads).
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
    am = _AUTH_RE.search(line)
    if am:
        tok = am.group(1).upper()
        fields["auth"] = "[ESS]" if tok == "OPEN" else f"[{tok}][ESS]"
    return fields


def _obs_from_fields(fields: Dict[str, object]) -> ApObservation:
    return ApObservation(
        bssid=str(fields["bssid"]),
        ssid=str(fields.get("ssid", "")),
        channel=int(fields.get("channel", 0)),   # type: ignore[arg-type]
        rssi=int(fields.get("rssi", 0)),          # type: ignore[arg-type]
        auth=str(fields.get("auth", "[ESS]")),
    )


def parse_marauder_ap(line: str) -> Optional[ApObservation]:
    """Tolerantly parse ONE self-contained ESP32/Marauder AP scan line into an :class:`ApObservation`.

    Requires a BSSID (MAC); RSSI/channel/SSID/encryption are extracted if present (formats vary across
    Marauder versions, so this is field-extraction rather than a fixed column parse). This is the
    single-line path — modern Marauder (v1.12.3+) streams each AP across SEPARATE lines, which the
    session reassembles via :class:`_ApAccumulator`.
    """
    fields = _extract_ap_fields(line)
    if "bssid" not in fields:
        return None
    return _obs_from_fields(fields)


class _ApAccumulator:
    """Reassemble one AP from either a single line or several consecutive lines.

    Modern Marauder ``scanall`` (v1.12.3+) prints each AP across SEPARATE ``ESSID:`` / ``BSSID:`` /
    ``RSSI:`` (+ optional ``Ch:``) lines, so a stateless single-line parser drops every field except the
    one on the BSSID line — logging an AP with a blank SSID and 0 channel/RSSI. This accumulator stitches
    those fragments into one record and emits an :class:`ApObservation` only once BOTH a BSSID and an
    RSSI have been seen. A complete single-line record (legacy Marauder / GhostESP pipe form) carries all
    fields at once and so emits immediately.

    An ``ESSID``/``SSID`` token starts a fresh record (it is the first line Marauder prints per AP), so a
    new AP never inherits the previous one's fields. Feed exactly the lines from ONE serial stream;
    interleaved streams (several boards) need one accumulator each.
    """

    def __init__(self) -> None:
        self._record: Optional[Dict[str, object]] = None

    def feed(self, line: str) -> Optional[ApObservation]:
        fields = _extract_ap_fields(line)
        if not fields:
            return None
        if "ssid" in fields or self._record is None:
            # A new SSID line — or the first fragment seen — begins a fresh AP record.
            self._record = {}
        self._record.update(fields)
        if "bssid" in self._record and "rssi" in self._record:
            obs = _obs_from_fields(self._record)
            self._record = None
            return obs
        return None


# ── WiGLE CSV row ────────────────────────────────────────────────────

# Leading characters a spreadsheet (Excel / LibreOffice Calc) treats as the start of a *formula*.
# An untrusted free-text field (e.g. an attacker-chosen Wi-Fi SSID) beginning with one of these is
# evaluated on open — enabling DDE/command execution or data exfiltration — even when the value contains
# none of the RFC-4180 delimiters, so quoting alone does NOT stop it. See OWASP "CSV Injection".
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_field(s: str) -> str:
    s = "" if s is None else str(s)
    # Neutralize spreadsheet formula injection before delimiter-quoting: prefix a leading formula
    # trigger with a single quote so Calc/Excel render it as literal text (the SSID stays readable for
    # a wigle.net upload). Done first so a value like "\r=cmd" is both de-fanged and then CR-quoted.
    if s and s[0] in _FORMULA_PREFIXES:
        s = "'" + s
    if any(c in s for c in ',"\n\r'):
        return '"' + s.replace('"', '""') + '"'
    return s


def _atomic_write_text(path, text: str, *, newline: str = "") -> None:
    """Write *text* to *path* atomically: write a temp sibling (fsync'd), then os.replace it onto
    *path*. ``open(path, "w")`` truncates the destination to 0 bytes BEFORE the content exists, so a
    failed/interrupted write (ENOSPC, a removable/network drive dropping, a kill) would destroy a
    good prior file. temp->replace leaves any existing file at *path* untouched on failure — the
    firmware_vault/wordlist_manager pattern, shared by the CSV/JSON exporters."""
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
        # AccuracyMeters: the WiGLE accuracy-estimate convention (2.5 × HDOP), matching Marauder's own
        # wardrive output — using the GPS fix's parsed HDOP we already have. "0" when HDOP is unknown.
        f"{2.5 * fix.hdop:.1f}" if fix.hdop > 0 else "0",
        "",           # RCOIs
        "",           # MfgrId
        obs.kind,
    ])


@dataclass(frozen=True)
class WardriveObservation:
    """One access point heard at a GPS position during a wardrive — the persistent object a wardrive
    session / GPS-domain detail shows, and the triple :func:`to_wigle_row` serializes. Combines the
    AP metadata (:class:`ApObservation`) with the fix (:class:`GpsFix`) it was heard at, plus a
    first-seen stamp. Passive/awareness-only: records broadcast metadata, transmits nothing."""

    ap: ApObservation
    fix: GpsFix
    first_seen: str = ""

    # Flat accessors so a table/detail reads the object directly (delegating to its two parts).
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
        """Serialize to a WiGLE CSV row — identical to the module :func:`to_wigle_row`."""
        return to_wigle_row(self.ap, self.fix, self.first_seen)


def observations_at(aps, fix: GpsFix, first_seen: str = "") -> "list[WardriveObservation]":
    """Pair every AP heard at one GPS position into :class:`WardriveObservation` records — the
    common wardrive case (a batch of APs observed at a single fix)."""
    return [WardriveObservation(ap, fix, first_seen) for ap in aps]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _signal_key(rssi: int) -> int:
    """Comparison key for 'strongest signal'. RSSI 0 is the parser's missing/unknown sentinel
    (:func:`parse_marauder_ap` leaves ``rssi=0`` when a line has no ``RSSI`` token, and real Wi-Fi RSSI is
    strongly negative — 0 dBm at the antenna is physically absurd), so it must rank BELOW any real reading;
    otherwise a no-RSSI sighting (0) would beat a genuine strong reading (e.g. -40) and hijack the mapped
    location. Mirrors :func:`src.core.flock._signal_key`."""
    return rssi if rssi != 0 else -9999


# ── session ──────────────────────────────────────────────────────────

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
    """One wardrive run across MANY boards that share a single GPS feed and one merged WiGLE CSV (F1).

    Most decks have one GPS receiver feeding several capture boards, so this owns ONE :class:`GpsFix` and
    fans it out to every board's AP stream. Observations are de-duplicated into one shared BSSID set
    (strongest RSSI wins), producing a single combined map/CSV. Per-board counts track each board's
    first-seen contribution and ``ap_count`` is the number of unique APs. The output stays standard WiGLE
    (uploadable) — source-port attribution lives in :attr:`per_board`, not in the CSV. Pure: no Qt, no serial.
    """
    out: TextIO
    app_version: str = "1.0"
    fix: Optional[GpsFix] = None
    seen: Dict[str, int] = field(default_factory=dict)          # bssid -> best RSSI (shared across boards)
    per_board: Dict[str, int] = field(default_factory=dict)     # port -> unique APs first seen by that board
    _header_written: bool = False
    # One AP accumulator PER port: boards stream concurrently, so a shared accumulator would interleave
    # different boards' multi-line ESSID/BSSID/RSSI fragments into corrupt records.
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


# ── per-firmware scan commands (F1 slice 3) ──────────────────────────

@dataclass(frozen=True)
class ScanCommands:
    """The native wardrive scan commands + line terminator for one firmware."""
    start: tuple                # commands to send, in order, to begin an AP scan (pre-commands + the verb)
    stop: str                   # command that halts the scan
    line_ending: str            # terminator the firmware's shell expects (LF for most, CR for Flipper, …)


# Legacy Marauder-style fallback, used when the firmware is unknown (Device.firmware often isn't set until a
# board is identified in the Devices tab). "scanap" logs AP beacons only — exactly what a WiGLE run wants.
_DEFAULT_SCAN = ScanCommands(("scanap",), "stopscan", "\n")


def scan_commands_for(firmware: str) -> ScanCommands:
    """Resolve the scan start/stop commands + line terminator for *firmware*.

    Reuses the per-firmware ``BROADCAST_CAPABILITIES`` table (FIND_APS / STOP_ALL) so a mixed deck
    (Marauder, GhostESP, Flock-You, HaleHound, …) each gets its OWN native verb instead of a hardcoded
    ``scanap`` that only Marauder understands — that mismatch is the bug this fixes. Unknown or
    capability-less firmware falls back to the Marauder default. Pure: the protocol/broadcast imports are
    lazy so this module stays importable on its own.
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


# ── wardrive run summary ─────────────────────────────────────────────

def summarize_wigle_csv(text: str) -> dict:
    """Summarize a WiGLE CSV (as written by :class:`WardriveSession`) into headline stats: network count,
    open/WPA/WEP mix, 2.4 vs 5 GHz split, GPS-fix coverage, RSSI range and the busiest channels.

    Pure + unit-tested. Tolerant: the ``WigleWifi`` pre-header, the column header, and any short/garbled data
    row are skipped (only rows whose first field is a real MAC count), so a partial or hand-edited CSV can't
    crash it. The RSSI 0 sentinel (a missing reading) is excluded from the strongest/weakest range.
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

    # The session's WiGLE file is APPEND-ONLY: it writes a fresh row each time a known BSSID is re-seen at
    # a STRONGER RSSI, so one network can own several rows. Counting raw rows over-reports EVERY headline
    # stat on any normal drive (RSSI improves as you approach an AP), contradicting the module's own
    # "de-duplicated by BSSID" contract. De-dup by MAC first — strongest-RSSI row wins, mirroring the
    # session's in-memory dedup — then tally over the unique networks. Rows come from the header-aware
    # reader, so a 1.4 (11-col) or reordered file resolves each field by name, not a fixed position.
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
        auth = r["auth"].upper()
        if "WEP" in auth:
            summary["wep"] += 1
        elif "WPA" in auth:
            summary["wpa"] += 1
        else:
            summary["open"] += 1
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
    summary["top_channels"] = channels.most_common(5)
    if rssis:
        summary["rssi_strongest"], summary["rssi_weakest"] = max(rssis), min(rssis)
    return summary


def wigle_csv_to_points(text: str) -> "list[tuple[float, float, str, str]]":
    """Parse a WiGLE CSV (as written by :class:`WardriveSession`) into map points
    ``[(lat, lon, ssid, bssid), ...]``, one per unique BSSID (strongest-RSSI sighting wins, like
    :func:`summarize_wigle_csv`). Pure + Qt-free, so the map's AP layer is unit-testable headless.

    Tolerant like the summarizer: the pre-header, the column header and any short/garbled row are
    skipped (only a real MAC in field 0 on a full 14-column row counts). A row with no usable
    position -- unparseable, non-finite, or Null-Island ``(0, 0)`` (the "no fix" sentinel) -- is
    dropped, so every point has a real location. Awareness-only: reads metadata, transmits nothing.
    """
    import math

    from src.core.wardrive_import import iter_wigle_rows  # lazy: keeps the module import acyclic

    def _rssi(s: str) -> Optional[int]:
        try:
            v = int(s)
        except (ValueError, TypeError):
            return None
        return v if v != 0 else None  # 0 is the "no reading" sentinel, not a real strength

    # De-dup by MAC like summarize, but a MAP point needs a LOCATION: keep the strongest-RSSI
    # sighting THAT HAS a usable position, so an AP whose loudest sighting lacked a fix still plots
    # at a weaker positioned one (summarize instead reads GPS off the RSSI winner). No positioned
    # sighting for a BSSID -> no point. Rows come from the header-aware reader, so a 1.4 (11-col)
    # file's lat/lon at index 6/7 resolve correctly instead of being dropped.
    best: dict = {}  # mac -> (rssi_or_None, lat, lon, ssid)
    for r in iter_wigle_rows(text):
        # The map's AP layer is labelled "Wi-Fi APs" (green dots); a WiGLE wardrive also logs BLE/BT and
        # cellular rows (Type=BLE/BT/GSM/LTE/…), which mislabel if plotted there. Drop an EXPLICIT non-Wi-Fi
        # Type; keep "WIFI" and an empty/unknown Type (never drop on missing data — a Type-less or headerless
        # CSV still plots). Mirrors kismet_db_to_points' AP-type filter, so both readers agree on the layer.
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
    print(f"  networks: {s['networks']}  (open {s['open']} / WPA {s['wpa']} / WEP {s['wep']})")
    print(f"  band: 2.4GHz {s['band_24ghz']} / 5GHz {s['band_5ghz']}")
    print(f"  logged with a GPS fix: {s['with_gps']}")
    if s["rssi_strongest"] is not None:
        print(f"  RSSI: strongest {s['rssi_strongest']} dBm / weakest {s['rssi_weakest']} dBm")
    if s["top_channels"]:
        print("  busiest channels: " + ", ".join(f"ch{ch} x{n}" for ch, n in s["top_channels"]))
    return 0


def _xml_text(s: str) -> str:
    """Make an attacker-controlled string safe for XML element text: drop every code point the XML
    1.0 ``Char`` production forbids (C0 controls except tab/LF/CR, the surrogate range, and the
    noncharacters U+FFFE/U+FFFF) — any one in an SSID would otherwise yield a document no conformant
    parser accepts — then escape ``& < >``. The XML analog of ``_csv_field``.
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
    """Convert a WiGLE wardrive CSV into a GeoJSON FeatureCollection: one Point Feature per network
    at its strongest-RSSI position (via :func:`wigle_csv_to_points`), ``properties`` = ``{ssid,
    bssid}``. GeoJSON (RFC 7946) coordinates are ``[lon, lat]`` — longitude first. Deterministic
    (sorted by BSSID). ``json.dumps`` escapes every string, so — unlike the KML/GPX siblings — there
    is no markup-injection surface. Awareness-only: reads metadata, transmits nothing.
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
