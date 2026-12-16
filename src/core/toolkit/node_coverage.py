"""Compare recorded sensor assignments with offline observation windows."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal


def _window(start_s: float, end_s: float) -> None:
    if (type(start_s) not in (int, float) or type(end_s) not in (int, float)
            or not math.isfinite(start_s) or not math.isfinite(end_s)
            or start_s >= end_s):
        raise ValueError("A window needs finite, increasing times")


def _sensor(value: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError("A sensor identity is required")


@dataclass(frozen=True, slots=True)
class ChannelAssignment:
    sensor: str
    role: str
    channel: int
    start_s: float
    end_s: float

    def __post_init__(self) -> None:
        _sensor(self.sensor)
        if type(self.role) is not str or not self.role.strip():
            raise ValueError("A sensor role is required")
        if type(self.channel) is not int or self.channel < 1:
            raise ValueError("A positive channel is required")
        _window(self.start_s, self.end_s)


@dataclass(frozen=True, slots=True)
class ObservationWindow:
    sensor: str
    channel: int
    start_s: float
    end_s: float
    clock_consistent: bool = True

    def __post_init__(self) -> None:
        _sensor(self.sensor)
        if type(self.channel) is not int or self.channel < 1:
            raise ValueError("A positive channel is required")
        _window(self.start_s, self.end_s)
        if type(self.clock_consistent) is not bool:
            raise ValueError("Clock consistency must be boolean")


@dataclass(frozen=True, slots=True)
class ReceiverDowntime:
    sensor: str
    start_s: float
    end_s: float

    def __post_init__(self) -> None:
        _sensor(self.sensor)
        _window(self.start_s, self.end_s)


@dataclass(frozen=True, slots=True)
class CoverageSlice:
    channel: int
    role: str
    start_s: float
    end_s: float
    assigned_sensors: tuple[str, ...]
    observed_sensors: tuple[str, ...]
    state: Literal["covered", "unknown"]
    reason: Literal["observed", "unobserved", "receiver_down", "clock_reset"]


def _spans(start_s: float, end_s: float, left: float, right: float) -> bool:
    return start_s <= left and right <= end_s


def compare_node_coverage(
    assignments: tuple[ChannelAssignment, ...],
    observations: tuple[ObservationWindow, ...],
    downtime: tuple[ReceiverDowntime, ...] = (),
) -> tuple[CoverageSlice, ...]:
    """Return planned slices; missing or unreliable evidence never implies coverage.

    Concurrent sensors on one channel and role contribute to the same slice.
    A receiver outage is the reason only when every assigned sensor is down.
    """
    for rows, kind in ((assignments, ChannelAssignment),
                       (observations, ObservationWindow),
                       (downtime, ReceiverDowntime)):
        if type(rows) is not tuple or any(type(row) is not kind for row in rows):
            raise ValueError("Expected tuples of coverage records")

    groups: dict[tuple[int, str], list[ChannelAssignment]] = {}
    for row in assignments:
        groups.setdefault((row.channel, row.role), []).append(row)

    result: list[CoverageSlice] = []
    for (channel, role), planned in sorted(groups.items()):
        sensors = {row.sensor for row in planned}
        seen = [row for row in observations if row.channel == channel and row.sensor in sensors]
        outages = [row for row in downtime if row.sensor in sensors]
        edges = {edge for row in planned for edge in (row.start_s, row.end_s)}
        for row in (*seen, *outages):
            edges.update((row.start_s, row.end_s))
        ordered = sorted(edges)
        for left, right in zip(ordered, ordered[1:]):
            assigned = tuple(sorted({row.sensor for row in planned
                                     if _spans(row.start_s, row.end_s, left, right)}))
            if not assigned:
                continue
            active = set(assigned)
            down = {row.sensor for row in outages if row.sensor in active
                    and _spans(row.start_s, row.end_s, left, right)}
            reset_sensors = {row.sensor for row in seen if row.sensor in active
                             and not row.clock_consistent
                             and _spans(row.start_s, row.end_s, left, right)}
            observed = tuple(sorted({row.sensor for row in seen if row.sensor in active
                                     and row.sensor not in down and row.sensor not in reset_sensors
                                     and row.clock_consistent
                                     and _spans(row.start_s, row.end_s, left, right)}))
            if observed:
                reason = "observed"
            elif down == active:
                reason = "receiver_down"
            elif reset_sensors:
                reason = "clock_reset"
            else:
                reason = "unobserved"
            result.append(CoverageSlice(channel, role, left, right, assigned, observed,
                                        "covered" if observed else "unknown", reason))
    return tuple(result)
