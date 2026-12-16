"""Compare recorded load and reader loss on one session clock.

Each source identifies one host and reader pair. Times are integer milliseconds.
Overlap means the measurements share a window. It gives no order or cause.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

Metric = Literal["cpu_percent", "queue_depth", "storage_percent"]
_METRICS: tuple[Metric, ...] = ("cpu_percent", "queue_depth", "storage_percent")
MAX_RECORDS = 500_000
MAX_WINDOWS = 100_000


def _is_uint64(value: int) -> bool:
    return type(value) is int and 0 <= value < 2**64


def _check_level(metric: str, value: float) -> None:
    if metric not in _METRICS:
        raise ValueError("Unknown load metric")
    maximum = 2**64 - 1 if metric == "queue_depth" else 100
    if type(value) not in (int, float) or not 0 <= value <= maximum:
        raise ValueError(f"Invalid {metric}")


@dataclass(frozen=True, slots=True)
class Level:
    """A recorded level valid throughout [start_ms, end_ms). Storage is percent used."""

    source: str
    metric: Metric
    start_ms: int
    end_ms: int
    value: float

    def __post_init__(self) -> None:
        if (not _is_uint64(self.start_ms) or not _is_uint64(self.end_ms)
                or self.end_ms <= self.start_ms):
            raise ValueError("Invalid level interval")
        _check_level(self.metric, self.value)
        if self.metric == "queue_depth" and type(self.value) is not int:
            raise ValueError("Queue depth must be an integer")


@dataclass(frozen=True, slots=True)
class LossCount:
    """Cumulative reader losses before at_ms."""

    source: str
    at_ms: int
    total: int

    def __post_init__(self) -> None:
        if not _is_uint64(self.at_ms) or not _is_uint64(self.total):
            raise ValueError("Invalid reader loss counter")


@dataclass(frozen=True, slots=True)
class LoadWindow:
    source: str
    start_ms: int
    end_ms: int
    cpu_percent: float | None
    queue_depth: float | None
    storage_percent: float | None
    reader_loss: int | None
    counter_reset: bool

    @property
    def gaps(self) -> tuple[str, ...]:
        return tuple(name for name in (*_METRICS, "reader_loss") if getattr(self, name) is None)

    def loss_overlap(self, **thresholds: float) -> bool | None:
        """Report positive loss in a window where all requested means meet their thresholds.

        Return None if any requested measurement or the loss delta is unknown.
        """
        if not thresholds:
            raise ValueError("Specify at least one load threshold")
        for metric, threshold in thresholds.items():
            _check_level(metric, threshold)
        if self.reader_loss is None or any(name in thresholds for name in self.gaps):
            return None
        return self.reader_loss > 0 and all(
            getattr(self, name) >= limit for name, limit in thresholds.items()
        )


def _means(levels: list[Level], starts: range) -> Iterator[float | None]:
    levels.sort(key=lambda level: level.start_ms)
    if any(a.end_ms > b.start_ms for a, b in pairwise(levels)):
        raise ValueError("Overlapping levels for the same source and metric")

    index = 0
    for left in starts:
        right = left + starts.step
        covered = 0
        weighted = 0.0
        while index < len(levels) and levels[index].start_ms < right:
            level = levels[index]
            duration = min(right, level.end_ms) - max(left, level.start_ms)
            if duration > 0:
                covered += duration
                weighted += duration * level.value
            if level.end_ms > right:
                break
            index += 1
        yield weighted / starts.step if covered == starts.step else None


def _losses(
    counts: list[LossCount], starts: range, max_gap_ms: int,
) -> Iterator[tuple[int | None, bool]]:
    counts.sort(key=lambda count: count.at_ms)
    if any(a.at_ms == b.at_ms for a, b in pairwise(counts)):
        raise ValueError("Duplicate reader counter timestamp")

    readings = iter(counts)
    current = next(readings, None)
    previous = None
    while current and current.at_ms <= starts.start:
        previous, current = current, next(readings, None)

    for left in starts:
        right = left + starts.step
        baseline = previous
        reset = gap = False
        while current and current.at_ms <= right:
            if previous:
                reset |= current.total < previous.total
                gap |= current.at_ms - previous.at_ms > max_gap_ms
            previous, current = current, next(readings, None)
        delta = None
        if (baseline and baseline.at_ms == left and previous and previous.at_ms == right
                and not reset and not gap):
            delta = previous.total - baseline.total
        yield delta, reset


def align_load(records: Iterable[Level | LossCount], *, start_ms: int, window_ms: int,
               window_count: int, max_counter_gap_ms: int) -> tuple[LoadWindow, ...]:
    """Return full-width windows for every recorded source, including silent windows.

    Level means require full coverage. Omit stale or unavailable spans. Counter
    deltas require both boundary readings and no gap above max_counter_gap_ms.
    A decrease marks the window ending at or containing the new reading as reset.
    The new total can serve as the next baseline.
    """
    sizes = (window_ms, window_count, max_counter_gap_ms)
    if not _is_uint64(start_ms) or any(not _is_uint64(n) or n == 0 for n in sizes):
        raise ValueError("Invalid window or counter cadence")
    end_ms = start_ms + window_count * window_ms
    if window_count > MAX_WINDOWS or not _is_uint64(end_ms):
        raise ValueError("Load window range exceeds limit")
    starts = range(start_ms, end_ms, window_ms)
    sources: set[str] = set()
    levels: dict[tuple[str, Metric], list[Level]] = defaultdict(list)
    counts: dict[str, list[LossCount]] = defaultdict(list)
    for index, record in enumerate(records):
        if index >= MAX_RECORDS:
            raise ValueError("Too many load records")
        if not isinstance(record, (Level, LossCount)):
            raise ValueError("Expected a level or reader counter")
        if type(record.source) is not str or not record.source.strip():
            raise ValueError("Missing load source")
        sources.add(record.source)
        if len(sources) * window_count > MAX_WINDOWS:
            raise ValueError("Too many load windows")
        if isinstance(record, Level):
            levels[record.source, record.metric].append(record)
        else:
            counts[record.source].append(record)

    result = []
    for source in sorted(sources):
        cpu = _means(levels[source, "cpu_percent"], starts)
        queue = _means(levels[source, "queue_depth"], starts)
        storage = _means(levels[source, "storage_percent"], starts)
        losses = _losses(counts[source], starts, max_counter_gap_ms)
        rows = zip(starts, cpu, queue, storage, losses, strict=True)
        for left, usage, depth, used, (delta, reset) in rows:
            result.append(LoadWindow(source, left, left + window_ms,
                                     usage, depth, used, delta, reset))
    return tuple(result)
