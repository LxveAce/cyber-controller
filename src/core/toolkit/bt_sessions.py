"""Offline controller timelines from capture-local Bluetooth observations."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from src.core.toolkit.hci_reader import HciEvent


MAX_EVENTS = 100_000


@dataclass(frozen=True)
class BtObservation:
    event: HciEvent
    rssi_dbm: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.event, HciEvent):
            raise ValueError("An HCI event is required")
        if self.rssi_dbm is not None and (type(self.rssi_dbm) is not int or
                                          not -127 <= self.rssi_dbm <= 20):
            raise ValueError("Invalid observed RSSI")


@dataclass(frozen=True)
class ControllerTrace:
    controller: str
    session: str
    observations: tuple[BtObservation, ...]

    def __post_init__(self) -> None:
        if type(self.controller) is not str or not self.controller or type(self.session) is not str or not self.session or type(self.observations) is not tuple:
            raise ValueError("A controller, session, and observations are required")
        if len(self.observations) > MAX_EVENTS:
            raise ValueError("Too many observations")
        previous_time = None
        previous_drops = None
        for observation in self.observations:
            if not isinstance(observation, BtObservation) or observation.event.source != self.session:
                raise ValueError("Observation belongs to another session")
            event = observation.event
            if previous_time is not None and event.timestamp_ns < previous_time:
                raise ValueError("Events must be in capture order")
            if event.drop_count < 0 or (previous_drops is not None and event.drop_count < previous_drops):
                raise ValueError("Drop counts must be cumulative")
            previous_time, previous_drops = event.timestamp_ns, event.drop_count


@dataclass(frozen=True)
class SessionInterval:
    session: str
    alias: str
    start_ns: int
    end_ns: int
    event_count: int
    rssi_min_dbm: int | None
    rssi_max_dbm: int | None


@dataclass(frozen=True)
class CaptureGap:
    session: str
    start_ns: int
    end_ns: int
    missing_records: int
    reason: str


@dataclass(frozen=True)
class ControllerTimeline:
    controller: str
    intervals: tuple[SessionInterval, ...]
    gaps: tuple[CaptureGap, ...]
    event_counts: dict[str, int]
    rssi_min_dbm: int | None
    rssi_max_dbm: int | None


class BtSessions:
    """Summarize traces without equating aliases between capture sessions."""

    @staticmethod
    def summarize(traces: tuple[ControllerTrace, ...], *, gap_ns: int = 5_000_000_000
                  ) -> tuple[ControllerTimeline, ...]:
        if type(traces) is not tuple or type(gap_ns) is not int or gap_ns < 1:
            raise ValueError("Invalid traces or gap threshold")
        seen_sessions: set[str] = set()
        groups: dict[str, list[ControllerTrace]] = {}
        for trace in traces:
            if not isinstance(trace, ControllerTrace) or trace.session in seen_sessions:
                raise ValueError("Sessions must be unique")
            seen_sessions.add(trace.session)
            groups.setdefault(trace.controller, []).append(trace)

        timelines = []
        for controller, group in groups.items():
            intervals: list[SessionInterval] = []
            gaps: list[CaptureGap] = []
            counts: Counter[str] = Counter()
            signals: list[int] = []
            for trace in group:
                active: dict[str, list[int | None]] = {}

                def close() -> None:
                    for alias, row in active.items():
                        intervals.append(SessionInterval(trace.session, alias, row[0], row[1],
                                                         row[2], row[3], row[4]))
                    active.clear()

                previous: HciEvent | None = None
                for observation in trace.observations:
                    event = observation.event
                    if previous is None and event.drop_count:
                        gaps.append(CaptureGap(trace.session, event.timestamp_ns,
                                               event.timestamp_ns, event.drop_count, "dropped"))
                    elif previous is not None:
                        missing = event.drop_count - previous.drop_count
                        delayed = event.timestamp_ns - previous.timestamp_ns > gap_ns
                        if missing or delayed:
                            close()
                            gaps.append(CaptureGap(trace.session, previous.timestamp_ns,
                                                   event.timestamp_ns, missing,
                                                   "dropped" if missing else "unobserved"))
                    counts[event.kind] += 1
                    if observation.rssi_dbm is not None:
                        signals.append(observation.rssi_dbm)
                    if event.alias is not None:
                        row = active.get(event.alias)
                        if row is None:
                            row = [event.timestamp_ns, event.timestamp_ns, 0, None, None]
                            active[event.alias] = row
                        row[1] = event.timestamp_ns
                        row[2] += 1
                        if observation.rssi_dbm is not None:
                            row[3] = min(row[3], observation.rssi_dbm) if row[3] is not None else observation.rssi_dbm
                            row[4] = max(row[4], observation.rssi_dbm) if row[4] is not None else observation.rssi_dbm
                    previous = event
                close()
            timelines.append(ControllerTimeline(controller, tuple(intervals), tuple(gaps),
                                                dict(counts), min(signals) if signals else None,
                                                max(signals) if signals else None))
        return tuple(timelines)
