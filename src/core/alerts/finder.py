"""Receive-only signal finder for observations already reaching the field hub."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from math import isfinite
from statistics import median
from threading import RLock
from time import time

from src.core.field.codec import epoch, latitude, longitude, number
from src.core.field.files import LiveRing
from src.core.geo.place_measure import LineMeasurement, measure

WORDS = ("VERY COLD", "COLD", "WARM", "WARMER", "HOT", "VERY HOT", "HOLY MOLY!")
MARGINS = (40, 32, 24, 16, 8, 0)


class Finder:
    def __init__(self, hub, position):
        self.position = position
        self._lock = RLock()
        self._unsubscribe = hub.subscribe("observation", self._on_observation)
        self._reset(None, time())

    def _reset(self, key, now):
        self.key = key
        self.address = key
        self.started = now
        self.heard = None
        self.raw = None
        self.smoothed = None
        self.peak = None
        self.level = 0
        self.trim = 0
        self.rise = 0.0
        self.best = None
        self.moves = 0
        self.fingerprint = None
        self.random_address = False
        self.candidates = {}
        self.sources = defaultdict(lambda: LiveRing(5))
        self.history = LiveRing(240)
        self.trail = LiveRing(900)
        self._pending_level = None
        self._pending_count = 0

    def start(self, key):
        if not isinstance(key, str) or not key.strip() or len(key) > 160:
            raise ValueError("a device key is required")
        with self._lock:
            self._reset(key.strip().upper(), time())
            return self.read(0)

    def stop(self):
        with self._lock:
            self._reset(None, time())

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self.key is not None

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()
        self._unsubscribe()

    def _on_observation(self, observation):
        now = time()
        with self._lock:
            if self.key is None:
                return
            address = str(getattr(observation, "address", "")).upper()
            heard = getattr(observation, "heard_at", None)
            rssi = getattr(observation, "rssi", None)
            if not isinstance(heard, (float, int)) or not isfinite(heard) or heard > now + 2 or now - heard > 10:
                return
            if not isinstance(rssi, (float, int)) or not isfinite(rssi) or not -105 <= rssi <= -5:
                return
            fingerprint = self._fingerprint(observation)
            if address != self.address:
                if not self.random_address or self.fingerprint is None or fingerprint != self.fingerprint:
                    return
                if self.heard is None or now - self.heard < 6:
                    return
                if address not in self.candidates and len(self.candidates) >= 32:
                    return
                first, changed = self.candidates.get(address, (float(rssi), False))
                self.candidates[address] = (first, changed or first != float(rssi))
                live = [candidate for candidate, values in self.candidates.items()
                        if values[1]]
                if len(live) != 1 or live[0] != address:
                    return
                self.address = address
                self.moves += 1
                self.candidates.clear()
            elif self.fingerprint is None:
                self.fingerprint = fingerprint
                self.random_address = getattr(observation, "address_type", "") == "random"
            source = getattr(observation, "source", None)
            source_name = f"{getattr(source, 'family', 'unknown')}:{getattr(source, 'id', '')}"
            self.sources[source_name].add((heard, float(rssi)))
            lead = self._lead(now)
            if lead is None:
                return
            recent = [(stamp, value) for stamp, value in self.sources[lead].items() if now - stamp <= 10]
            value = median(item[1] for item in recent)
            self.smoothed = value if self.smoothed is None else self.smoothed * 0.6 + value * 0.4
            self.raw = float(rssi)
            self.heard = heard
            self.history.add((heard, self.smoothed))
            if self.peak is None or self.smoothed > self.peak:
                self.peak = self.smoothed
            if self.history.stats()["count"] >= 8:
                baseline = median(item[1] for item in self.history.items())
                self.best = baseline if self.best is None else self.best * 0.9 + baseline * 0.1
                reference = -36 if getattr(observation, "kind", "") == "wifi" else -48
                self.rise = max(0.0, min(32.0, self.best - (reference - 8)))
            self._update_level(getattr(observation, "kind", ""), now)
            fix = self.position.nearest(heard)
            if fix is not None and getattr(fix, "sure", False):
                self.trail.add({"time": heard, "lat": fix.lat, "lon": fix.lon, "rssi": self.smoothed, "level": self.level})

    @staticmethod
    def _fingerprint(obs):
        if getattr(obs, "kind", "") not in ("ble", "bt"):
            return None
        name = getattr(obs, "name", "")
        manufacturer = getattr(obs, "mfgr_id", None)
        if not name or manufacturer is None:
            return None
        return (name, manufacturer, getattr(obs, "name_hex", None))

    def _lead(self, now):
        candidates = []
        for name, ring in self.sources.items():
            rows = [row for row in ring.items() if now - row[0] <= 10]
            if rows:
                candidates.append((len(rows), max(row[0] for row in rows), name))
        return max(candidates)[2] if candidates else None

    def _update_level(self, kind, now):
        reference = -36 if kind == "wifi" else -48
        value = self.smoothed + self.trim + self.rise
        boundaries = [reference - margin for margin in MARGINS]
        desired = sum(value >= boundary for boundary in boundaries)
        if desired < self.level and value >= boundaries[self.level - 1] - 3:
            desired = self.level
        if desired == self.level:
            self._pending_level = None
            self._pending_count = 0
        else:
            self._pending_count = self._pending_count + 1 if desired == self._pending_level else 1
            self._pending_level = desired
            if self._pending_count >= 2 or self.history.stats()["count"] <= 3:
                self.level = desired
                self._pending_level = None
                self._pending_count = 0

    def reset_peak(self):
        with self._lock:
            self.peak = self.smoothed
            self.best = None
            self.rise = 0.0
            self.trail = LiveRing(900)

    def trim_scale(self, amount):
        with self._lock:
            self.trim = max(-20, min(20, self.trim + int(amount)))

    def read(self, cursor=0, *, now=None):
        with self._lock:
            now = time() if now is None else now
            age = None if self.heard is None else max(0.0, now - self.heard)
            if self.key is None:
                state = "listening"
            elif age is None:
                state = "starting" if now - self.started < 0.25 else "listening"
            elif age <= 2.5:
                state = "live"
            elif self.random_address and age >= 6 and self.fingerprint is not None:
                state = "searching"
            elif age <= 12:
                state = "coasting"
            else:
                state = "lost"
            page = self.history.since(int(cursor))
            recent = [row for row in self.history.items() if now - row[0] <= 30]
            trend = "--"
            if len(recent) >= 4:
                half = len(recent) // 2
                delta = sum(value for _, value in recent[half:]) / len(recent[half:]) - sum(value for _, value in recent[:half]) / half
                trend = "WARMER" if delta > 2 else "COLDER" if delta < -2 else "STEADY"
            return {"key": self.key, "address": self.address, "state": state,
                    "rssi": self.raw if state == "live" else None,
                    "smoothed": self.smoothed if state in ("live", "coasting", "searching") else None,
                    "level": self.level if state in ("live", "coasting", "searching") else 0,
                    "word": WORDS[self.level] if state in ("live", "coasting") else state.upper(),
                    "peak": self.peak, "age_s": age, "trend": trend,
                    "trim": self.trim, "moves": self.moves, "rise": self.rise,
                    "lookalikes": len(self.candidates) if state == "searching" else 0,
                    "history": page.rows, "next_cursor": page.next_cursor, "dropped": page.dropped,
                    "trace": [{"age_s": now - stamp, "rssi": value} for stamp, value in recent],
                    "trail": self.trail.items(),
                    "sources": [{"name": name, "count": ring.stats()["count"],
                                 "age_s": now - ring.items()[-1][0], "rssi": ring.items()[-1][1],
                                 "rate": sum(now - stamp <= 5 for stamp, _ in ring.items()) / 5}
                                for name, ring in self.sources.items() if ring.items()]}


@dataclass(frozen=True)
class _Reading:
    time: float
    rssi: float
    position: tuple[float, float] | None
    fix_time: float | None

    @property
    def stale(self):
        return self.fix_time is not None and abs(self.time - self.fix_time) > 5


def _recording(text):
    if not text.isascii() or len(text) > 49152:
        raise ValueError("Use up to 48 KiB of numeric text.")
    lines = text.strip().splitlines()
    if not 1 <= len(lines) <= 900:
        raise ValueError("Use 1 to 900 samples.")
    readings = []
    for index, line in enumerate(lines, 1):
        try:
            stamp, power, lat, lon, fix = (part.strip() for part in line.split(","))
            stamp = epoch(float(stamp))
            if readings and stamp <= readings[-1].time:
                raise ValueError
            position = None
            if lat or lon:
                position = longitude(float(lon)), latitude(float(lat))
            readings.append(_Reading(stamp, number(float(power), -105, -5), position,
                                     epoch(float(fix)) if fix else None))
        except ValueError:
            raise ValueError(f"Check the five fields and time order on row {index}.") from None
    return readings


def _leg(start, end):
    if start == end or (start[1] == end[1] and
                        (abs(start[1]) == 90 or abs(start[0] - end[0]) == 360)):
        return LineMeasurement(0, None)
    return measure({"type": "LineString", "coordinates": [start, end]})


def _peak_area(readings):
    """Use the strongest recorded fix as the anchor, never extrapolate a transmitter."""
    best = max(readings, key=lambda r: r.rssi)
    if best.rssi - min(r.rssi for r in readings) < 6:
        return None
    near = {r.position for r in readings if best.rssi - r.rssi <= 3}
    radius = max(_leg(best.position, point).length_m for point in near)
    leg = _leg(readings[-1].position, best.position)
    confidence = "Low"
    if len(near) >= 2 and radius <= 25:
        confidence = "High" if len(near) >= 3 and radius <= 10 else "Moderate"
    bearing = leg.initial_bearing_deg if leg.length_m > radius else None
    return dict(lon=best.position[0], lat=best.position[1], rssi=best.rssi,
                support=len(near), radius_m=radius, confidence=confidence,
                range_m=leg.length_m, bearing_deg=bearing)


def review_trail(text, *, overview=False):
    """Review one offline test course. Fix ages are relative to each observation."""
    readings = _recording(text)
    if overview:
        return dict(count=len(readings), duration_s=readings[-1].time - readings[0].time)
    segments = []
    previous = None
    unplaced = stale = gaps = 0
    for row in readings:
        if row.position is None or row.fix_time is None:
            unplaced += 1
            previous = None
            continue
        if row.stale:
            stale += 1
            previous = None
            continue
        if previous is not None and row.time - previous.time > 30:
            gaps += 1
            previous = None
        if previous is None:
            segments.append([])
        segments[-1].append(row.position)
        previous = row
    peak = walked = None
    if len(readings) > 1 and not (unplaced or stale or gaps):
        walked = sum(_leg(a, b).length_m for a, b in pairwise(segments[0]))
        if walked:
            peak = _peak_area(readings)
    return dict(segments=segments, count=len(readings), unplaced=unplaced, stale=stale,
                gaps=gaps, walked_m=walked, peak=peak)


def build(ctx):
    return Finder(ctx.hub, ctx.service("position"))
