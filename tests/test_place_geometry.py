"""Synthetic local interchange, including the geometry seen by ordinary readers."""

from dataclasses import replace
import hashlib
import json
from xml.etree import ElementTree as ET

import pytest

from src.core.geo import place_geometry as files
from src.core.geo.place_geometry import (
    Feature, Leg, read_geojson, read_gpx, write_geojson, write_gpx,
)
from src.core.geo.place_record import Clock, Geometry, Position


GPX = "http://www.topografix.com/GPX/1/1"
NS = {"": GPX}


def point(lon, lat, role="receiver", **time):
    geometry = Geometry.point(lon=lon, lat=lat)
    position = Position(role=role, state="placed", geometry=geometry, quality="3d",
                        altM=0, datum="msl", hdop=0.7, satellites=7)
    return Feature(position, Clock(**time) if time else Clock(basis="unknown"), "a1", "A & B")


def shape(kind, coordinates, role="reference"):
    return Feature(Position(role=role, state="placed",
                            geometry=Geometry(type=kind, coordinates=coordinates)))


FIRST = Leg((point(179, 10, basis="gps", observedUtcMs=0, segment="a"),
             point(-179, 12, basis="gps", observedUtcMs=1500.25, segment="a")))
SECOND = Leg((point(20, 30, basis="uptime", uptimeMs=9, gapBefore=True,
                    segment="b", clockRun="boot", breakReason="pause"),
              point(21, 31, basis="uptime", uptimeMs=10, segment="b", clockRun="boot")))
WAYPOINT = point(0, 0, role="reported_subject", basis="host", observedUtcMs=1200)
PLAN = Leg((point(1, 2, role="planned"), point(2, 3, role="planned")))
MISSING = Feature(Position(role="receiver", state="no_fix"),
                  Clock(basis="unknown", receivedUtcMs=1000))
AREA = shape("Polygon", [[(0, 0), (5, 0), (5, 5), (0, 5), (0, 0)],
                         [(1, 1), (1, 2), (2, 2), (2, 1), (1, 1)]])


def gpx(body):
    return f'<gpx version="1.1" xmlns="{GPX}" creator="example">{body}</gpx>'.encode()


def collection(geometry, **props):
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": props, "geometry": geometry}]}).encode()


def test_geojson_dateline_companions_hole_null_and_multipart():
    items = (FIRST, SECOND, AREA, WAYPOINT, MISSING, PLAN,
             shape("MultiPolygon", [AREA.position.geometry.coordinates]),
             shape("MultiPoint", [(0, 0), (1, 2)]),
             shape("MultiLineString", [[(0, 0), (0, 1)], [(1, 3), (2, 3)]]))
    result = write_geojson(items)
    review = read_geojson(result.data)
    assert review.items == items
    assert result.losses == review.losses == {}
    assert review.digest == hashlib.sha256(result.data).hexdigest()
    rows = json.loads(result.data)["features"]
    assert rows[0]["geometry"] == {"type": "MultiLineString", "coordinates": [
        [[179, 10], [180, 11]], [[-180, 11], [-179, 12]]]}
    assert rows[3]["geometry"]["coordinates"] == [[20, 30], [21, 31]]
    assert [r["properties"]["sequence"] for r in rows[1:3]] == [0, 1]
    assert all(r["properties"]["segment"] == "a" for r in rows[:3])
    assert rows[2]["properties"]["observedUtcMs"] == 1500.25
    assert len(rows[6]["geometry"]["coordinates"]) == 2
    assert rows[8]["geometry"] is None
    assert rows[8]["properties"]["state"] == "no_fix"


def test_gpx_kinds_times_axes_extensions_and_losses():
    items = (WAYPOINT, PLAN, FIRST, SECOND)
    result = write_gpx((*items, AREA, MISSING))
    assert result.losses == {"areas": 1, "null_geometry": 1}
    root = ET.fromstring(result.data)
    assert [node.tag for node in root] == [f"{{{GPX}}}{t}" for t in ("wpt", "rte", "trk")]
    assert len(root.findall("./rte/rtept", NS)) == 2
    legs = root.findall("./trk/trkseg", NS)
    assert [len(node) for node in legs] == [2, 2]
    assert legs[0][0].attrib == {"lat": "10.0", "lon": "179.0"}
    assert legs[0][1].findtext("time", namespaces=NS) == "1970-01-01T00:00:01.50025Z"
    assert legs[0][0].findtext("ele", namespaces=NS) == "0.0"
    assert legs[0][0].findtext("fix", namespaces=NS) == "3d"
    assert legs[0][0].findtext("hdop", namespaces=NS) == "0.7"
    assert legs[1].findall(".//time", NS) == []
    assert b"A &amp; B" in result.data
    review = read_gpx(result.data)
    assert review.losses == {}
    assert review.items == items
    assert read_geojson(write_geojson(review.items).data).items == items


