"""Offline continuity measurements for saved air reception records."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable

from src.core.field.aircraft import Aircraft
from src.core.remote_id import RemoteIdDetection
from src.core.toolkit.air_frames import AirFrame


def _time(value: float | None, name: str) -> None:
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
        raise ValueError(f"Invalid {name}")


@dataclass(frozen=True, slots=True)
class AirObservation:
    kind: str
    source: str
    session: str
    receiver_s: float
    report_s: float | None
    status: str
    position_quality: str
    clock_quality: str = "unknown"

    def __post_init__(self) -> None:
        if self.kind not in ("aircraft", "remote_id"):
            raise ValueError("Invalid kind")
        if type(self.source) is not str or not self.source or type(self.session) is not str or not self.session:
            raise ValueError("Invalid source or session")
        if self.receiver_s is None:
            raise ValueError("Invalid receiver time")
        _time(self.receiver_s, "receiver time")
        _time(self.report_s, "report time")
        if self.status not in ("valid", "corrupt", "clipped", "restart"):
            raise ValueError("Invalid status")
        if self.position_quality not in ("reported", "aged", "missing", "unresolved"):
            raise ValueError("Invalid position quality")
        if self.clock_quality not in ("anchored", "wrapped", "out_of_order", "unknown"):
            raise ValueError("Invalid clock quality")


def from_air_frame(frame: AirFrame, *, source: str, session: str,
                   receiver_s: float | None = None) -> AirObservation:
    """Use the frame stamp as receiver time unless a saved receipt stamp exists."""
    stamp = frame.timestamp_utc if receiver_s is None else receiver_s
    if stamp is None:
        raise ValueError("A saved receiver time is required for an unstamped frame")
    return AirObservation("aircraft", source, session, stamp, None, frame.status,
                          "unresolved" if frame.status == "valid" else "missing",
                          frame.clock_quality)


def from_aircraft(aircraft: Aircraft, *, source: str, session: str,
                  receiver_s: float) -> AirObservation:
    """Use saved report time and retain whether its position is current."""
    position = "missing"
    if aircraft.position_valid and aircraft.pos_time is not None:
        position = "aged" if aircraft.pos_time < aircraft.last_seen else "reported"
    return AirObservation("aircraft", source, session, receiver_s,
                          aircraft.last_seen, "valid", position)


def from_remote_id(detection: RemoteIdDetection, *, source: str, session: str,
                   receiver_s: float, report_s: float | None = None) -> AirObservation:
    """Count an existing detection without retaining its identifiers or coordinates."""
    return AirObservation("remote_id", source, session, receiver_s, report_s,
                          "valid", "reported" if detection.has_drone_location else "missing")


@dataclass(frozen=True, slots=True)
class ContinuityWindow:
    kind: str
    source: str
    session: str
    start_s: float
    end_s: float
    gap_before_s: float
    gap_reason: str | None
    observations: int
    broken_frames: int
    clock_conflicts: int
    positions_reported: int
    positions_aged: int
    positions_missing: int
    positions_unresolved: int


def measure_continuity(observations: Iterable[AirObservation], *, max_gap_s: float,
                       max_report_lag_s: float) -> tuple[ContinuityWindow, ...]:
    """Split source timelines at restarts and receiver gaps; never infer positions.

    Saved record order is retained within each source. Report time only contributes
    a clock-quality count. A gap after a broken frame is attributed to that frame;
    otherwise it remains unexplained silence. Sessions never bridge one another.
    """
    _time(max_gap_s, "gap limit")
    _time(max_report_lag_s, "report lag limit")
    if max_gap_s is None or max_report_lag_s is None or max_gap_s <= 0 or max_report_lag_s < 0:
        raise ValueError("Invalid limits")
    streams: dict[tuple[str, str, str], list[AirObservation]] = {}
    for item in observations:
        if not isinstance(item, AirObservation):
            raise ValueError("Invalid observation")
        streams.setdefault((item.kind, item.source, item.session), []).append(item)

    result = []
    for key, stream in sorted(streams.items()):
        current: list[AirObservation] = []
        gap_s = 0.0
        reason: str | None = None
        previous_report: float | None = None

        def finish() -> None:
            if not current:
                return
            conflicts = 0
            prior: float | None = None
            for observation in current:
                report = observation.report_s
                if (observation.clock_quality == "out_of_order" or
                    report is not None and
                    (report > observation.receiver_s or
                     observation.receiver_s - report > max_report_lag_s or
                     prior is not None and report < prior)):
                    conflicts += 1
                if report is not None:
                    prior = report
            result.append(ContinuityWindow(
                *key, current[0].receiver_s, current[-1].receiver_s,
                gap_s, reason, len(current),
                sum(item.status in ("corrupt", "clipped") for item in current),
                conflicts,
                sum(item.position_quality == "reported" for item in current),
                sum(item.position_quality == "aged" for item in current),
                sum(item.position_quality == "missing" for item in current),
                sum(item.position_quality == "unresolved" for item in current),
            ))

        for item in stream:
            if item.status == "restart":
                finish()
                current = []
                gap_s = 0.0
                reason = "source_restart"
                previous_report = None
                continue
            delta = item.receiver_s - current[-1].receiver_s if current else 0.0
            if current and (delta < 0 or delta > max_gap_s):
                previous = current[-1]
                finish()
                current = []
                gap_s = max(0.0, delta)
                reason = ("clock_conflict" if delta < 0 else
                          "broken_frame" if previous.status in ("corrupt", "clipped")
                          else "clock_conflict" if previous_report is not None and
                          (previous_report > previous.receiver_s or
                           previous.receiver_s - previous_report > max_report_lag_s)
                          else "silence")
            current.append(item)
            previous_report = item.report_s
        finish()
    return tuple(result)
