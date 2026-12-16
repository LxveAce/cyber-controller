"""Round trips of private map records from synthetic evidence."""

from dataclasses import FrozenInstanceError, replace
import json
import math

import pytest

from src.core.geo.place_record import Clock, Geometry, Handling, Links, Place, Position, Source
from src.core.toolkit.survey_log import PacketLocator


KEY = b"synthetic-document-one"
LON = -123.12345678912345
LAT = 12.98765432198765
SOURCE = Source(family="board", device="d2", receiver="r1", revision="v3",
                stream="observations", ordinal=17)
POINT = Geometry.point(lat=LAT, lon=LON)
POSITION = Position(role="receiver", state="placed", geometry=POINT, method="earlier",
                    fixUtcMs=17000.125, ageMs=1000, quality="3d", sure=True,
                    accuracyM=12.125, errorBasis="reported", hdop=1.5)


def place(**changes):
    values = dict(
        scope_key=KEY, event="e4", source=SOURCE,
        links=Links(session="s1", run="u1", subject="b3",
                    packet=PacketLocator("c1", 0, 1, 23, None)),
        time=Clock(observedUtcMs=18000.125, receivedUtcMs=18250, basis="gps",
                   offsetMs=0, uncertaintyMs=100, segment="a"),
        position=POSITION,
        seen=dict(kind="wifi", channel=6, frequencyMHz=2437, signal=-67, unit="dBm",
                  estimated=False, count=1),
        handling=Handling(scope="local"),
    )
    return Place(**(values | changes))


def round_trip(original):
    wire = json.loads(json.dumps(original.to_json(), allow_nan=False))
    restored = Place.from_json(wire, scope_key=KEY)
    assert restored == original
    assert restored.to_json() == wire
    return wire


def test_receiver_keeps_original_precision_clocks_and_evidence():
    wire = round_trip(place())
    assert wire["version"] == 1
    assert wire["position"]["geometry"] == {"type": "Point", "coordinates": [LON, LAT]}
    assert wire["position"]["fixUtcMs"] == 17000.125
    assert wire["time"]["observedUtcMs"] == 18000.125
    assert wire["time"]["receivedUtcMs"] == 18250
    assert wire["position"]["accuracyM"] == 12.125
    assert wire["position"]["hdop"] == 1.5
    assert wire["links"]["packet"] == dict(capture="c1", section=0, interface=1,
                                          ordinal=23, offset=None)
    assert KEY.decode() not in json.dumps(wire)


def test_withheld_row_preserves_reason_and_unknowns_without_a_point():
    row = place(position=Position(role="reported_subject", state="withheld"),
                handling=Handling(scope="local", withheld=("geometry", "operator")),
                links=Links(), time=Clock(basis="uptime", uptimeMs=0, clockRun="boot2",
                                          receivedUtcMs=2000))
    wire = round_trip(row)
    assert wire["handling"]["withheld"] == ["geometry", "operator"]
    assert wire["position"]["state"] == "withheld"
    assert wire["position"]["geometry"] is wire["position"]["accuracyM"] is None
    assert wire["time"]["observedUtcMs"] is wire["links"]["packet"] is None
    assert wire["time"]["uptimeMs"] == 0


@pytest.mark.parametrize("kind,coordinates", [
    ("LineString", [[0, 1], [1, 2]]),
    ("MultiLineString", [[[0, 1], [1, 2]], [[6, 7], [7, 8]]]),
    ("MultiPoint", [[0, 1], [1, 2]]),
    ("Polygon", [[[0, 1], [1, 2], [2, 1], [0, 1]]]),
    ("MultiPolygon", [[[[0, 1], [1, 2], [2, 1], [0, 1]]]]),
])
def test_untimed_shapes_keep_parts_and_credit(kind, coordinates):
    shape = Geometry.from_json(dict(type=kind, coordinates=coordinates))
    row = place(position=Position(role="reference", state="placed", geometry=shape),
                source=Source(family="import", file="f1", revision="v1", stream="shapes", ordinal=0),
                time=Clock(basis="unknown"), links=Links(query="q2"),
                seen={"kind": "reference", "featureVersion": "v1"},
                handling=Handling(scope="local", credit="Example survey"))
    wire = round_trip(row)
    assert wire["position"]["geometry"]["coordinates"] == coordinates
    assert wire["time"]["observedUtcMs"] is wire["time"]["receivedUtcMs"] is None
    assert wire["handling"]["credit"] == "Example survey"


