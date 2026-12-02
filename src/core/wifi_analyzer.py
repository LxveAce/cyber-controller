"""Aggregate parsed Wi-Fi sightings, client associations and capture flags by BSSID for the
access-point and channel views. The caller supplies timestamps. No Qt, serial or clock
access.

Awareness-only: it visualizes what's advertising nearby and drives no device — the view
transmits nothing.

Bound memory against beacon floods and validate input. Missing or invalid RSSI stays None
because substituting 0 dBm would count an implausible reading. Accept the field names each
parser emits (channel/ch, encryption/enc/auth, mac/client_mac, bssid/ap_mac/ap).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

# Bound both tables because nearby devices can flood them with spoofed addresses.
_MAX_APS = 4096            # stalest AP is evicted when a new BSSID arrives at the cap
_MAX_CLIENTS_PER_AP = 512  # per-AP associated-station set cap (a spoofed station flood is bounded)
_MAX_CLIENTS = 8192        # global distinct-station counter cap (bounds the "Clients" rollup)
_DEFAULT_TTL = 30.0        # seconds since last_seen after which an AP is considered stale

# RSSI → signal-bar thresholds, matching SignalBarsDelegate so graph/table agree on "strong":
# > -50 = 4 bars, > -65 = 3, > -75 = 2, else 1. A missing reading is 0 bars.
_BAR_THRESHOLDS = ((-50, 4), (-65, 3), (-75, 2))

# Only an explicit firmware label establishes that a network is open.
_OPEN_TOKENS = frozenset({"open", "none", "opn", "-"})


def _as_int(value: object) -> Optional[int]:
    """Return an integer or None. Substituting zero for missing RSSI or channel would count a
    nonexistent reading.
    """
    # A boolean is never a valid measurement.
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _norm_mac(raw: object) -> Optional[str]:
    """Normalize a MAC/BSSID to a lowercase key, or None when it isn't a usable string."""
    if not isinstance(raw, str):
        return None
    mac = raw.strip().lower()
    return mac or None


def normalize_bssid(data: object) -> Optional[str]:
    """Return a lowercase AP key or None. Index and SSID alone, as in BW16 Vampire output,
    cannot identify a BSSID row.
    """
    if not isinstance(data, dict):
        return None
    return _norm_mac(data.get("bssid"))


def client_assoc_bssid(data: object) -> Optional[str]:
    """The BSSID a station is associated with, across the field names the parsers use: ap_mac
    (Marauder), bssid (ESP32-DIV / its serial fork), ap (LxveOS). None when unattributed (HaleHound
    WIFI_STA reports only the station MAC + RSSI, with no AP)."""
    if not isinstance(data, dict):
        return None
    for key in ("ap_mac", "bssid", "ap"):
        mac = _norm_mac(data.get(key))
        if mac is not None:
            return mac
    return None


def client_mac(data: object) -> Optional[str]:
    """The station's own MAC: client_mac (Marauder) or mac (everyone else)."""
    if not isinstance(data, dict):
        return None
    return _norm_mac(data.get("client_mac")) or _norm_mac(data.get("mac"))


def channel_of(data: dict) -> Optional[int]:
    """Channel from an event: ``channel`` (Marauder/DIV/HaleHound/BW16) or ``ch`` (LxveOS)."""
    ch = _as_int(data.get("channel"))
    return ch if ch is not None else _as_int(data.get("ch"))


