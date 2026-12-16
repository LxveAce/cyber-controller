import json
from dataclasses import replace

import pytest

from src.core.aircraft.captures import TRACK_HEADER, _track_line
from src.core.aircraft.tracker import AircraftTracker
from src.core.field.aircraft import AircraftPoint
from src.core.geo.place_air import AirSource
from src.core.geo.place_record import Handling, Links, Place, Source
from src.core.remote_id import RemoteIdDetection, parse_mesh_line

KEY = b"synthetic-document"
SOURCE = Source(family="external", revision="r1", stream="route", ordinal=17)
AIR = AirSource(scope_key=KEY, source=SOURCE, links=Links(session="s1", subject="p1"))
FILE = AirSource(scope_key=KEY, source=replace(SOURCE, family="import", file="f1",
                                              stream="track", ordinal=0))
POINT = AircraftPoint(100, 0, 179.75, 1000, 90, 0, None, None, None, None, False)
REPORT = dict(hex="ab12cd", flight="PRIVATE", lat=20, lon=-30, alt_baro=900,
              gs=0, track=350, seen=1, seen_pos=10)


def test_tracker_route_wraps_without_altering_recorded_longitudes():
    tracker = AircraftTracker()
    for stamp, lon in [(100, 179.75), (101, -179.75), (162, 179), (163, -179)]:
        tracker.update(dict(REPORT, lon=lon, seen=0, seen_pos=0), now=stamp)
    points = tracker.route("AB12CD")
    rows = list(AIR.route(p.to_json() for p in points))
    assert [r.longitude_step for r in rows] == [None, 0.5, None, 2]
    assert [r.place.position.geometry.coordinates for r in rows] == [(p.lon, p.lat) for p in points]
    a, b, c, d = (r.place for r in rows)
    assert a.time.segment == b.time.segment != c.time.segment == d.time.segment
    assert c.time.gapBefore and c.time.breakReason == "recorded"
    assert a.time.observedUtcMs == a.position.fixUtcMs == 100000
    assert a.time.receivedUtcMs is None
    assert a.position.role == "reported_subject"
    assert a.seen["snapshotOnly"] is False
    assert a.links == AIR.links and a.source == SOURCE
    assert Place.from_json(a.to_json(), scope_key=KEY) == a


def test_recorded_short_break_invalid_point_and_reversal_split_before_sorting():
    rows = list(AIR.route([POINT, replace(POINT, time_utc=101, gap_before=True),
                           replace(POINT, time_utc=102, lat=91), replace(POINT, time_utc=103),
                           replace(POINT, time_utc=99)]))
    assert rows[1].place.time.gapBefore
    assert rows[2].place.position.state == "invalid"
    assert rows[2].place.position.geometry is rows[2].place.time.segment is None
    assert rows[3].place.time.breakReason == "missing_span"
    assert rows[4].place.time.breakReason == "clock_reversal"
    assert len({r.place.time.segment for r in rows}) == 5
    assert all(r.longitude_step is None for r in rows)


def test_saved_csv_preserves_original_lines_and_splits_each_aircraft_independently():
    data = TRACK_HEADER.encode() + b"".join(
        _track_line(address, "PRIVATE, NAME", replace(POINT, time_utc=stamp), 0)
        for address, stamp in [("AB12CD", 100.125), ("EF3456", 150), ("ab12cd", 160.125),
                               ("EF3456", 211), ("AB12CD", 155)]
    )
    rows = list(FILE.capture("track", data))
    a, b, c, d, e = (r.place for r in rows)
    assert [r.place.source.ordinal for r in rows] == [2, 3, 4, 5, 6]
    assert a.source.file == "f1" and a.time.observedUtcMs == 100125
    assert a.links.subject == c.links.subject != b.links.subject == d.links.subject
    assert a.time.segment == c.time.segment != b.time.segment
    assert d.time.breakReason == "silence" and e.time.breakReason == "clock_reversal"
    assert rows[0].altitude_ft == 1000
    assert a.position.altM == pytest.approx(304.8)
    assert a.position.datum == "unknown"
    assert a.seen["speedMps"] == pytest.approx(46.3)
    assert a.seen["course"] == 0
    assert rows[0].message_age_ms is None
    wire = json.dumps(a.to_json()).lower()
    assert "private" not in wire and "ab12cd" not in wire
    other = next(replace(FILE, scope_key=b"other").capture("track", data))
    assert other.place.links.subject != a.links.subject and other.place.id != a.id


def test_saved_csv_missing_clock_and_invalid_position_do_not_bridge_points():
    good = _track_line("AB12CD", "", POINT, 0)
    bad_lon = good.replace(b"179.750000", b"inf")
    data = (TRACK_HEADER.encode() + good + b",AB12CD,,0,1,,,,,\n\n" + bad_lon
            + _track_line("AB12CD", "", replace(POINT, time_utc=102), 0))
    first, missing, bad, last = FILE.capture("track", data)
    assert missing.place.time.basis == "unknown" and missing.place.time.observedUtcMs is None
    assert missing.place.position.state == "unsupported"
    assert bad.place.position.state == "invalid" and bad.place.source.ordinal == 5
    assert last.place.time.gapBefore and first.place.time.segment != last.place.time.segment
    assert last.place.source.ordinal == 6


def test_avr_has_no_implicit_fix_or_frame_link():
    row, = FILE.capture("avr", b"@000000000001ABC01234567890;\n")
    assert row.place.position.state == "unsupported"
    assert row.place.position.geometry is row.place.time.segment is row.place.links.packet is None
    assert row.place.seen["snapshotOnly"]
    with pytest.raises(ValueError, match="header"):
        list(FILE.capture("track", b"*ABC01234567890;\n"))