def test_native_gpx_preserves_boundaries_waypoints_and_declared_offset():
    data = gpx("""
        <wpt lat="0" lon="7"><name>Private label</name></wpt>
        <wpt lat="1" lon="8"/>
        <rte><rtept lat="1" lon="2"><time>2025-01-01T00:00:00Z</time></rtept></rte>
        <trk><trkseg>
          <trkpt lat="2" lon="9"><ele>-1</ele><time>1970-01-01T02:00:01.5+02:00</time></trkpt>
          <trkpt lat="3" lon="10"><time>1970-01-01T02:00:02+02:00</time></trkpt>
        </trkseg><trkseg><trkpt lat="4" lon="11"/></trkseg></trk>""")
    review = read_gpx(data)
    w1, w2, plan, a, b = review.items
    assert review.losses == {"unsupported_fields": 1, "route_times": 1}
    assert isinstance(w1, Feature) and isinstance(w2, Feature)
    assert w1.position.geometry.coordinates == (7, 0)
    assert plan.vertices[0].position.role == "planned"
    assert plan.vertices[0].time.observedUtcMs is None
    assert a.vertices[0].time == Clock(basis="local_offset", observedUtcMs=1500,
                                       offsetMs=7200000, segment="s2")
    assert a.vertices[0].position.datum == "unknown"
    assert b.vertices[0].time.segment != a.vertices[0].time.segment
    assert b.vertices[0].time.observedUtcMs is None
    result = write_gpx(review.items)
    assert b"Private label" not in result.data
    assert read_gpx(result.data).items == review.items


@pytest.mark.parametrize("change", [
    {"gapBefore": True}, {"breakReason": "pause"}, {"clockRun": "new"},
    {"segment": "new"}, {"observedUtcMs": 100}, {"observedUtcMs": None},
    {"basis": "host"},
])
def test_no_line_across_explicit_or_clock_break(change):
    start = FIRST.vertices[1]
    end = replace(start, time=replace(start.time, **change))
    rows = (Leg((start, end)),)
    geo = write_geojson(rows)
    assert [r["geometry"]["type"] for r in json.loads(geo.data)["features"]] == ["Point", "Point"]
    assert read_geojson(geo.data).items == (Leg((start,)), Leg((end,)))
    assert read_gpx(write_gpx(rows).data).items == (Leg((start,)), Leg((end,)))


def test_missing_point_never_bridges_a_track():
    leg = Leg((*FIRST.vertices, MISSING, *FIRST.vertices))
    assert read_geojson(write_geojson([leg]).data).items == (FIRST, MISSING, FIRST)
    result = write_gpx([leg])
    assert result.losses == {"null_geometry": 1}
    assert read_gpx(result.data).items == (FIRST, FIRST)


def test_separate_tracks_keep_their_segments_and_report_grouping_loss():
    track = '<trk><trkseg><trkpt lat="0" lon="0"/></trkseg></trk>'
    review = read_gpx(gpx(track * 2))
    assert review.losses == {"track_boundaries": 1}
    assert len(review.items) == 2
    assert read_gpx(write_gpx(review.items).data).items == review.items


def test_gpx_eastern_dateline_endpoint_round_trips_in_range():
    ends = (point(180, 3), point(-180, 4))
    data = write_gpx(ends).data
    assert [float(w.get("lon")) for w in ET.fromstring(data)] == [-180, -180]
    assert read_gpx(data).items == ends


def test_gap_on_untimed_shape_applies_to_its_start_only():
    line = shape("LineString", [(1, 2), (2, 3), (3, 4)])
    clock = Clock(basis="unknown", gapBefore=True, breakReason="pause")
    result = write_gpx([replace(line, time=clock)])
    assert result.losses == {"expanded_shapes": 1}
    leg, = read_gpx(result.data).items
    assert [v.time.gapBefore for v in leg.vertices] == [True, False, False]
    assert [v.time.breakReason for v in leg.vertices] == ["pause", None, None]


def test_no_synthetic_observations_for_timed_shape_or_incompatible_height():
    line = shape("LineString", [(1, 2), (2, 3)])
    timed = replace(line, time=WAYPOINT.time)
    elevated = replace(WAYPOINT, position=replace(WAYPOINT.position, datum="barometric"))
    result = write_gpx([timed, elevated])
    assert result.losses == {"timed_shapes_without_vertex_clocks": 1}
    assert b"<ele>" not in result.data
    assert read_gpx(result.data).items == (elevated,)


def test_receiver_change_breaks_a_leg_even_with_matching_clocks():
    a, b = FIRST.vertices
    other = replace(b, source_alias="a2")
    item = Leg((a, other))
    assert read_geojson(write_geojson([item]).data).items == (Leg((a,)), Leg((other,)))


