"""Offline timeline of saved cellular analysis reports.

Warnings are analyzer observations. They do not establish a cause or identify an actor.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from src.core.rayhunter_monitor import parse_analysis_report, SUPPORTED_REPORT_VERSION


WARNING_CLASSES = ("Low", "Medium", "High")
_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.-]+)?\Z")


@dataclass(frozen=True)
class SavedReport:
    start: datetime
    end: datetime
    daemon_version: str | None
    data: bytes


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("report intervals require timezone-aware dates")
    return value.astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _event_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, TypeError):
        return None


def summarize_reports(reports: Iterable[SavedReport]) -> dict:
    """Return a redacted timeline with half-open coverage intervals and unique warnings.

    A repeated event is identified by its time, analyzer, class and message. The message
    participates only in the in-memory key and is never returned. Distinct observations
    at the same instant remain distinct. Reports lacking usable timestamps cannot
    support a reliable deduplicated count.
    """
    ordered = []
    for report in reports:
        start, end = _utc(report.start), _utc(report.end)
        if start >= end:
            raise ValueError("report interval must have positive duration")
        if not isinstance(report.data, bytes):
            raise ValueError("saved report must be bytes")
        ordered.append((start, end, report))
    ordered.sort(key=lambda item: (item[0], item[1]))

    timeline = []
    seen = set()
    totals = Counter()
    covered_end = None
    for start, end, report in ordered:
        if covered_end is not None and start > covered_end:
            timeline.append({"kind": "gap", "start": _stamp(covered_end),
                             "end": _stamp(start)})
        parsed = parse_analysis_report(report.data)
        supported = parsed["report_version"] == SUPPORTED_REPORT_VERSION
        reasons = set() if parsed["complete"] else set(parsed["coverage"].split(","))
        counts = Counter()
        if supported:
            for event in parsed["events"]:
                level = event["level"]
                if level not in WARNING_CLASSES:
                    continue
                when = _event_time(event["timestamp"])
                if when is None or not start <= when < end:
                    reasons.add("unusable-event-time")
                    continue
                key = (when, event["analyzer"], level, event["message"])
                if key not in seen:
                    seen.add(key)
                    counts[level] += 1
                    totals[level] += 1
        version = report.daemon_version
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            version = None
        timeline.append({"kind": "report", "start": _stamp(start), "end": _stamp(end),
                         "daemon_version": version, "report_version": parsed["report_version"],
                         "coverage": "complete" if not reasons else "incomplete",
                         "coverage_reasons": sorted(reasons),
                         "warning_classes": {level: counts[level] for level in WARNING_CLASSES}})
        covered_end = max(covered_end, end) if covered_end is not None else end
    return {"timeline": timeline,
            "warning_classes": {level: totals[level] for level in WARNING_CLASSES},
            "interpretation": "Analyzer warnings are observations; their cause is unconfirmed."}
