"""Saved map evidence with synthetic sources and no live services."""

from dataclasses import replace
from datetime import date
import json

import pytest

from src.core.alerts.evidence_log import EvidenceLog
from src.core.field.alert import Alert
from src.core.flock import CameraDetection
from src.core.flock_osm import cameras_from_overpass
from src.core.geo.place_events import EventSource
from src.core.geo.place_privacy import MapAccess, MapProjection
from src.core.geo.place_record import Handling, Links, Place, Source
from src.core.tail_detect import PersistenceTracker, TailHit


LABEL = "private-example"
DAY = date(2024, 7, 2)
TAGS = {"man_made": "surveillance", "surveillance:type": "ALPR", "operator": LABEL}
NODE = {"type": "node", "id": 71, "version": 3, "tags": TAGS, "lat": 0, "lon": -12}
SIGHTING = CameraDetection(mac="private-key", ssid=LABEL, lat=0, lon=-12, rssi=-51,
                           channel=6, frequency=2437, count=3, utc="120000",
                           first_seen="1970-01-01 00:01:00", last_seen="1970-01-01 00:03:00")
HIT = TailHit("private-key", LABEL, 0.5, 2)


@pytest.fixture
def source():
    return EventSource(scope_key=b"document", ignored=False,
                       source=Source(family="import", stream="records", file="f1",
                                     revision="r1", ordinal=19))


@pytest.fixture
def alert():
    return Alert(id="original-id", time_utc=12.25, category="camera", label=LABEL,
                 confidence="medium", evidence=("private-note",), transport="wifi",
                 key="private-key", name=LABEL, vendor="private-vendor", rssi_peak=-51,
                 count=2, first_seen=10, last_seen=12.25, sources=(),
                 receiver={"lat": 0, "lon": -12}, priority=1, state="silenced",
                 incident="", session_id="private-session")


def test_saved_alert_keeps_receiver_and_grade_without_identity(tmp_path, source, alert):
    log = EvidenceLog(tmp_path / "events.jsonl")
    assert log.append(alert)
    saved, = log.entries()
    source = replace(source, links=Links(session="s1"))
    row = source.alert(saved)
    assert row.category == "camera"
    p = row.place
    assert p.position.role == "receiver"
    assert p.position.geometry.coordinates == (-12, 0)
    assert p.time.observedUtcMs == 12250
    assert p.time.receivedUtcMs is None
    assert p.time.validFromUtcMs == 10000
    assert p.seen == {"kind": "alert", "confidence": 2, "count": 2}
    assert p.links == Links(session="s1")
    assert p.source.ordinal == 19
    assert "private" not in json.dumps(p.to_json())
    assert Place.from_json(p.to_json(), scope_key=b"document") == p
    assert source.alert(alert.to_json()).place == p
    assert replace(source, scope_key=b"other").alert(alert).place.id != p.id
    assert replace(source, source=replace(source.source, ordinal=20)).alert(alert).place.id != p.id
    missing = source.alert(replace(alert, category=LABEL, receiver=None))
    assert missing.category is None
    assert missing.place.position.state == "no_position"


def test_recurrence_keeps_only_existing_windows_and_explicit_interval(source):
    tracker = PersistenceTracker(window_seconds=60, num_windows=4)
    tracker.observe(HIT.device, 65, LABEL)
    tracker.observe(HIT.device, 70, LABEL)
    tracker.observe(HIT.device, 125, LABEL)
    hit, = tracker.tails(185)
    row = source.recurrence(hit, start_ms=0, end_ms=185000)
    assert row.persistence == 0.5
    p = row.place
    assert p.seen == {"kind": "event", "count": 2}
    assert p.position.role == "aggregate"
    assert p.position.state == "no_position" and p.position.geometry is None
    assert p.time.observedUtcMs is None
    assert (p.time.validFromUtcMs, p.time.validToUtcMs) == (0, 185000)
    assert source.recurrence(hit).place.time.basis == "unknown"
    assert "private" not in json.dumps(p.to_json())
    tracker.add_ignore(hit.device)
    assert replace(source, ignored=hit.device in tracker.ignore).recurrence(hit) is None


