from dataclasses import replace

import pytest

from src.core.field import streams
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.geo import TrackPoint
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import Observation
from tests.test_drive_recorder import sighting


def test_declared_order_and_layers():
    streams.check()
    assert [(entry.name, entry.record) for entry in streams.declared()] == [
        ("observations", Observation), ("alerts", Alert), ("mesh_packets", MeshPacket),
        ("track", TrackPoint), ("evidence", None), ("aircraft", Aircraft),
        ("mesh_nodes", MeshPeer), ("latest_alerts", Alert),
    ]
    assert streams.layers() == ("wifi", "ble", "bt", "aircraft", "mesh", "alert")
    with pytest.raises(KeyError):
        streams.stream("missing")


@pytest.mark.parametrize("fault", ["name", "shared", "undeclared", "missing", "table"])
def test_contradictions(monkeypatch, fault):
    entries = streams.declared()
    alerts = streams.stream("alerts")
    view = streams.stream("latest_alerts")
    extra = {
        "name": alerts,
        "shared": replace(view, name="other"),
        "undeclared": replace(view, name="other", layers=()),
        "missing": streams.Table("other", Alert, alerts.key, of=replace(alerts)),
        "table": streams.Table("other", Alert, alerts.key, of=view),
    }[fault]
    monkeypatch.setattr(streams, "declared", lambda: (*entries, extra))
    with pytest.raises(ValueError):
        streams.check()


def test_keys_and_raw_marker_fields():
    obs = streams.stream("observations")
    assert obs.selects and obs.numbered == "seq"
    wifi = sighting(123, 15)
    bt = replace(wifi, kind="bt", address=None, label="peer")
    for item in (wifi, bt):
        row = item.to_json()
        assert obs.key(row) == f"{item.kind}:{item.key}"
        assert obs.layer(row) == item.kind
        assert obs.place(row) is row
        assert obs.at(row) == 123
    assert obs.layer({"kind": "mesh"}) is None
    assert obs.label({"address": "addr", "name": ""}) == "addr"
    for name in ("alerts", "evidence", "latest_alerts"):
        entry = streams.stream(name)
        assert entry.key({"id": "a"}) == "a"
        assert entry.key({"id": 1}) is entry.key({"id": ""}) is entry.key({}) is None
    for name in ("alerts", "evidence", "latest_alerts", "track", "mesh_packets"):
        assert streams.stream(name).at({"time_utc": "bad"}) == "bad"
    assert streams.stream("latest_alerts").of is streams.stream("alerts")
    assert streams.stream("evidence").private and streams.stream("evidence").ascii
    assert streams.stream("track").place(row) is row
    assert streams.stream("mesh_packets").key({"node_id": "a"}) is None
    plane = streams.stream("aircraft")
    assert plane.key({"icao": "AB1234"}) == plane.label({"icao": "AB1234"}) == "AB1234"
    assert plane.layer({"position_valid": 1}) is None
    assert plane.label({"callsign": "plane", "icao": "AB1234"}) == "plane"
    peer = streams.stream("mesh_nodes")
    assert peer.key({"network": "meshtastic", "node_id": "AB123456"}) == ("meshtastic", "ab123456")
    assert peer.label({"node_id": "AB123456"}) == "AB123456"
    assert peer.place({"reported": []}) is peer.at({}) is None
    assert peer.at({"reported": {"time": "bad"}}) == "bad"
