import json
from datetime import datetime, timezone

import pytest

from src.core.toolkit.cell_review import SavedReport, summarize_reports


def instant(minute):
    return datetime(2026, 1, 1, 0, minute, tzinfo=timezone.utc)


def report(start, end, revision, rows, version="0.12.0"):
    metadata = {"report_version": revision, "analyzers": [{"name": "cell", "version": 1}]}
    data = "\n".join(json.dumps(item) for item in [metadata, *rows]).encode()
    return SavedReport(instant(start), instant(end), version, data)


def warning(minute, level="Low", message="provider warning", subscriber="private"):
    return {"packet_timestamp": instant(minute).isoformat(), "subscriber": subscriber,
            "events": [{"event_type": level, "message": message}]}


def test_overlaps_gaps_revision_and_redaction():
    same = warning(4)
    result = summarize_reports([
        report(3, 8, 2, [same, warning(6, "High")]),
        report(0, 5, 2, [warning(1, "Medium"), same]),
        report(10, 12, 99, [warning(11, "High")]),
    ])
    timeline = result["timeline"]
    assert [item["kind"] for item in timeline] == ["report", "report", "gap", "report"]
    assert timeline[2] == {"kind": "gap", "start": instant(8).isoformat().replace("+00:00", "Z"),
                           "end": instant(10).isoformat().replace("+00:00", "Z")}
    assert result["warning_classes"] == {"Low": 1, "Medium": 1, "High": 1}
    assert timeline[1]["warning_classes"] == {"Low": 0, "Medium": 0, "High": 1}
    assert timeline[3]["coverage_reasons"] == ["unsupported-report-version"]
    assert timeline[3]["warning_classes"] == {"Low": 0, "Medium": 0, "High": 0}
    output = json.dumps(result)
    assert "private" not in output and "provider warning" not in output
    assert "interception" not in output.lower()


def test_unknown_time_does_not_create_a_count():
    result = summarize_reports([report(0, 5, 2, [{"events": [{"event_type": "High"}]}])])
    assert result["warning_classes"]["High"] == 0
    assert result["timeline"][0]["coverage_reasons"] == ["unusable-event-time"]


def test_intervals_must_be_valid():
    with pytest.raises(ValueError, match="positive duration"):
        summarize_reports([report(2, 2, 2, [])])
