"""Remote ID sightings for Tracker & Drone Watch. DroneMeshProtocol decodes
drone-mesh-mapper reports via src.core.remote_id. Key drone_found events by
ASTM Basic ID or, if absent, the observed MAC so a USB report and its relayed
Pilot: update share one row. Fade rows with age and evict the stalest at
capacity. No Qt or I/O.

RX / awareness only — this notices drones, it never touches them.
"""
from __future__ import annotations

from dataclasses import dataclass

_MAX_DRONES = 512        # stalest sighting is evicted when a new drone arrives at the cap
_DEFAULT_TTL = 60.0      # seconds since last_seen after which a sighting is considered stale


@dataclass
class DroneSighting:
    """One decoded drone sighting, deduplicated + aged. A coord is ``0.0`` when not broadcast."""

    key: str
    mac: str = ""
    basic_id: str = ""
    rssi: int = 0
    drone_lat: float = 0.0
    drone_long: float = 0.0
    drone_altitude: int = 0
    pilot_lat: float = 0.0
    pilot_long: float = 0.0
    first_seen: float = 0.0
    last_seen: float = 0.0
    times_seen: int = 0

    @property
    def has_drone_location(self) -> bool:
        return self.drone_lat != 0.0 and self.drone_long != 0.0

    @property
    def has_pilot_location(self) -> bool:
        return self.pilot_lat != 0.0 and self.pilot_long != 0.0

    @property
    def label(self) -> str:
        return self.basic_id or self.mac

    def age(self, now: float) -> float:
        return max(0.0, now - self.last_seen)

    def is_fresh(self, now: float, ttl: float = _DEFAULT_TTL) -> bool:
        return self.age(now) <= ttl

    def freshness(self, now: float, ttl: float = _DEFAULT_TTL) -> float:
        """1.0 just-seen -> 0.0 at/after ttl — a stale row fades by this factor in the view."""
        if ttl <= 0:
            return 1.0
        return max(0.0, min(1.0, 1.0 - self.age(now) / ttl))


def _num(value: object, cast, default):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return default


class DroneWatchModel:
    def __init__(self, max_drones: int = _MAX_DRONES) -> None:
        self._drones: dict[str, DroneSighting] = {}
        self._max_drones = max(1, int(max_drones))

    def __len__(self) -> int:
        return len(self._drones)

    @property
    def count(self) -> int:
        return len(self._drones)

    def observe(self, data: object, now: float) -> "DroneSighting | None":
        """Return the new or updated sighting, or None if both basic_id and mac are missing."""
        if not isinstance(data, dict):
            return None
        basic_id = str(data.get("basic_id", "") or "").strip()
        mac = str(data.get("mac", "") or "").strip().lower()
        key = basic_id or mac
        if not key:
            return None
        d = self._drones.get(key)
        if d is None:
            if len(self._drones) >= self._max_drones:
                self._evict_stalest()
            d = DroneSighting(key=key, mac=mac, basic_id=basic_id, first_seen=now)
            self._drones[key] = d
        # A mesh Pilot update can add an operator position without drone coordinates. Don't
        # overwrite known values with zero or empty fields.
        if mac:
            d.mac = mac
        if basic_id:
            d.basic_id = basic_id
        rssi = _num(data.get("rssi"), int, 0)
        if rssi:
            d.rssi = rssi
        for fld in ("drone_lat", "drone_long", "pilot_lat", "pilot_long"):
            val = _num(data.get(fld), float, 0.0)
            if val != 0.0:
                setattr(d, fld, val)
        alt = _num(data.get("drone_altitude"), int, 0)
        if alt:
            d.drone_altitude = alt
        d.last_seen = now
        d.times_seen += 1
        return d

    def _evict_stalest(self) -> None:
        """Evict the stalest sighting to bound memory."""
        if not self._drones:
            return
        stalest = min(self._drones.values(), key=lambda d: d.last_seen)
        self._drones.pop(stalest.key, None)

    def get(self, key: str) -> "DroneSighting | None":
        return self._drones.get(key.strip()) if isinstance(key, str) else None

    def drones(self, now: float | None = None, ttl: float = _DEFAULT_TTL,
               fresh_only: bool = False) -> "list[DroneSighting]":
        """Snapshot of sightings, most-recently-seen first. fresh_only drops rows older than ttl."""
        rows = list(self._drones.values())
        if fresh_only and now is not None:
            rows = [d for d in rows if d.is_fresh(now, ttl)]
        rows.sort(key=lambda d: d.last_seen, reverse=True)
        return rows

    def summary(self, now: float, ttl: float = _DEFAULT_TTL) -> dict:
        """Header counts: total tracked, fresh, and how many carry a drone / pilot position fix."""
        rows = list(self._drones.values())
        return {
            "total": len(rows),
            "fresh": sum(1 for d in rows if d.is_fresh(now, ttl)),
            "with_drone_location": sum(1 for d in rows if d.has_drone_location),
            "with_pilot_location": sum(1 for d in rows if d.has_pilot_location),
        }