def test_plain_line_is_reference_and_planned_parts_are_separate_routes():
    line = {"type": "LineString", "coordinates": [[3, 4], [4, 5]]}
    review = read_geojson(collection(line, kind="drive-trail", name="Private label"))
    assert review.items == (shape("LineString", line["coordinates"]),)
    assert review.losses == {"unknown_properties": 2}
    assert b"Private label" not in write_geojson(review.items).data
    plan = shape("MultiLineString", [line["coordinates"], [[6, 7], [9, 7]]], "planned")
    result = write_gpx([plan])
    assert result.losses == {"expanded_shapes": 1}
    root = ET.fromstring(result.data)
    assert len(root.findall("rte", NS)) == 2
    assert root.findall(".//trkpt", NS) == []


@pytest.mark.parametrize("field,value", [
    ("leg", 9), ("sequence", 0), ("segment", "other"), ("gapBefore", True),
])
def test_reject_misaligned_companions(field, value):
    doc = json.loads(write_geojson([FIRST]).data)
    doc["features"][2]["properties"][field] = value
    with pytest.raises(ValueError):
        read_geojson(json.dumps(doc).encode())


@pytest.mark.parametrize("data", [
    b'<!DOCTYPE gpx [<!ENTITY x SYSTEM "file:///private">]>' + gpx("<metadata>&x;</metadata>"),
    b'<!DOCTYPE gpx [<!ENTITY x "repeat">]>' + gpx("<metadata>&x;</metadata>"),
    b'<?xml-stylesheet href="https://example.invalid"?>' + gpx(""),
    gpx('<wpt lat="1" lon="2"><link href="https://example.invalid"/></wpt>'),
    gpx('<wpt lat="1" lon="2"><desc>&lt;script&gt;</desc></wpt>'),
    gpx('<wpt xmlns="" lat="1" lon="2"/>'),
    gpx('<wpt lat="NaN" lon="1"/>'), gpx('<wpt lat="90.1" lon="2"/>'),
    gpx('<wpt lat="1" lon="2"><ele>inf</ele></wpt>'),
    gpx('<wpt lat="1" lon="2"><time>2026-01-01T01:00:00</time></wpt>'),
    gpx('<wpt lat="1" lon="2"><time>2026-01-01T01:00:00+18:00</time></wpt>'),
    gpx('<wpt lat="1" lon="2"><fix>3d</fix><fix>2d</fix></wpt>'),
    gpx('<wpt lat="1" lon="2"><extensions><unknown/></extensions></wpt>'),
    gpx('<wpt lat="1"/>'), gpx('<wpt lat="1" lon="2">'),
    gpx('<trk>' * 30 + '</trk>' * 30),
    write_gpx([WAYPOINT]).data.replace(b"<fix>3d", b"<fix>2d"),
])
def test_refuse_hostile_or_invalid_gpx(data):
    with pytest.raises(ValueError, match="^Invalid or unsupported GPX$"):
        read_gpx(data)


@pytest.mark.parametrize("data", [
    b'{"type":"FeatureCollection","features":[],"features":[]}',
    b'{"type":"FeatureCollection","features":[],"crs":"EPSG:3857"}',
    collection({"type": "Point", "coordinates": [1, 2], "crs": "UTM"}),
    collection({"type": "Point", "coordinates": [1, 2, 3]}),
    collection({"type": "Point", "coordinates": [True, 2]}),
    collection({"type": "Point", "coordinates": [float("inf"), 2]}),
    collection({"type": "Point", "coordinates": [1, 91]}),
    collection({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [2, 1]]]}),
    collection(None, unknown=float("nan")), collection(None, state="placed"),
    collection(None, credit="https://example.invalid"), collection(None, name="<script>"),
    collection(None, role="planned", observedUtcMs=4, basis="host"),
    collection(None, extra="a" * (files.MAX_FIELD + 1)),
    b'{"extra":' + b"[" * 30 + b"]" * 30 + b',"type":"FeatureCollection","features":[]}',
])
def test_refuse_invalid_geojson_without_echoing_input(data):
    with pytest.raises(ValueError, match="^Invalid or unsupported GeoJSON$"):
        read_geojson(data)


def test_document_bounds_apply_in_both_directions(monkeypatch):
    geo = write_geojson([WAYPOINT, WAYPOINT]).data
    xml = write_gpx([WAYPOINT, WAYPOINT]).data
    for limit in ("MAX_ROWS", "MAX_VERTICES", "MAX_BYTES"):
        with monkeypatch.context() as limits:
            limits.setattr(files, limit, 1)
            for read, write, data in [(read_geojson, write_geojson, geo),
                                      (read_gpx, write_gpx, xml)]:
                with pytest.raises(ValueError):
                    read(data)
                with pytest.raises(ValueError):
                    write([WAYPOINT, WAYPOINT])