def test_drive_extrema_and_last_position_are_independent_even_when_coincident():
    tracker = AircraftTracker(drive=True)
    plane = tracker.update(REPORT, now=200, source="readsb")
    plane = replace(plane, furthest=POINT)
    rows = list(AIR.drive(plane.to_json(), now_s=201))
    assert [r.place.position.method for r in rows] == ["closest", "furthest", "latest"]
    assert len({r.place.id for r in rows}) == 3
    for row in rows:
        assert row.place.seen["snapshotOnly"] and row.place.time.segment is None
        assert row.longitude_step is None and row.report_source == "readsb"
        assert row.place.source.ordinal == 17
    assert rows[0].place.position.datum == "unknown"
    assert rows[1].place.position.geometry.coordinates == (179.75, 0)
    assert rows[2].place.position.datum == "barometric"
    assert rows[2].message_age_ms == 2000 and rows[2].position_age_ms == 11000
    imported = list(AIR.drive(replace(plane, source="import")))
    assert [r.place.position.method for r in imported] == ["closest", "furthest"]


def test_dated_snapshot_distinguishes_old_fix_from_recent_message():
    doc = dict(now=1000.25, aircraft=[dict(REPORT, seen_pos=61), REPORT])
    old, fresh = FILE.dump1090(doc)
    assert old.message_age_ms == 1000 and old.position_age_ms == 61000
    assert old.place.time.receivedUtcMs == 999250
    assert old.place.time.observedUtcMs == old.place.position.fixUtcMs == 939250
    assert old.place.position.state == "stale" and old.place.position.geometry is None
    assert fresh.place.position.state == "placed"
    assert fresh.place.position.datum == "barometric" and fresh.altitude_ft == 900
    assert fresh.place.seen["speedMps"] == 0 and fresh.place.seen["course"] == 350
    assert fresh.place.time.segment is old.place.time.segment is None
    assert fresh.place.seen["snapshotOnly"] and fresh.report_source == "dump1090"
    assert fresh.place.links.subject == old.place.links.subject
    assert fresh.place.id != old.place.id
    assert "PRIVATE" not in json.dumps(fresh.place.to_json())


def test_geometric_altitude_and_no_inferred_heading_or_message_time():
    item = dict(hex="abcdef", lat=1, lon=0, alt_geom=-50, mag_heading=90, seen_pos=0)
    row, = FILE.dump1090(dict(now=200, aircraft=[item]))
    assert row.place.position.datum == "ellipsoid"
    assert row.place.position.altM == pytest.approx(-15.24)
    assert row.place.seen.get("course") is None
    assert row.message_age_ms is None and row.position_age_ms == 0


def test_snapshot_keeps_array_offsets_after_missing_or_malformed_reports():
    valid = dict(REPORT, seen_pos=60)
    bad, missing, placed = FILE.dump1090(dict(now=200, aircraft=[None, dict(hex="ab12cd"), valid]))
    assert bad.place.position.state == "invalid" and bad.place.links.subject is None
    assert missing.place.position.state == "no_position"
    assert placed.place.source.ordinal == 2 and placed.place.position.state == "placed"
    assert placed.position_age_ms == 60000


@pytest.mark.parametrize("lat,lon", [(91, 10), (False, 0), (None, 30), (5, -181),
                                     (1, float("nan")), (float("inf"), 2)])
def test_bad_coordinate_pairs_are_never_wrapped_or_repaired(lat, lon):
    row, = FILE.dump1090(dict(now=200, aircraft=[dict(REPORT, lat=lat, lon=lon)]))
    assert row.place.position.state == "invalid"
    assert row.place.position.geometry is None


@pytest.mark.parametrize("now,age", [(None, 1), (True, 1), (200, None), (200, -1), (200, 201)])
def test_position_needs_its_own_justified_clock(now, age):
    row, = FILE.dump1090(dict(now=now, aircraft=[dict(REPORT, seen_pos=age)]))
    assert row.place.time.basis == "unknown" and row.place.time.observedUtcMs is None
    assert row.place.position.state == "unsupported" and row.place.position.geometry is None


def test_drone_has_its_own_report_time_and_only_pilot_presence_survives():
    detection = RemoteIdDetection("private-mac", "private-id", -30, 8, 9, 120, 34.567, 45.678)
    row = AIR.remote_id(detection, report_s=10, received_s=14)
    place = row.place
    assert place.source.family == "remote_id" and place.position.role == "reported_subject"
    assert place.position.geometry.coordinates == (9, 8)
    assert place.position.altM == 120 and place.position.datum == "msl"
    assert place.time.observedUtcMs == 10000 and place.time.receivedUtcMs == 14000
    assert row.position_age_ms == 4000
    assert row.pilot_location_present and "pilot" in place.handling.withheld
    wire = json.dumps(place.to_json()) + repr(row)
    assert all(value not in wire for value in ("34.567", "45.678", "private-mac", "private-id"))
    missing = AIR.remote_id(replace(detection, drone_long=0), report_s=10)
    assert missing.place.position.state == "no_position" and missing.place.position.geometry is None
    pilot = AIR.remote_id(parse_mesh_line("Pilot: local?q=34.567,45.678"), received_s=14)
    assert pilot.pilot_location_present and pilot.place.position.geometry is None
    assert pilot.place.time.observedUtcMs is None


def test_upstream_withholding_applies_to_altitude_and_derived_values():
    private = replace(AIR, handling=Handling(scope="local", withheld=("position",)))
    row, = private.route([POINT])
    assert row.place.position.state == "withheld"
    assert row.place.position.geometry is row.place.position.altM is row.altitude_ft is None
    assert row.place.seen.get("altM") is None