def test_report_and_receiver_share_a_packet_but_have_distinct_places():
    receiver = place(seen={"kind": "mesh", "network": "test"})
    report = place(seen={"kind": "mesh", "network": "test", "reportUtcMs": 9000},
                   position=Position(role="reported_subject", state="placed", geometry=POINT),
                   time=Clock(basis="imported_utc", observedUtcMs=9000, receivedUtcMs=18250))
    first, second = map(round_trip, (receiver, report))
    assert first["links"]["packet"] == second["links"]["packet"]
    assert first["event"] == second["event"]
    assert first["id"] != second["id"]
    assert first["time"]["observedUtcMs"] != second["time"]["observedUtcMs"]


def test_identity_tracks_source_row_event_role_and_scope_independently_of_coordinates():
    original = place()
    others = [place(source=replace(SOURCE, **change)) for change in
              (dict(ordinal=18), dict(revision="v4"), dict(stream="track"), dict(device="d3"))]
    others.extend([place(event="e5"), place(scope_key=b"synthetic-document-two"),
                   place(position=replace(POSITION, role="reported_subject"))])
    assert len({row.id for row in [original, *others]}) == len(others) + 1
    assert place().id == original.id
    assert place(position=replace(POSITION, geometry=Geometry.point(lat=0, lon=5))).id == original.id
    with pytest.raises(ValueError):
        Place.from_json(original.to_json(), scope_key=b"another-document")


def test_mutable_input_and_output_cannot_change_the_record():
    wire = place().to_json()
    row = Place.from_json(wire, scope_key=KEY)
    for value in (wire, row.to_json()):
        value["position"]["geometry"]["coordinates"][0] = 5
        value["handling"]["withheld"].append("position")
        value["seen"]["channel"] = 7
        value["links"]["packet"]["ordinal"] = 44
    assert row == place()
    with pytest.raises(FrozenInstanceError):
        row.source.ordinal = 33
    with pytest.raises(TypeError):
        row.seen["channel"] = 9
    with pytest.raises(TypeError):
        row.position.geometry.coordinates[0] = 3


@pytest.mark.parametrize("coords", [
    [LAT, LON], [181, 30], [10, -91], [math.nan, 10], [20, math.inf],
    [False, 1], [1, True], [1, None], ["0", 1], [1], [2, 3, 4], None,
])
def test_invalid_point_is_never_repaired_or_filled_with_zero(coords):
    wire = place().to_json()
    wire["position"]["geometry"]["coordinates"] = coords
    with pytest.raises(ValueError) as error:
        Place.from_json(wire, scope_key=KEY)
    assert str(LON) not in str(error.value)


@pytest.mark.parametrize("family,lat,lon", [
    ("wardrive", 0, 0), ("nmea", 0, 0), ("remote_id", 0, 12), ("remote_id", 12, 0),
])
def test_producer_missing_position_sentinels(family, lat, lon):
    with pytest.raises(ValueError):
        place(source=replace(SOURCE, family=family),
              position=replace(POSITION, geometry=Geometry.point(lat=lat, lon=lon)))


@pytest.mark.parametrize("family,lat,lon", [
    ("wardrive", 10, 0), ("nmea", 0, 10), ("import", 0, 0), ("gpsd", -90, 180),
])
def test_real_zeros_and_boundaries_survive(family, lat, lon):
    row = place(source=replace(SOURCE, family=family),
                position=replace(POSITION, geometry=Geometry.point(lat=lat, lon=lon)))
    assert round_trip(row)["position"]["geometry"]["coordinates"] == [lon, lat]


