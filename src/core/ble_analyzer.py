"""Live BLE device table and signal graph. Most firmware reports mac/name/rssi in
ble_found. LxveOS uses addr and adds company/tracker/type. The view supplies parsed
events and timestamps so the model needs no Qt, serial port or clock.

Awareness-only: it visualizes what's advertising nearby and drives no device.

Treat events as untrusted and bound both the table and each RSSI history against floods.
Missing or invalid RSSI is None and never plotted. Substituting zero would imply an
implausible 0 dBm at the antenna.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from src.core.alerts.classify import BleAssessment, assess_advertisement
from src.core.ble_numbers import lookup_appearance, lookup_company, normalize_company

# Bound memory even during a flood of advertisements.
_MAX_DEVICES = 4096      # stalest device is evicted when a new address arrives at the cap
_MAX_SAMPLES = 240       # a few minutes of RSSI at about 1 Hz
_DEFAULT_TTL = 30.0      # seconds since last_seen after which a device is considered stale

# Keep these thresholds in sync with SignalBarsDelegate. Zero bars means no reading.
_BAR_THRESHOLDS = ((-50, 4), (-65, 3), (-75, 2))

# GhostESP can report a device kind without a name.
_KIND_LABELS = {"airtag": "AirTag", "flipper": "Flipper"}


def _as_int(value: object) -> Optional[int]:
    """Coerce an event field to int, or None if unusable. None (not 0) keeps a missing RSSI distinct
    from a real one — the graph plots real samples only, never a phantom 0 dBm."""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _truthy(value: object) -> bool:
    """Tolerant truthiness for a flag arriving as 1/"1"/True/"true"/"yes" across firmwares."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def normalize_addr(data: object) -> Optional[str]:
    """Extract the BLE address from a ble_found / LxveOS ble event and normalize to a lowercase key.
    Accepts mac (Marauder/Ghost/Flipper/etc) or addr (LxveOS). Returns None when neither is
    usable — such an event can't be a table row and is dropped clean."""
    if not isinstance(data, dict):
        return None
    raw = data.get("mac")
    if raw is None or raw == "":
        raw = data.get("addr")
    if not isinstance(raw, str):
        return None
    addr = raw.strip().lower()
    return addr or None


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
class BleDevice:
    """One advertiser per address. Keep the latest RSSI and its min and max. The bounded
    sample ring holds only real (timestamp, rssi) readings, so a device with none has an
    empty graph and zero bars. Once set, the tracker flag survives later unmarked
    sightings.
    """
    addr: str
    name: str = ""
    vendor: str = ""
    company: str = ""          # raw company/manufacturer id when a firmware sends one (LxveOS ble)
    company_name: str = ""     # the id resolved to a Bluetooth-SIG vendor name (e.g. 76 -> "Apple, Inc.")
    appearance: Optional[int] = None  # raw GAP appearance value when advertised (LxveOS ble appr=)
    appearance_name: str = ""  # the appearance resolved to a name (e.g. 962 -> "Mouse")
    addr_type: str = ""        # "public" / "random" when reported
    tracker: bool = False
    kind: str = ""             # device kind when a firmware names one (GhostESP "airtag"/"flipper")
    rssi: Optional[int] = None
    rssi_min: Optional[int] = None
    rssi_max: Optional[int] = None
    first_seen: float = 0.0
    last_seen: float = 0.0
    hits: int = 0
    samples: List[Tuple[float, int]] = field(default_factory=list)
    assessment: BleAssessment | None = None

    def display_name(self) -> str:
        """Prefer the advertised name, then the firmware's kind, then a placeholder.
        Most adverts have no name.
        """
        if self.name:
            return self.name
        if self.kind:
            return _KIND_LABELS.get(self.kind, self.kind.title())
        return "(unknown)"

    def age(self, now: float) -> float:
        """Seconds since this device was last heard (>= 0)."""
        return max(0.0, now - self.last_seen)

    def is_fresh(self, now: float, ttl: float = _DEFAULT_TTL) -> bool:
        return self.age(now) <= ttl

    def freshness(self, now: float, ttl: float = _DEFAULT_TTL) -> float:
        """1.0 just-seen → 0.0 at/after ttl, linear. The view fades a stale row by this factor so a
        device that has left the area visibly decays instead of lingering as if present."""
        if ttl <= 0:
            return 1.0 if self.age(now) <= 0 else 0.0
        return max(0.0, min(1.0, 1.0 - self.age(now) / ttl))

    def bars(self) -> int:
        return rssi_bars(self.rssi)

    def to_dict(self) -> dict:
        row = {
            "addr": self.addr,
            "name": self.name,
            "vendor": self.vendor,
            "company": self.company,
            "company_name": self.company_name,
            "appearance": self.appearance,
            "appearance_name": self.appearance_name,
            "addr_type": self.addr_type,
            "tracker": self.tracker,
            "kind": self.kind,
            "rssi": self.rssi,
            "rssi_min": self.rssi_min,
            "rssi_max": self.rssi_max,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "hits": self.hits,
            "sample_count": len(self.samples),
        }
        if self.assessment is not None:
            hit = next(iter(self.assessment.verdicts), None)
            row["assessment"] = {
                "category": hit.category if hit else "",
                "confidence": self.assessment.confidence,
                "reason": self.assessment.reason,
            }
            if hit and hit.vendor and not (self.vendor or self.company_name):
                row["vendor"] = f"ID hint: {hit.vendor}"
        return row


