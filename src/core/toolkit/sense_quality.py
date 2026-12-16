"""Compare recorded sensing cadence without interpreting what a reading means.

Times and cadence are seconds on one recorded session clock. A channel identifies
one measured quantity; units and source identities are never converted or merged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def _finite(value: float, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"Invalid {name}")


def _name(value: str, name: str) -> None:
    if type(value) is not str or not value:
        raise ValueError(f"Invalid {name}")


@dataclass(frozen=True, slots=True)
class Reading:
    recorded_s: float
    sampled_s: float
    session: str
    source: str
    channel: str
    unit: str
    value: float
    calibration: str | None

    def __post_init__(self) -> None:
        for value, name in ((self.recorded_s, "record time"),
                            (self.sampled_s, "sample time"), (self.value, "value")):
            _finite(value, name)
        for value, name in ((self.session, "session"), (self.source, "source"),
                            (self.channel, "channel"), (self.unit, "unit")):
            _name(value, name)
        if self.calibration is not None:
            _name(self.calibration, "calibration")
        if self.sampled_s > self.recorded_s:
            raise ValueError("Sample time follows record time")


@dataclass(frozen=True, slots=True)
class QualityWindow:
    start_s: float
    end_s: float
    session: str
    source: str
    channel: str
    unit: str
    state: str
    reading: Reading | None
    trend: int | None


def compare_cadence(
    readings: tuple[Reading, ...], *, start_s: float, end_s: float,
    cadence_s: float, max_age_s: float,
) -> tuple[QualityWindow, ...]:
    """Return fixed windows for each recorded channel, including silent intervals.

    A fresh reading starts or continues a trend. Missing and stale windows break it.
    A calibration change starts a new trend. The result makes no occupancy, health,
    clinical, or location claim.
    """
    if type(readings) is not tuple or any(not isinstance(r, Reading) for r in readings):
        raise ValueError("Invalid readings")
    for value, name in ((start_s, "start"), (end_s, "end"),
                        (cadence_s, "cadence"), (max_age_s, "maximum age")):
        _finite(value, name)
    if end_s <= start_s or cadence_s <= 0 or max_age_s < 0:
        raise ValueError("Invalid time range, cadence, or age")

    streams: dict[tuple[str, str, str, str], list[Reading]] = {}
    for reading in readings:
        if not start_s <= reading.recorded_s < end_s:
            raise ValueError("Reading outside comparison range")
        key = (reading.session, reading.source, reading.channel, reading.unit)
        streams.setdefault(key, []).append(reading)

    result: list[QualityWindow] = []
    count = math.ceil((end_s - start_s) / cadence_s)
    for key, stream in sorted(streams.items()):
        stream.sort(key=lambda r: r.recorded_s)
        previous_calibration: str | None = None
        previous_fresh = False
        trend = 0
        index = 0
        for position in range(count):
            left = start_s + position * cadence_s
            right = min(end_s, start_s + (position + 1) * cadence_s)
            latest: Reading | None = None
            while index < len(stream) and stream[index].recorded_s < right:
                latest = stream[index]
                index += 1
            if latest is None:
                state = "missing"
                current_trend = None
                previous_fresh = False
            elif right - latest.sampled_s > max_age_s:
                state = "stale"
                current_trend = None
                previous_fresh = False
            elif latest.calibration is None:
                state = "uncalibrated"
                current_trend = None
                previous_fresh = False
            else:
                changed = previous_calibration is not None and latest.calibration != previous_calibration
                state = "recalibrated" if changed else "fresh"
                if not previous_fresh or changed:
                    trend += 1
                current_trend = trend
                previous_fresh = True
                previous_calibration = latest.calibration
            result.append(QualityWindow(left, right, *key, state, latest, current_trend))
    return tuple(result)
