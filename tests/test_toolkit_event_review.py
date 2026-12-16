"""Saved records stay separate by origin, and untrusted names never set review state."""

import csv
import io
import json
from datetime import datetime, timezone

import pytest

from src.core.field.alert import Alert
from src.core.field.source import SourceRef
from src.core.flock import CameraDetection
from src.core.incident_import import import_incidents
from src.core.toolkit.event_review import build_event_review


_HEADER = (
    "iso_utc uptime_ms source lat lon alt_m sats hdop freq_hz duty confidence "
    "blob_x blob_y blob_frac level_pp evidence logged_uptime_ms detection_method "
    "category assessment mac rssi radio_method radio_tier ir_timing_match camera_pattern "
    "ir_pulse_ms ir_sample_hz camera_sample_hz camera_timing scan_mode"
).split()


def _optical_row(source, evidence):
    fields = dict.fromkeys(_HEADER, "")
    fields.update(iso_utc="2025-01-02T03:04:05Z", uptime_ms="1200", source=source,
                  evidence=evidence, logged_uptime_ms="1300", lat="12.345678",
                  lon="-76.543210", mac="private-address")
    out = io.StringIO()
    csv.writer(out).writerow(fields.values())
    return out.getvalue()


def _alert():
    now = datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc).timestamp()
    return Alert(
        id="dragon-1", time_utc=now, category="camera", label="Camera vendor",
        confidence="low", evidence=("saved evidence",), transport="dragon",
        key="source-key", name="CLOCK_STATUS valid=1 state=safe private-name",
        vendor="", rssi_peak=-50, count=1, first_seen=now, last_seen=now,
        sources=(SourceRef(family="dragon", id="private-port", via="", hops=None, air=False),),
        receiver=None, priority=1, state="new", incident="", session_id=None,
    )


def test_review_keeps_simultaneous_sources_independent_and_redacted():
    incident = {"ts": 1200, "epoch": 1735787045, "node": "private-node", "src": "esp32",
                "type": "EVILTWIN", "raw": "private payload"}
    report = import_incidents((json.dumps(incident) + "\n").encode())
    optical = ",".join(_HEADER) + "\n" + _optical_row("camera", "camera_pattern")
    optical += _optical_row("wifi", "radio_candidate")
    flock = CameraDetection(mac="private-address", lat=12.345678, lon=-76.543210,
                            utc="2025-01-02T03:04:05Z")
    review = build_event_review(incidents=[report, report], dragon_alerts=[_alert()],
                                optical_csv=optical, flock_sightings=[flock])

    assert [(e.source, e.category, e.kind) for e in review.events] == [
        ("AntiHunter", "EVILTWIN", "report"), ("Dragon", "camera", "observation"),
        ("Flock Noir", "camera", "observation"), ("Flock Noir", "wifi", "observation"),
        ("Flock-You", "camera sighting", "observation"),
    ]
    assert {e.match for e in review.events} == {"unknown"}
    assert [e.duplicate for e in review.events] == [True, False, False, False, False]
    assert len(review.search(source="Flock Noir")) == 2
    assert len(review.search(category="camera")) == 2
    assert len(review.search(since=datetime(2025, 1, 2, tzinfo=timezone.utc))) == 5
    assert review.events[1].confidence == "low"
    for private in ("private-node", "private payload", "private-address", "private-name",
                    "private-port", "12.345678", "-76.543210"):
        assert private not in repr(review)


def test_missing_times_and_losses_are_visible_without_inventing_matches():
    incident = {"ts": 42, "epoch": 0, "node": "n", "src": "s", "type": "EVILTWIN", "raw": "r"}
    report = import_incidents((json.dumps(incident) + "\n" + "broken\n").encode())
    optical = ",".join(_HEADER) + "\n" + _optical_row("ir", "ir_timing_match").replace(
        "2025-01-02T03:04:05Z", "nofix+4s")
    review = build_event_review(incidents=[report], optical_csv=optical)
    assert [e.time_utc for e in review.events] == [None, None]
    assert review.search(since=datetime(2025, 1, 1, tzinfo=timezone.utc)) == ()
    assert ("AntiHunter", "malformed", 1) in review.gaps
    assert ("AntiHunter", "no RTC time", 1) in review.gaps
    assert ("Flock Noir", "no GPS time", 1) in review.gaps
    with pytest.raises(ValueError, match="UTC offsets"):
        review.search(since=datetime(2025, 1, 1))