class BleAnalyzerModel:
    """At max_devices a new address replaces the stalest one. Keep at most max_samples
    graph points per device to bound memory during a flood.
    """

    def __init__(self, max_devices: int = _MAX_DEVICES, max_samples: int = _MAX_SAMPLES) -> None:
        self._devices: "Dict[str, BleDevice]" = {}
        self._max_devices = max(1, int(max_devices))
        self._max_samples = max(1, int(max_samples))

    def observe(self, data: object, now: float) -> Optional[BleDevice]:
        """Fold one BLE sighting into the table. data is a parsed ble_found / LxveOS ble dict;
        now is the caller's timestamp. Returns the updated/created BleDevice, or None when the event
        carries no usable address (dropped clean, never raised)."""
        addr = normalize_addr(data)
        if addr is None:
            return None
        assert isinstance(data, dict)
        rssi = _as_int(data.get("rssi"))

        dev = self._devices.get(addr)
        if dev is None:
            if len(self._devices) >= self._max_devices:
                self._evict_stalest()
            dev = BleDevice(addr=addr, first_seen=now)
            self._devices[addr] = dev

        dev.last_seen = now
        dev.hits += 1

        # A nameless advert mustn't erase a known name.
        name = data.get("name")
        raw = data.get("advertisement_hex")
        dev.assessment = None
        if raw is not None:
            company = normalize_company(data.get("mfgr_id", data.get("company")))
            dev.assessment = assess_advertisement(
                raw, name=name[:64] if isinstance(name, str) else "",
                mfgr_id=int(company, 16) if company else None,
            )
        if isinstance(name, str) and name.strip():
            dev.name = name.strip()
        for src_key, dst in (("vendor", "vendor"), ("company", "company"), ("type", "addr_type")):
            val = data.get(src_key)
            if isinstance(val, str) and val.strip():
                setattr(dev, dst, val.strip())
            elif val is not None and not isinstance(val, str):
                setattr(dev, dst, str(val))  # keep numeric company IDs as string tags
        if dev.company:
            # Keep the raw SIG ID even if the lookup fails. An unknown ID mustn't clear a known
            # vendor.
            resolved = lookup_company(dev.company)
            if resolved:
                dev.company_name = resolved
        appr = _as_int(data.get("appr"))
        if appr is not None:
            # A later advert may omit a known appearance.
            dev.appearance = appr
            resolved_appr = lookup_appearance(appr)
            if resolved_appr:
                dev.appearance_name = resolved_appr
        kind = data.get("kind")
        if isinstance(kind, str) and kind.strip():
            dev.kind = kind.strip()  # e.g. GhostESP "airtag"/"flipper"; sticky like the name
        if _truthy(data.get("tracker")) or dev.kind == "airtag":
            # A plain advert doesn't clear a tracker match. GhostESP can identify an AirTag by
            # kind alone.
            dev.tracker = True

        if rssi is not None:
            dev.rssi = rssi
            dev.rssi_min = rssi if dev.rssi_min is None else min(dev.rssi_min, rssi)
            dev.rssi_max = rssi if dev.rssi_max is None else max(dev.rssi_max, rssi)
            dev.samples.append((now, rssi))
            if len(dev.samples) > self._max_samples:
                del dev.samples[: len(dev.samples) - self._max_samples]
        return dev

    def _evict_stalest(self) -> None:
        """The stalest address most likely left the area. Scan at most max_devices entries."""
        if not self._devices:
            return
        stalest = min(self._devices.values(), key=lambda d: d.last_seen)
        self._devices.pop(stalest.addr, None)

    def __len__(self) -> int:
        return len(self._devices)

    @property
    def device_count(self) -> int:
        return len(self._devices)

    def get(self, addr: str) -> Optional[BleDevice]:
        return self._devices.get(addr.strip().lower()) if isinstance(addr, str) else None

    def devices(self, sort: str = "rssi", now: Optional[float] = None,
                ttl: float = _DEFAULT_TTL, fresh_only: bool = False) -> "List[BleDevice]":
        """Ranked device list. sort: rssi (strongest first), recent (most-recent first),
        name (named before unknown, then address), or hits (busiest first). fresh_only drops devices
        older than ttl (needs now)."""
        items = list(self._devices.values())
        if fresh_only and now is not None:
            items = [d for d in items if d.is_fresh(now, ttl)]
        if sort == "recent":
            items.sort(key=lambda d: d.last_seen, reverse=True)
        elif sort == "hits":
            items.sort(key=lambda d: (d.hits, self._rssi_key(d.rssi)), reverse=True)
        elif sort == "name":
            items.sort(key=lambda d: (d.name == "", d.name.lower(), d.addr))
        else:  # missing RSSI sorts below any reading
            items.sort(key=lambda d: self._rssi_key(d.rssi), reverse=True)
        return items

    @staticmethod
    def _rssi_key(rssi: Optional[int]) -> int:
        """Sort key: a missing RSSI ranks below any real reading (flock's sentinel)."""
        return rssi if rssi is not None else -9999

    def series(self, addr: str) -> "List[Tuple[float, int]]":
        """The (timestamp, rssi) samples for one device (graph data). Empty list for an unknown
        address or a device that never had a parseable RSSI."""
        dev = self.get(addr)
        return list(dev.samples) if dev is not None else []

    def summary(self, now: Optional[float] = None, ttl: float = _DEFAULT_TTL) -> dict:
        """Header counts for tracked, fresh (within ttl), tracker and named devices,
        plus the strongest current signal.
        """
        devs = list(self._devices.values())
        fresh = [d for d in devs if now is None or d.is_fresh(now, ttl)]
        strongest = max((d.rssi for d in fresh if d.rssi is not None), default=None)
        return {
            "total": len(devs),
            "fresh": len(fresh),
            "trackers": sum(1 for d in devs if d.tracker),
            "named": sum(1 for d in devs if d.name),
            "strongest": strongest,
        }

    def prune(self, now: float, ttl: float = _DEFAULT_TTL) -> int:
        """Return the number removed after ttl. To keep stale rows for history, fade
        them with BleDevice.freshness instead.
        """
        stale = [a for a, d in self._devices.items() if not d.is_fresh(now, ttl)]
        for addr in stale:
            del self._devices[addr]
        return len(stale)

    def clear(self) -> None:
        self._devices.clear()


def graph_devices(model: BleAnalyzerModel, now: float, window_s: float = 60.0,
                  limit: int = 6) -> "List[BleDevice]":
    """The strongest devices with a sample in the plotted time window."""
    out = []
    for dev in model.devices(sort="rssi"):
        if dev.rssi is None:
            continue
        if any(t >= now - window_s for t, _ in dev.samples):
            out.append(dev)
        if len(out) >= limit:
            break
    return out