def test_shared_label_and_point_stay_separate_through_projection(source):
    local = source.local_sighting(SIGHTING)
    public = source.community_camera(NODE, reviewed_revision="r1", snapshot=DAY)
    a, b = local.place, public.place
    assert a.id != b.id and a.event != b.event
    assert a.position.geometry == b.position.geometry
    assert a.position.role == "receiver" and a.position.method == "unverified_strongest"
    assert a.seen == dict(kind="radio", signal=-51, unit="dBm", channel=6,
                          frequencyMHz=2437, count=3)
    assert (a.time.validFromUtcMs, a.time.validToUtcMs) == (60000, 180000)
    assert a.handling.credit is local.snapshot is local.element_id is local.category is None
    assert b.position.role == "reference"
    assert b.seen == {"kind": "reference", "featureVersion": "3"}
    assert public.element_id == 71 and public.snapshot == DAY and public.category == "alpr"
    assert a.time.observedUtcMs is b.time.observedUtcMs is None
    credit = b.handling.credit
    assert "© OpenStreetMap contributors" in credit and "ODbL 1.0" in credit
    assert DAY.isoformat() in credit
    assert LABEL not in json.dumps([a.to_json(), b.to_json()])
    access = MapAccess(user="u", session="s", document="d", revision=1,
                       audience="local", role="operator", local=True)
    assert MapProjection(access, [a, b]).project(access)["count"] == 1
    view = MapProjection(access, [a, b], credits=[credit])
    masked = view.project(access)
    assert masked["credits"] == [credit]
    assert [row["role"] for row in masked["rows"]] == ["receiver", "reference"]
    assert all("geometry" not in row for row in masked["rows"])
    assert view.project(access, "remote")["count"] == 0
    view.reveal(access, confirmed=True)
    assert all(row["geometry"]["coordinates"] == [-12, 0]
               for row in view.project(access, "revealed")["rows"])


def test_time_of_day_cannot_date_a_sighting_or_echo_private_input(source):
    undated = replace(SIGHTING, first_seen="", last_seen="")
    clock = source.local_sighting(undated).place.time
    assert clock.basis == "unknown" and clock.observedUtcMs is None
    with pytest.raises(ValueError) as error:
        source.local_sighting(replace(undated, first_seen=LABEL))
    assert LABEL not in str(error.value)


@pytest.mark.parametrize("tags", [None, {}, {"man_made": "surveillance"},
                                  {"surveillance:type": "ALPR"}, dict(TAGS, disused="yes"),
                                  {**TAGS, "surveillance:type": "unknown"}])
def test_unknown_or_conflicting_tags_leave_reference_unplaced(source, tags):
    row = source.community_camera(dict(NODE, tags=tags), reviewed_revision="r1", snapshot=DAY)
    assert row.category is None
    assert row.place.position.state == "unsupported"
    assert row.place.position.geometry is None
    assert row.place.seen["kind"] == "reference"


def test_unreviewed_or_lossy_camera_input_cannot_supply_public_provenance(source):
    with pytest.raises(ValueError):
        source.community_camera(NODE, reviewed_revision="r0", snapshot=DAY)
    with pytest.raises(ValueError):
        source.community_camera(dict(NODE, version=True), reviewed_revision="r1", snapshot=DAY)
    converted, = cameras_from_overpass({"elements": [NODE]})
    with pytest.raises(ValueError):
        source.local_sighting(converted)
    invalid = source.community_camera(dict(NODE, lat=float("nan")), reviewed_revision="r1",
                                      snapshot=DAY)
    assert invalid.place.position.state == "invalid"
    missing = source.local_sighting(replace(SIGHTING, lon=0, rssi=0)).place
    assert missing.position.state == "no_fix" and missing.seen["signal"] is None


@pytest.mark.parametrize("change, state", [
    (dict(ignored=True), None),
    (dict(stale=True), "stale"),
    (dict(handling=Handling(scope="local", withheld=("geometry",))), "withheld"),
    (dict(handling=Handling(scope="local", withheld=("time",))), None),
])
def test_restrictions_apply_across_sources(source, alert, change, state):
    source = replace(source, **change)
    rows = [source.alert(alert), source.recurrence(HIT), source.local_sighting(SIGHTING),
            source.community_camera(NODE, reviewed_revision="r1", snapshot=DAY)]
    for row in rows:
        if state is None:
            assert row is None
        else:
            assert row.place.position.state == state
            assert row.place.position.geometry is None
            assert row.place.position.role in {"reference", "receiver", "aggregate"}
