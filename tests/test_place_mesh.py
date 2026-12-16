"""Synthetic mesh snapshots and their private map records."""

from dataclasses import replace
import json

import pytest

from src.core.field.mesh import MeshPeer, MeshPoint
from src.core.geo.place_mesh import mesh_rows
from src.core.geo.place_record import Handling, Links, Place, Source
from src.core.toolkit.survey_log import PacketLocator


KEY = b"synthetic-map"
SOURCE = Source(family="drive", revision="v2", stream="mesh_nodes", ordinal=7,
                receiver="r1", via="gateway1")
LINKS = Links(session="s1", subject="alias1")
FRAME = PacketLocator("c1", 1, 3, 8, 456)
POINT = MeshPoint(-91, 5.25, 2, 0, -121.125, 4.5, 13.25)
PEER = MeshPeer.from_json(dict(
    network="meshtastic", node_id="ab12cd34", public_key="c" * 64,
    name="Private name", short_name="Priv", role="Private role",
    first_seen=10, last_seen=77, heard=4, best=POINT.to_json(),
    reported=dict(lat=12.25, lon=0, time=10.125), origin="air", via_mqtt=False,
))


def rows(peer=PEER, *, withheld=(), **changes):
    options = dict(scope_key=KEY, source=SOURCE, event="e7", links=LINKS,
                   handling=Handling(scope="local", withheld=withheld))
    return mesh_rows(peer, **(options | changes))


def test_linked_report_and_receiver_keep_independent_places_and_times():
    node, receiver = rows(packets={"reported": FRAME, "best": FRAME},
                          report_received_utc_ms=13250)
    report, sample = node.place, receiver.place
    assert report.event == sample.event == "e7"
    assert report.id != sample.id
    assert report.links == sample.links == replace(LINKS, packet=FRAME)
    assert report.position.role == "reported_subject"
    assert report.position.geometry.coordinates == (0, 12.25)
    assert report.time.observedUtcMs == report.position.fixUtcMs == 10125
    assert report.time.receivedUtcMs == sample.time.observedUtcMs == 13250
    assert report.position.ageMs == 3125
    assert node.report_age_ms(20000) == 9875
    assert node.report_age_ms(10125) == 0
    assert node.report_age_ms(10000) is None
    assert sample.position.role == "receiver"
    assert sample.position.geometry.coordinates == (-121.125, 0)
    assert sample.position.accuracyM == 4.5
    assert sample.position.fixUtcMs is None
    assert receiver.report_age_ms(20000) is None
    assert (receiver.hops, receiver.rssi_dbm, receiver.snr_db) == (2, -91, 5.25)
    assert node.hops is None
    for place in report, sample:
        wire = json.dumps(place.to_json(), allow_nan=False)
        assert Place.from_json(json.loads(wire), scope_key=KEY) == place
        for private in (PEER.node_id, PEER.name, PEER.short_name, PEER.role, PEER.public_key):
            assert private not in wire


def test_snapshot_extrema_keep_their_own_identity_even_for_the_same_fix():
    peer = replace(PEER, closest=POINT, furthest=replace(POINT, time_utc=25))
    node, best, closest, furthest = rows(peer, packets={"closest": FRAME})
    samples = best, closest, furthest
    assert [r.place.position.method for r in samples] == ["best", "closest", "furthest"]
    assert [r.place.time.observedUtcMs for r in samples] == [13250, 13250, 25000]
    assert [r.place.links.packet for r in samples] == [None, FRAME, None]
    assert len({r.place.id for r in samples}) == 3
    assert closest.place.id == rows(replace(peer, best=None))[1].place.id
    assert node.place.id != rows(peer, scope_key=b"another-map")[0].place.id
    assert node.place.id != rows(peer, source=replace(SOURCE, revision="v3"))[0].place.id
    assert node.place.links.packet is None
    assert node.place.time.receivedUtcMs is None
    assert node.place.position.ageMs is None
    assert node.place.seen["precisionBits"] is None


def test_rounded_forwarded_report_retains_only_the_supplied_precision():
    peer = replace(PEER, origin="companion", via_mqtt=True, best=None)
    node, = rows(peer, precision_bits=14)
    assert node.origin == "companion"
    assert node.place.seen == dict(kind="mesh", network="meshtastic", mqtt=True,
                                   precisionBits=14, reportUtcMs=10125)
    assert node.place.position.geometry.coordinates == (0, 12.25)
    assert node.place.position.errorBasis == "precision_cell"
    assert node.place.position.accuracyM is None
    assert node.place.links.packet is None


def test_receiver_is_never_a_missing_node_position():
    peer = replace(PEER, network="meshcore", node_id="12ab" * 4, origin="import",
                   reported=None)
    node, receiver = rows(peer)
    assert node.place.position.state == "no_position"
    assert node.place.position.geometry is None
    assert node.place.time.observedUtcMs is node.report_age_ms(90000) is None
    assert receiver.place.position.state == "placed"
    assert receiver.place.time.basis == "imported_utc"
    assert receiver.place.seen["network"] == node.place.seen["network"] == "meshcore"
    assert receiver.place.seen["mqtt"] is False
    assert receiver.place.links.packet is None