def test_recorded_trail_checks_each_vertex_for_the_source_sentinel():
    def trail(end):
        shape = Geometry(type="MultiLineString", coordinates=(((1, 2), (0, 3)), ((5, 6), end)))
        return place(source=replace(SOURCE, family="wardrive", stream="trails"),
                     links=Links(contributors=("trail1",)), time=Clock(basis="unknown"),
                     position=Position(role="reference", state="placed", geometry=shape),
                     seen={"kind": "reference"})

    round_trip(trail((2, 0)))
    with pytest.raises(ValueError):
        trail((0, 0))


@pytest.mark.parametrize("kind,coordinates", [
    ("LineString", [[0, 1]]), ("MultiLineString", [[[1, 2], [3, math.nan]]]),
    ("Polygon", [[[0, 1], [1, 2], [2, 1], [3, 4]]]), ("MultiPolygon", [[]]),
    ("Ring", [[1, 1], [2, 3], [2, 4], [1, 1]]), ("MultiPoint", []),
])
def test_invalid_shapes(kind, coordinates):
    with pytest.raises(ValueError):
        Geometry(type=kind, coordinates=coordinates)


def test_geometry_limits_and_evidence():
    with pytest.raises(ValueError):
        Geometry(type="MultiPoint", coordinates=[(1, 2)] * 100_001)
    with pytest.raises(ValueError):
        Geometry(type="Point", coordinates=(1, 2), crs="EPSG:3857")
    line = Geometry(type="LineString", coordinates=((1, 2), (3, 4)))
    with pytest.raises(ValueError):
        place(position=replace(POSITION, geometry=line))


@pytest.mark.parametrize("section,changes", [
    ("source", {"ordinal": False}), ("source", {"revision": ""}),
    ("source", {"file": "folder/input.csv"}), ("source", {"ordinal": 44}),
    ("position", {"role": "cluster"}), ("position", {"state": "withheld"}),
    ("position", {"geometry": None}), ("position", {"accuracyM": math.nan}),
    ("position", {"errorBasis": "estimated", "method": "unknown"}),
    ("position", {"role": "planned"}), ("position", {"ageMs": -1}),
    ("time", {"basis": "uptime"}), ("time", {"basis": "unknown"}),
    ("time", {"basis": "local_offset", "offsetMs": None}),
    ("time", {"observedUtcMs": math.nan}), ("time", {"validFromUtcMs": 3, "validToUtcMs": 2}),
    ("seen", {"kind": "reference"}), ("seen", {"ssid": "private"}),
    ("seen", {"kind": "cluster"}), ("seen", {"signal": math.nan}),
    ("handling", {"withheld": ["geometry"]}),
    ("handling", {"withheld": ["position.geometry.coordinates"]}),
    ("links", {"packet": {"capture": "c1"}}),
    ("links", {"policy": "v1", "contributors": ["a", "a"]}),
])
def test_inconsistent_or_unknown_fields_fail_closed(section, changes):
    wire = place().to_json()
    wire[section].update(changes)
    with pytest.raises(ValueError):
        Place.from_json(wire, scope_key=KEY)


@pytest.mark.parametrize("changes", [{"version": True}, {"version": 2}, {"id": "other"},
                                     {"extra": "private"}])
def test_invalid_envelope(changes):
    with pytest.raises(ValueError):
        Place.from_json(place().to_json() | changes, scope_key=KEY)


@pytest.mark.parametrize("reason", [
    "no_fix", "no_position", "future_fix", "gap", "stale", "untrusted", "poor_accuracy",
    "invalid", "unsupported",
])
def test_rejected_placement_keeps_the_reason_clock_break_and_evidence(reason):
    row = place(position=Position(role="receiver", state=reason),
                links=Links(contributors=("obs1", "fix2"), policy="v1"),
                time=Clock(basis="host", observedUtcMs=3200, offsetMs=-100, segment="leg2",
                           clockRun="run3", gapBefore=True, breakReason="pause"))
    wire = round_trip(row)
    assert wire["position"]["state"] == reason
    assert wire["position"]["geometry"] is None
    assert wire["time"]["offsetMs"] == -100
    assert wire["links"]["contributors"] == ["obs1", "fix2"]
