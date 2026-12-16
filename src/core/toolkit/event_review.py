"""Search saved incident reports and detector observations without retaining identifiers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from src.core.field.alert import Alert
from src.core.flock import CameraDetection
from src.core.incident_import import IncidentReport
from src.core.toolkit.noir_events import read_noir_events


@dataclass(frozen=True)
class ReviewEvent:
    source: str
    category: str
    kind: str
    time_utc: datetime | None
    clock: str
    confidence: str
    match: str = "unknown"
    duplicate: bool = False


@dataclass(frozen=True)
class EventReview:
    events: tuple[ReviewEvent, ...]
    gaps: tuple[tuple[str, str, int], ...]

    def search(
        self, *, source: str | None = None, category: str | None = None,
        kind: str | None = None, since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[ReviewEvent, ...]:
        """Time filters omit undated rows; an absent time filter includes them."""
        for bound in (since, until):
            if bound is not None and (not isinstance(bound, datetime) or bound.utcoffset() is None):
                raise ValueError("Time filters need UTC offsets.")
        if since is not None and until is not None and since > until:
            raise ValueError("Start time follows end time.")
        return tuple(event for event in self.events if
                     (source is None or event.source == source)
                     and (category is None or event.category == category)
                     and (kind is None or event.kind == kind)
                     and (since is None or event.time_utc is not None and event.time_utc >= since)
                     and (until is None or event.time_utc is not None and event.time_utc <= until))


def _utc(value: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _flock_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None


def build_event_review(
    *, incidents: Sequence[IncidentReport] = (), dragon_alerts: Sequence[Alert] = (),
    optical_csv: str | bytes | None = None,
    flock_sightings: Sequence[CameraDetection] = (),
) -> EventReview:
    """Index already saved records. A matching time never establishes device identity."""
    rows: list[ReviewEvent] = []
    gaps: Counter[tuple[str, str]] = Counter()
    incident_positions: dict[tuple[str, int], int] = {}
    counted_reports: set[str] = set()

    for report in incidents:
        if not isinstance(report, IncidentReport):
            raise ValueError("Expected imported incident reports.")
        for event in report.events:
            key = report.file_sha256, event.line
            if key in incident_positions:
                index = incident_positions[key]
                rows[index] = replace(rows[index], duplicate=True)
                continue
            incident_positions[key] = len(rows)
            when = _utc(event.epoch) if event.epoch else None
            rows.append(ReviewEvent("AntiHunter", event.category, "report", when,
                                    "claimed RTC" if when else "relative uptime only", "unknown"))
            if when is None:
                gaps[("AntiHunter", "no RTC time")] += 1
        if report.file_sha256 not in counted_reports:
            counted_reports.add(report.file_sha256)
            for name in ("blank", "malformed", "unsupported"):
                gaps[("AntiHunter", name)] += report.counts.get(name, 0)
            if report.truncated:
                gaps[("AntiHunter", "truncated file")] += 1

    for alert in dragon_alerts:
        if not isinstance(alert, Alert) or alert.transport != "dragon":
            raise ValueError("Expected saved Dragon alerts.")
        when = _utc(alert.time_utc)
        rows.append(ReviewEvent("Dragon", alert.category, "observation", when,
                                "host receipt" if when else "unknown", alert.confidence))
        if when is None:
            gaps[("Dragon", "invalid time")] += 1

    if optical_csv is not None:
        parsed = read_noir_events(optical_csv)
        for observation in (*parsed.optical, *parsed.radio):
            when = _flock_time(observation.gps_utc) if observation.gps_utc else None
            rows.append(ReviewEvent("Flock Noir", observation.source, "observation", when,
                                    "GPS log time" if when else "relative uptime only", "unknown"))
            if when is None:
                gaps[("Flock Noir", "no GPS time")] += 1
        gaps[("Flock Noir", "malformed or unsupported row")] += len(parsed.losses)

    for sighting in flock_sightings:
        if not isinstance(sighting, CameraDetection):
            raise ValueError("Expected saved Flock-You sightings.")
        when = _flock_time(sighting.utc)
        rows.append(ReviewEvent("Flock-You", "camera sighting", "observation", when,
                                "host GPS time" if when else "unknown", "unknown"))
        if when is None:
            gaps[("Flock-You", "no UTC time")] += 1

    return EventReview(tuple(rows), tuple((source, reason, count) for (source, reason), count
                                           in sorted(gaps.items()) if count))
