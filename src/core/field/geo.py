"""Position history and uncertainty for time-matched sightings."""

from dataclasses import dataclass
from typing import Self

from .codec import (
    Record, boolean, checked, choice, epoch, heading, integer, latitude,
    longitude, nonnegative, number, optional, pattern,
)
from .files import LiveRing


@dataclass(frozen=True)
class Fix(Record):
    time_utc: float = checked(epoch)
    lat: float | None = checked(optional(latitude))
    lon: float | None = checked(optional(longitude))
    alt_m: float | None = checked(optional(number))
    speed_mps: float | None = checked(optional(nonnegative))
    track_deg: float | None = checked(optional(heading))
    hdop: float | None = checked(optional(nonnegative))
    accuracy_m: float | None = checked(optional(nonnegative))
    quality: str = checked(choice("none", "2d", "3d", "dgps"))
    satellites: int | None = checked(optional(integer))
    source: str = checked(pattern(r"nmea:[^\x00\r\n]{1,59}|gpsd|manual|import"))
    sure: bool = checked(boolean)

    @classmethod
    def from_json(cls, d: dict) -> Self:
        # GPSD can give per-axis errors instead of a horizontal radius.
        if isinstance(d, dict) and d.get("accuracy_m") is None:
            axes = [nonnegative(d[k]) for k in ("epx", "epy") if d.get(k) is not None]
            if axes:
                d = dict(d, accuracy_m=max(axes))
        return super().from_json(d)


@dataclass(frozen=True)
class TrackPoint(Record):
    time_utc: float = checked(epoch)
    lat: float = checked(latitude)
    lon: float = checked(longitude)
    alt_m: float | None = checked(optional(number))
    speed_mps: float | None = checked(optional(nonnegative))
    accuracy_m: float | None = checked(optional(nonnegative))


def freshness(fix: Fix | None, now: float) -> str:
    if fix is None or fix.quality == "none" or fix.lat is None or fix.lon is None:
        return "missing"
    if not fix.sure:
        return "rejected"
    if abs(epoch(now) - fix.time_utc) > 5.0:
        return "stale"
    return "fresh"


def read_clocks(wall, monotonic) -> tuple[float, float]:
    """The wall and monotonic times of one moment.

    A pause between the two reads would pass for a clock offset. The monotonic clock is read on both
    sides of the wall clock, and an interrupted reading is taken again.
    """
    best = None
    for _ in range(2):
        before = monotonic()
        now = wall()
        width = monotonic() - before
        if best is None or width < best[0]:
            best = width, now, before
        if width < 0.1:
            break
    return best[1:]


class FixHistory:
    def __init__(self, limit: int = 440, window_s: float = 40.0):
        self._fixes = LiveRing(integer(limit, 1))
        self._window_s = nonnegative(window_s)

    def add(self, fix: Fix) -> None:
        if freshness(fix, fix.time_utc) == "fresh":
            self._fixes.add(fix)

    def nearest(self, time_utc: float) -> Fix | None:
        target = epoch(time_utc)
        fixes = self._fixes.items()
        if not fixes:
            return None
        newest = max(f.time_utc for f in fixes)
        cutoff = newest - self._window_s
        if not cutoff <= target <= newest + self._window_s:
            return None
        return min(
            (f for f in fixes if f.time_utc >= cutoff),
            key=lambda f: abs(f.time_utc - target),
        )


def placement_accuracy(fix: Fix | None, obs_time: float, *, air: bool) -> float | None:
    if fix is None:
        return None
    radius = fix.accuracy_m
    if radius is None:
        if not fix.hdop:
            return None
        radius = max(2.5, 5 * fix.hdop)
    if fix.speed_mps is not None:
        radius += abs(epoch(obs_time) - fix.time_utc) * fix.speed_mps
    return round(radius + (50.0 if air else 0.0), 1)
