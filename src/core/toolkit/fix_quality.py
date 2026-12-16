"""Offline placement of timestamped survey samples against recorded GPS evidence.

Times are epoch seconds in their respective clock domains. ``offset_s`` is added
to sample times. A fix must precede a sample in its segment and clock run.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from src.core.field.geo import Fix
from src.core.gps_tracker import sum_is_right
from src.core.wardrive import parse_nmea


def _number(value: float, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"Invalid {name}")


@dataclass(frozen=True, slots=True)
class SurveySample:
    time_s: float
    segment: str
    signal_dbm: float | None = None

    def __post_init__(self) -> None:
        _number(self.time_s, "sample time")
        if type(self.segment) is not str or not self.segment:
            raise ValueError("A sample needs a segment")
        if self.signal_dbm is not None:
            _number(self.signal_dbm, "signal")


@dataclass(frozen=True, slots=True)
class TimedFix:
    time_s: float
    segment: str
    lat: float | None
    lon: float | None
    origin: str
    quality: str
    accuracy_m: float | None = None
    sure: bool = True

    def __post_init__(self) -> None:
        _number(self.time_s, "fix time")
        if type(self.segment) is not str or not self.segment or type(self.origin) is not str or not self.origin:
            raise ValueError("A fix needs a segment and origin")
        if self.quality not in {"none", "2d", "3d", "dgps"} or type(self.sure) is not bool:
            raise ValueError("Invalid fix quality")
        if (self.lat is None) != (self.lon is None):
            raise ValueError("Coordinates must be a pair")
        if self.lat is not None:
            _number(self.lat, "latitude")
            _number(self.lon, "longitude")
            if not -90 <= self.lat <= 90 or not -180 <= self.lon <= 180:
                raise ValueError("Coordinates out of range")
        if self.accuracy_m is not None:
            _number(self.accuracy_m, "accuracy")
            if self.accuracy_m < 0:
                raise ValueError("Negative accuracy")

    @classmethod
    def from_recorded(cls, fix: Fix, segment: str) -> TimedFix:
        if not isinstance(fix, Fix):
            raise ValueError("Expected a recorded fix")
        return cls(fix.time_utc, segment, fix.lat, fix.lon, fix.source,
                   fix.quality, fix.accuracy_m, fix.sure)

    @classmethod
    def from_nmea(cls, line: str, *, received_at_s: float, segment: str,
                  origin: str, sure: bool = True) -> TimedFix:
        """Use a dated capture timestamp; NMEA GGA alone has no calendar date."""
        if type(line) is not str or not line.startswith("$") or not sum_is_right(line):
            raise ValueError("Invalid NMEA sentence")
        parsed = parse_nmea(line)
        if parsed is None:
            raise ValueError("Unsupported NMEA sentence")
        placed = parsed.has_fix and not (parsed.lat == 0 and parsed.lon == 0)
        kind = line[3:6]
        quality = ("dgps" if kind == "GGA" and line.split(",")[6] in {"2", "4", "5"}
                   else "3d" if kind == "GGA" else "2d") if placed else "none"
        accuracy = 5 * parsed.hdop if placed and parsed.hdop > 0 else None
        return cls(received_at_s, segment, parsed.lat if placed else None,
                   parsed.lon if placed else None, origin,
                   quality, accuracy, sure)


@dataclass(frozen=True, slots=True)
class Placement:
    sample: SurveySample
    fix: TimedFix | None
    lat: float | None
    lon: float | None
    age_s: float | None
    reason: str


def join_samples(samples: tuple[SurveySample, ...], fixes: tuple[TimedFix, ...], *,
                 offset_s: float, max_age_s: float = 5.0,
                 max_gap_s: float = 30.0,
                 max_accuracy_m: float | None = None) -> tuple[Placement, ...]:
    """Join to the latest earlier fix without interpolation or cross-run reuse.

    Time reversal starts a new clock run within each named segment. Runs are
    paired by order, so a reset seen in only one stream leaves that run unplaced.
    """
    if type(samples) is not tuple or any(not isinstance(s, SurveySample) for s in samples):
        raise ValueError("Invalid samples")
    if type(fixes) is not tuple or any(not isinstance(f, TimedFix) for f in fixes):
        raise ValueError("Invalid fixes")
    for value, name in ((offset_s, "clock offset"), (max_age_s, "maximum age"),
                        (max_gap_s, "maximum gap")):
        _number(value, name)
    if max_age_s < 0 or max_gap_s <= 0:
        raise ValueError("Invalid age or gap")
    if max_accuracy_m is not None:
        _number(max_accuracy_m, "maximum accuracy")
        if max_accuracy_m < 0:
            raise ValueError("Negative maximum accuracy")

    def runs(items):
        previous: dict[str, float] = {}
        count: dict[str, int] = {}
        for item in items:
            if item.segment in previous and item.time_s < previous[item.segment]:
                count[item.segment] = count.get(item.segment, 0) + 1
            previous[item.segment] = item.time_s
            yield item, (item.segment, count.get(item.segment, 0))

    by_run: dict[tuple[str, int], list[TimedFix]] = {}
    for fix, key in runs(fixes):
        by_run.setdefault(key, []).append(fix)
    result = []
    for sample, key in runs(samples):
        clock_time = sample.time_s + offset_s
        stream = by_run.get(key, ())
        earlier = [fix for fix in stream if fix.time_s <= clock_time]
        if not earlier:
            result.append(Placement(sample, None, None, None, None,
                                    "future_fix" if stream else "no_fix"))
            continue
        fix = earlier[-1]
        age = clock_time - fix.time_s
        later = next((other for other in stream if other.time_s > clock_time), None)
        if later is not None and later.time_s - fix.time_s > max_gap_s and age > 0:
            reason = "gap"
        elif age > max_age_s:
            reason = "stale"
        elif not fix.sure:
            reason = "untrusted"
        elif fix.quality == "none" or fix.lat is None or fix.lon is None:
            reason = "no_position"
        elif max_accuracy_m is not None and (fix.accuracy_m is None or fix.accuracy_m > max_accuracy_m):
            reason = "poor_accuracy"
        else:
            reason = "placed"
        result.append(Placement(sample, fix, fix.lat if reason == "placed" else None,
                                fix.lon if reason == "placed" else None, age, reason))
    return tuple(result)