def encryption_of(data: dict) -> str:
    """Use encryption (ESP32-DIV), auth (LxveOS) or enc. Missing labels return an empty string
    because unknown encryption cannot establish an open network.
    """
    for key in ("encryption", "enc", "auth"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def is_open(enc: str) -> bool:
    """True only when the encryption label explicitly says open. An empty/unknown label is NOT open
    (we don't know), so a scan that never reported encryption
    reports zero open networks, not all."""
    return isinstance(enc, str) and enc.strip().lower() in _OPEN_TOKENS


def security_grade(enc: str) -> str:
    """Match tokens within combined firmware labels. Check WEP and WPS first because a broken
    cipher or insecure setup downgrades even a WPA2 or WPA3 label. These and deprecated
    WPA1/TKIP are weak (yellow). WPA2, WPA3, SAE and RSN are strong (green). Open, none, opn
    and - indicate open (red). Empty or unrecognized labels stay unknown.
    """
    if not isinstance(enc, str) or not enc.strip():
        return "unknown"
    e = enc.strip().lower()
    if e in _OPEN_TOKENS:
        return "open"
    if "wep" in e or "wps" in e:  # weak regardless of WPA level
        return "weak"
    if "wpa3" in e or "sae" in e or "wpa2" in e or "rsn" in e:
        return "strong"
    if "wpa" in e:  # deprecated WPA1 or TKIP
        return "weak"
    return "unknown"


def rssi_bars(rssi: Optional[int]) -> int:
    """Map an RSSI to 0-4 signal bars (0 = unknown/missing). Pure so graph, table, and header agree;
    thresholds mirror SignalBarsDelegate."""
    if rssi is None:
        return 0
    for floor, bars in _BAR_THRESHOLDS:
        if rssi > floor:
            return bars
    return 1


def rssi_quality(rssi: Optional[int]) -> str:
    """A one-word signal label for the readout: strong / good / fair / weak / — (unknown)."""
    return {0: "—", 1: "weak", 2: "fair", 3: "good", 4: "strong"}[rssi_bars(rssi)]


@dataclass
class AccessPoint:
    """Aggregate sightings per BSSID. Keep the latest RSSI and its min and max. Distinct
    associated station MACs give the client count. Plain beacons never clear handshake, PMKID
    or Guardian rogue flags. An association or capture can establish the BSSID before an AP
    sighting supplies SSID and RSSI, initially empty and None.
    """
    bssid: str
    ssid: str = ""
    channel: Optional[int] = None
    encryption: str = ""
    rssi: Optional[int] = None
    rssi_min: Optional[int] = None
    rssi_max: Optional[int] = None
    rogue: bool = False
    handshake: bool = False
    pmkid: bool = False
    seen_directly: bool = False  # a real ap_found arrived (vs inferred from a client/capture only)
    first_seen: float = 0.0
    last_seen: float = 0.0
    hits: int = 0
    clients: Set[str] = field(default_factory=set)

    def display_ssid(self) -> str:
        """Name for the row, or a placeholder for a hidden/nameless network."""
        return self.ssid if self.ssid else "(hidden)"

    def enc_label(self) -> str:
        """Encryption for the row, or a placeholder when the firmware didn't report it."""
        return self.encryption if self.encryption else "?"

    def client_count(self) -> int:
        return len(self.clients)

    def has_capture(self) -> bool:
        """Whether any crackable material (EAPOL handshake or PMKID) was captured for this AP."""
        return self.handshake or self.pmkid

    def is_open(self) -> bool:
        return is_open(self.encryption)

    def age(self, now: float) -> float:
        """Seconds since this AP was last heard (>= 0)."""
        return max(0.0, now - self.last_seen)

    def is_fresh(self, now: float, ttl: float = _DEFAULT_TTL) -> bool:
        return self.age(now) <= ttl

    def freshness(self, now: float, ttl: float = _DEFAULT_TTL) -> float:
        """1.0 just-seen → 0.0 at/after ttl, linear. The view fades a stale row by this factor so an
        AP that has left range visibly decays instead of lingering as if present."""
        if ttl <= 0:
            return 1.0 if self.age(now) <= 0 else 0.0
        return max(0.0, min(1.0, 1.0 - self.age(now) / ttl))

    def bars(self) -> int:
        return rssi_bars(self.rssi)

    def to_dict(self) -> dict:
        return {
            "bssid": self.bssid,
            "ssid": self.ssid,
            "channel": self.channel,
            "encryption": self.encryption,
            "rssi": self.rssi,
            "rssi_min": self.rssi_min,
            "rssi_max": self.rssi_max,
            "rogue": self.rogue,
            "handshake": self.handshake,
            "pmkid": self.pmkid,
            "seen_directly": self.seen_directly,
            "clients": self.client_count(),
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "hits": self.hits,
        }


class WifiAnalyzerModel:
    """Aggregate events with caller-supplied timestamps for ranked APs, channel occupancy and
    totals. At max_aps evict the stalest BSSID. Bound stations per AP and globally to limit
    flood growth. BSSID-only captures can create a row. Match LxveOS ESSID-only reports to
    all current and future APs sharing the name.
    """

    _AP_EVENTS = ("ap_found", "rogue_ap")

    def __init__(self, max_aps: int = _MAX_APS,
                 max_clients_per_ap: int = _MAX_CLIENTS_PER_AP) -> None:
        self._aps: "Dict[str, AccessPoint]" = {}
        self._max_aps = max(1, int(max_aps))
        self._max_clients_per_ap = max(1, int(max_clients_per_ap))
        self._client_macs: "Set[str]" = set()   # global distinct stations (incl. unattributed ones)
        # Keep all capture kinds by SSID when the BSSID is missing. Bound the table on
        # insertion because nearby devices can invent unlimited names.
        self._essid_captures: "Dict[str, Set[str]]" = {}

    def observe(self, event_type: str, data: object, now: float) -> Optional[AccessPoint]:
        """Return the affected AccessPoint for AP or rogue sightings, station associations and
        handshake or PMKID flags. Ignore unknown events and return None without raising for
        unusable data.
        """
        if not isinstance(data, dict):
            return None
        if event_type in self._AP_EVENTS:
            return self._observe_ap(data, now, rogue=event_type == "rogue_ap")
        if event_type == "client_found":
            return self._observe_client(data, now)
        if event_type == "handshake_captured":
            return self._observe_capture(data, now, "eapol")
        if event_type == "pmkid_captured":
            return self._observe_capture(data, now, "pmkid")
        return None

    def _get_or_create(self, bssid: str, now: float) -> AccessPoint:
        ap = self._aps.get(bssid)
        if ap is None:
            if len(self._aps) >= self._max_aps:
                self._evict_stalest()
            ap = AccessPoint(bssid=bssid, first_seen=now)
            self._aps[bssid] = ap
        return ap

    def _observe_ap(self, data: dict, now: float, rogue: bool) -> Optional[AccessPoint]:
        bssid = normalize_bssid(data)
        if bssid is None:
            return None
        ap = self._get_or_create(bssid, now)
        ap.seen_directly = True
        ap.last_seen = now
        ap.hits += 1

        # A hidden beacon must not erase a known name.
        ssid = data.get("ssid")
        if isinstance(ssid, str) and ssid.strip():
            ap.ssid = ssid.strip()
        ch = channel_of(data)
        if ch is not None:
            ap.channel = ch
        enc = encryption_of(data)
        if enc:
            ap.encryption = enc
        if rogue:
            # sticky: a Guardian evil-twin verdict isn't cleared by a later plain hit
            ap.rogue = True

        rssi = _as_int(data.get("rssi"))
        # Firmware uses nonnegative RSSI for missing readings. Ranking zero as a real signal
        # would put those APs first.
        if rssi is not None and rssi < 0:
            ap.rssi = rssi
            ap.rssi_min = rssi if ap.rssi_min is None else min(ap.rssi_min, rssi)
            ap.rssi_max = rssi if ap.rssi_max is None else max(ap.rssi_max, rssi)

        self._apply_essid_capture(ap)
        return ap

    def _observe_client(self, data: dict, now: float) -> Optional[AccessPoint]:
        mac = client_mac(data)
        if mac is not None and len(self._client_macs) < _MAX_CLIENTS:
            self._client_macs.add(mac)
        bssid = client_assoc_bssid(data)
        if bssid is None:
            # Unassociated stations count only toward the global total.
            return None
        ap = self._get_or_create(bssid, now)
        ap.last_seen = now
        if mac is not None and len(ap.clients) < self._max_clients_per_ap:
            ap.clients.add(mac)
        return ap

    def _observe_capture(self, data: dict, now: float, kind: str) -> Optional[AccessPoint]:
        """Fold a handshake/PMKID capture in. Keys on BSSID when present (Marauder/DIV); LxveOS
        reports only the ESSID, so match every AP with that SSID
        and remember it for later-seen APs."""
        bssid = normalize_bssid(data)
        # The reported kind takes precedence whether or not a BSSID is present.
        data_kind = data.get("kind")
        if isinstance(data_kind, str) and data_kind.strip().lower() == "pmkid":
            kind = "pmkid"
        if bssid is not None:
            ap = self._get_or_create(bssid, now)
            ap.last_seen = now
            self._flag_capture(ap, kind)
            ssid = data.get("ssid") or data.get("essid")
            if isinstance(ssid, str) and ssid.strip() and not ap.ssid:
                ap.ssid = ssid.strip()
            return ap
        essid = data.get("essid") or data.get("ssid")
        if not isinstance(essid, str) or not essid.strip():
            return None
        key = essid.strip().lower()
        self._remember_essid_capture(key, kind)
        matched: Optional[AccessPoint] = None
        for ap in self._aps.values():
            if ap.ssid.strip().lower() == key:
                self._flag_capture(ap, kind)
                ap.last_seen = now
                matched = ap
        return matched

    def _remember_essid_capture(self, key: str, kind: str) -> None:
        """Remember a BSSID-less capture kind for an ESSID so a later-seen AP with that SSID is
        flagged. Accumulates kinds (a network can have both an EAPOL handshake and a PMKID) and is
        bounded: at the AP cap a new ESSID evicts the oldest remembered one, so a flood of distinct
        fake SSIDs can't grow this map without limit."""
        kinds = self._essid_captures.get(key)
        if kinds is None:
            if len(self._essid_captures) >= self._max_aps:
                self._essid_captures.pop(next(iter(self._essid_captures)), None)
            kinds = set()
            self._essid_captures[key] = kinds
        kinds.add(kind)

    @staticmethod
    def _flag_capture(ap: AccessPoint, kind: str) -> None:
        if kind == "pmkid":
            ap.pmkid = True
        else:
            ap.handshake = True

    def _apply_essid_capture(self, ap: AccessPoint) -> None:
        if not ap.ssid:
            return
        for kind in self._essid_captures.get(ap.ssid.strip().lower(), ()):
            self._flag_capture(ap, kind)

    def _evict_stalest(self) -> None:
        """Evict the least recently heard BSSID as most likely out of range. Linear in at most
        max_aps rows.
        """
        if not self._aps:
            return
        stalest = min(self._aps.values(), key=lambda a: a.last_seen)
        self._aps.pop(stalest.bssid, None)

    def __len__(self) -> int:
        return len(self._aps)

    @property
    def ap_count(self) -> int:
        return len(self._aps)

    def get(self, bssid: str) -> Optional[AccessPoint]:
        return self._aps.get(bssid.strip().lower()) if isinstance(bssid, str) else None

    def access_points(self, sort: str = "rssi", now: Optional[float] = None,
                      ttl: float = _DEFAULT_TTL, fresh_only: bool = False) -> "List[AccessPoint]":
        """Ranked AP list. sort: rssi (strongest first), recent (most-recent first), channel (by
        channel then strength), clients (busiest first), or ssid (named before hidden, then BSSID).
        fresh_only drops APs older than ttl (needs now)."""
        items = list(self._aps.values())
        if fresh_only and now is not None:
            items = [a for a in items if a.is_fresh(now, ttl)]
        if sort == "recent":
            items.sort(key=lambda a: a.last_seen, reverse=True)
        elif sort == "channel":
            # Channel ascending (unknown channel last), then strongest first within a channel.
            items.sort(key=lambda a: self._rssi_key(a.rssi), reverse=True)
            items.sort(key=lambda a: (a.channel is None, a.channel or 0))
        elif sort == "clients":
            items.sort(key=lambda a: (a.client_count(), self._rssi_key(a.rssi)), reverse=True)
        elif sort == "ssid":
            items.sort(key=lambda a: (a.ssid == "", a.ssid.lower(), a.bssid))
        else:  # "rssi" (default): strongest first; a missing RSSI ranks below any real reading.
            items.sort(key=lambda a: self._rssi_key(a.rssi), reverse=True)
        return items

    @staticmethod
    def _rssi_key(rssi: Optional[int]) -> int:
        """Sort key: a missing RSSI ranks below any real reading."""
        return rssi if rssi is not None else -9999

    def channel_occupancy(self, now: Optional[float] = None, ttl: float = _DEFAULT_TTL,
                          fresh_only: bool = True) -> "Dict[int, int]":
        """AP count per channel (the channel-view data). Only APs with a known channel are counted;
        fresh_only (default) restricts to APs heard within ttl
        so a channel a network left goes quiet.
        Keyed by channel int → count."""
        out: "Dict[int, int]" = {}
        for ap in self._aps.values():
            if ap.channel is None:
                continue
            if fresh_only and now is not None and not ap.is_fresh(now, ttl):
                continue
            out[ap.channel] = out.get(ap.channel, 0) + 1
        return out

    def strongest_on_channel(self, channel: int, now: Optional[float] = None,
                             ttl: float = _DEFAULT_TTL, fresh_only: bool = True) -> Optional[int]:
        """Highest known RSSI for the channel bar, or None."""
        best: Optional[int] = None
        for ap in self._aps.values():
            if ap.channel != channel or ap.rssi is None:
                continue
            if fresh_only and now is not None and not ap.is_fresh(now, ttl):
                continue
            best = ap.rssi if best is None else max(best, ap.rssi)
        return best

    def summary(self, now: Optional[float] = None, ttl: float = _DEFAULT_TTL) -> dict:
        """Report total, fresh (within ttl), open and capture-bearing APs, distinct stations and
        the strongest current signal.
        """
        aps = list(self._aps.values())
        fresh = [a for a in aps if now is None or a.is_fresh(now, ttl)]
        strongest = max((a.rssi for a in fresh if a.rssi is not None), default=None)
        return {
            "total": len(aps),
            "fresh": len(fresh),
            "open": sum(1 for a in aps if a.is_open()),
            "handshakes": sum(1 for a in aps if a.has_capture()),
            "clients": len(self._client_macs),
            "strongest": strongest,
        }

    def prune(self, now: float, ttl: float = _DEFAULT_TTL) -> int:
        """Remove APs older than ttl and return the count. Views keeping history can fade stale
        rows with AccessPoint.freshness instead.
        """
        stale = [b for b, a in self._aps.items() if not a.is_fresh(now, ttl)]
        for bssid in stale:
            del self._aps[bssid]
        return len(stale)

    def clear(self) -> None:
        self._aps.clear()
        self._client_macs.clear()
        self._essid_captures.clear()


def channel_bars(model: WifiAnalyzerModel, now: float, ttl: float = 30.0,
                 fresh_only: bool = True) -> "List[tuple[int, int, Optional[int]]]":
    """Channel 1-14 baseline followed by observed extra channels in ascending order."""
    occupancy = model.channel_occupancy(now, ttl, fresh_only)
    channels = list(range(1, 15))
    for channel in sorted(occupancy):
        if channel not in channels:
            channels.append(channel)
    return [
        (channel, occupancy.get(channel, 0),
         model.strongest_on_channel(channel, now, ttl, fresh_only)
         if occupancy.get(channel, 0) else None)
        for channel in channels
    ]