@pytest.mark.parametrize("field", [
    "position", "coordinates", "lat", "position.geometry.coordinates",
])
def test_coordinate_free_rows_survive_without_geometry_or_precision(field):
    node, receiver = rows(withheld=(field,), precision_bits=17)
    for row in node, receiver:
        assert row.place.position.state == "withheld"
        assert row.place.position.geometry is row.place.position.accuracyM is None
        assert row.place.handling.withheld == (field,)
        wire = json.dumps(row.place.to_json())
        assert "12.25" not in wire and "-121.125" not in wire
    assert node.place.seen["precisionBits"] is node.place.seen["reportUtcMs"] is None


def test_withheld_node_and_frame_do_not_suppress_an_authorized_receiver():
    node, receiver = rows(withheld=("reported", "links.packet"), packets={"best": FRAME})
    assert node.place.position.state == "withheld"
    assert node.place.position.geometry is None
    assert receiver.place.position.state == "placed"
    assert receiver.place.links.packet is None


def test_withheld_precision_and_accuracy_are_absent_from_placed_rows():
    node, receiver = rows(precision_bits=15, withheld=("seen.precisionBits", "position.accuracyM"))
    assert node.place.seen["precisionBits"] is node.place.position.errorBasis is None
    assert receiver.place.position.accuracyM is receiver.place.position.errorBasis is None
    assert node.place.position.state == receiver.place.position.state == "placed"


def test_withheld_report_clock_cannot_be_recovered_from_age_or_fix_time():
    node, receiver = rows(withheld=("seen.reportUtcMs",), report_received_utc_ms=13250)
    assert node.place.position.state == "placed"
    assert node.place.time.observedUtcMs is node.place.seen["reportUtcMs"] is None
    assert node.place.position.fixUtcMs is node.place.position.ageMs is None
    assert node.report_age_ms(20000) is None
    assert receiver.place.time.observedUtcMs == 13250


def test_withheld_time_and_signal_do_not_survive_in_receiver_evidence():
    node, receiver = rows(withheld=("time", "hops", "rssi", "snr", "origin", "via_mqtt"),
                          report_received_utc_ms=13250)
    for row in node, receiver:
        assert row.place.time.observedUtcMs is row.place.time.receivedUtcMs is None
        assert row.origin is row.place.seen["mqtt"] is None
        assert row.hops is row.rssi_dbm is row.snr_db is None


def test_forwarding_does_not_imply_a_report_or_precision():
    node, receiver = rows(replace(PEER, reported=None, via_mqtt=True))
    assert node.place.seen["mqtt"] is True
    assert node.place.seen["precisionBits"] is None
    assert node.place.position.state == "no_position"
    assert receiver.place.position.role == "receiver"
    assert receiver.place.position.geometry.coordinates == (-121.125, 0)


def test_air_nulls_do_not_override_imported_or_receiver_coordinates():
    peer = replace(PEER, reported=dict(lat=0, lon=0.0000009, time=10),
                   best=replace(POINT, lat=0, lon=0))
    node, receiver = rows(peer)
    assert node.place.position.state == "no_position"
    assert receiver.place.position.geometry.coordinates == (0, 0)
    imported = rows(replace(peer, origin="import"))[0]
    assert imported.place.position.geometry.coordinates == (0.0000009, 0)
    other = replace(peer, network="meshcore", node_id="1234" * 4)
    assert rows(other)[0].place.position.state == "placed"
    empty = replace(other, reported=dict(lat=0, lon=0, time=10))
    assert rows(empty)[0].place.position.state == "no_position"


@pytest.mark.parametrize("lat,lon,state", [
    (None, None, "no_fix"), (None, 12, "invalid"), (91, 0, "invalid"),
    (False, 5, "invalid"), (3, float("nan"), "invalid"),
])
def test_receiver_cannot_borrow_a_report(lat, lon, state):
    node, receiver = rows(replace(PEER, best=replace(POINT, lat=lat, lon=lon)))
    assert node.place.position.state == "placed"
    assert receiver.place.position.state == state
    assert receiver.place.position.geometry is None


def test_incomplete_report_and_topology_are_not_positions():
    bad = dict(lat=1, time=10, x=20, y=30, gateway=dict(lat=1, lon=2))
    node, receiver = rows(replace(PEER, reported=bad))
    assert node.place.position.state == "invalid"
    assert node.place.position.geometry is None
    assert receiver.place.position.state == "placed"
    with pytest.raises(TypeError):
        rows(dict(node_id=PEER.node_id, hops_away=1, via_mqtt=False, x=20, y=30))


def test_a_snapshot_does_not_imply_one_frame_for_every_sample():
    with pytest.raises(ValueError):
        rows(links=replace(LINKS, packet=FRAME))
    with pytest.raises(ValueError):
        rows(packets={"gateway": FRAME})


@pytest.mark.parametrize("bits", [True, -1, 33, 7.5])
def test_invalid_precision(bits):
    with pytest.raises(ValueError):
        rows(precision_bits=bits)
