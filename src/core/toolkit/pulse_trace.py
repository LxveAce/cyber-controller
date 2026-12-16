"""Bounded, offline pulse timing for synthetic envelopes and signed IR durations.

Positive IR durations are marks; negative durations are spaces. Intervals carry
microseconds and timing uncertainty. No protocol meaning is inferred.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Literal


Kind = Literal["mark", "space", "unknown"]
MAX_SAMPLES = 1_000_000
MAX_INTERVALS = 100_000
MAX_DURATION_US = 10_000_000
MAX_TOTAL_US = 3_600_000_000


@dataclass(frozen=True, slots=True)
class PulseInterval:
    kind: Kind
    start_us: float
    duration_us: float
    uncertainty_us: float
    complete: bool


class EnvelopeTrace:
    """Incrementally classify finite synthetic amplitudes into timed runs."""

    def __init__(self, sample_rate_hz: float, *, low: float, high: float):
        if (
            type(sample_rate_hz) not in (int, float)
            or not math.isfinite(sample_rate_hz)
            or sample_rate_hz <= 0
            or 1_000_000 / sample_rate_hz > MAX_DURATION_US
        ):
            raise ValueError("invalid sample rate")
        if (
            type(low) not in (int, float)
            or type(high) not in (int, float)
            or not math.isfinite(low)
            or not math.isfinite(high)
            or low < 0
            or low >= high
        ):
            raise ValueError("expected finite nonnegative thresholds with low < high")
        self.period_us = 1_000_000 / sample_rate_hz
        self.low = low
        self.high = high
        self._count = 0
        self._run_start = 0
        self._kind: Kind | None = None
        self._emitted = 0
        self._closed = False

    def _interval(self, end: int, complete: bool) -> PulseInterval:
        assert self._kind is not None
        return PulseInterval(
            self._kind,
            self._run_start * self.period_us,
            (end - self._run_start) * self.period_us,
            self.period_us,
            complete,
        )

    def feed(self, samples: Iterable[float]) -> tuple[PulseInterval, ...]:
        if self._closed:
            raise ValueError("trace is closed")
        result: list[PulseInterval] = []
        for value in samples:
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("envelope samples must be finite and nonnegative")
            if self._count >= MAX_SAMPLES:
                raise ValueError("too many envelope samples")
            kind: Kind = "mark" if value >= self.high else "space" if value <= self.low else "unknown"
            if self._kind is None:
                self._kind = kind
            elif kind != self._kind:
                if self._emitted >= MAX_INTERVALS - 1:
                    raise ValueError("too many intervals")
                result.append(self._interval(self._count, True))
                self._emitted += 1
                self._run_start = self._count
                self._kind = kind
            self._count += 1
            if (self._count - self._run_start) * self.period_us > MAX_DURATION_US:
                raise ValueError("interval exceeds maximum duration")
            if self._count * self.period_us > MAX_TOTAL_US:
                raise ValueError("trace exceeds maximum duration")
        return tuple(result)

    def finish(self) -> PulseInterval | None:
        """Return the unclosed final run once, without inventing an edge."""
        if self._closed:
            raise ValueError("trace is closed")
        self._closed = True
        return self._interval(self._count, False) if self._kind is not None else None


def ir_durations(
    durations_us: Iterable[int], *, resolution_us: float = 1.0, incomplete_tail: bool = False
) -> tuple[PulseInterval, ...]:
    """Import signed IR timings in microseconds, without decoding their meaning."""
    if (
        type(resolution_us) not in (int, float)
        or not math.isfinite(resolution_us)
        or resolution_us <= 0
        or resolution_us > MAX_DURATION_US
    ):
        raise ValueError("invalid timing resolution")
    if type(incomplete_tail) is not bool:
        raise ValueError("incomplete_tail must be boolean")
    result: list[PulseInterval] = []
    elapsed = 0
    for duration in durations_us:
        if type(duration) is not int or duration == 0 or abs(duration) > MAX_DURATION_US:
            raise ValueError("IR durations must be nonzero signed microseconds within limit")
        if len(result) >= MAX_INTERVALS or elapsed + abs(duration) > MAX_TOTAL_US:
            raise ValueError("IR trace exceeds limit")
        kind: Kind = "mark" if duration > 0 else "space"
        if result and result[-1].kind == kind:
            raise ValueError("IR durations must alternate mark and space")
        result.append(PulseInterval(kind, float(elapsed), float(abs(duration)), float(resolution_us), True))
        elapsed += abs(duration)
    if incomplete_tail and result:
        last = result[-1]
        result[-1] = PulseInterval(last.kind, last.start_us, last.duration_us, last.uncertainty_us, False)
    return tuple(result)
