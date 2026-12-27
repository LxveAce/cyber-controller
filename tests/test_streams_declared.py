import ast
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.core.drive import recorder
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.geo import TrackPoint
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import Observation
from src.core.geo import layers
from tests.test_drive_recorder import Position, sighting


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


@pytest.fixture
def drive(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "Thread", Mock())
    store = SessionStore(tmp_path)
    return store, store.create("live", "Survey")


def test_store_permissions(drive):
    store, session = drive
    append = {"observations", "track", "mesh_packets", "alerts"}
    snapshot = {"aircraft", "mesh_nodes"}
    for name in append | snapshot | {"evidence", "latest_alerts", "unknown"}:
        if name in append:
            assert store.append(session.id, name, [{}]) == 1
        else:
            with pytest.raises(ValueError, match="invalid session stream"):
                store.append(session.id, name, [])
        if name in snapshot:
            assert store.write_snapshot(session.id, name, [{}]) == 1
        else:
            for method, args in ((store.write_snapshot, ([],)), (store.read_snapshot, ()),
                                 (store.keep_snapshot, (b"source",))):
                with pytest.raises(ValueError, match="invalid session stream"):
                    method(session.id, name, *args)
        if name in append | snapshot:
            assert store.read(session.id, name, 0, 1).rows == [{}]
        else:
            with pytest.raises(ValueError, match="invalid session stream"):
                store.read(session.id, name, 0, 1)


def test_journal_and_stored_numbers(drive):
    store, session = drive
    live = recorder.DriveRecorder(store, session, None, {}, None)
    for i, signal in enumerate((-60, -55, -40)):
        live.on_observation(replace(sighting(100 + i, rssi=signal), lat=1, lon=2))
    assert [row["seq"] for row in live.recent(0, 10).rows] == [1, 2, 3]
    live.finish(True)
    journal = json.loads((store.session_dir(session.id) / "journal.json").read_bytes())
    order = ["observations", "alerts", "mesh_packets", "track"]
    assert list(journal) == [*order, "session", "cursors"]
    assert list(journal["cursors"]) == order
    stored = store.read(session.id, "observations", 0, 10).rows
    assert [(row["heard_at"], row["seq"]) for row in stored] == [(100, 1), (102, 2)]


def _declare(monkeypatch, *extra):
    entries = streams.declared()
    monkeypatch.setattr(streams, "declared", lambda: (*entries, *extra))
    streams.check()


_EXTRA = streams.Stream(
    "extra", TrackPoint, at=lambda row: row["time_utc"], place=lambda row: row,
    layers=("extra",), layer=lambda row: "extra", label=lambda row: "New",
)
_POINT = TrackPoint(10, 1, 2, None, None, None).to_json()


def test_store_follows_declarations(drive, monkeypatch):
    store, session = drive
    _declare(monkeypatch, _EXTRA, replace(streams.AIRCRAFT, name="planes", layers=("planes",)))
    assert store.append(session.id, "extra", [_POINT]) == 1
    assert store.read(session.id, "extra", 0, 1).rows == [_POINT]
    store.write_snapshot(session.id, "planes", [{"icao": "AB1234"}])
    snapshot = store.read_snapshot(session.id, "planes")
    assert snapshot.damaged == 1
    store.keep_snapshot(session.id, "planes", snapshot.data)
    assert store.kept_snapshots(session.id)


def test_recorder_follows_declaration_order(drive, monkeypatch):
    store, session = drive
    entries = streams.declared()
    monkeypatch.setattr(streams, "declared", lambda: (_EXTRA, *reversed(entries)))
    live = recorder.DriveRecorder(store, session, None, {}, None)
    live.finish(True)
    journal = json.loads((store.session_dir(session.id) / "journal.json").read_bytes())
    order = ["extra", "track", "mesh_packets", "alerts", "observations"]
    assert list(journal) == [*order, "session", "cursors"]
    assert list(journal["cursors"]) == order


@pytest.mark.parametrize("declared", [False, True])
def test_recovery_uses_only_declared_streams(drive, monkeypatch, declared):
    store, session = drive
    live = recorder.DriveRecorder(store, session, None, {}, None)
    live.checkpoint()
    folder = store.session_dir(session.id)
    journal = folder / "journal.json"
    data = json.loads(journal.read_bytes())
    data["extra"] = [_POINT]
    data["cursors"]["extra"] = 0
    journal.write_text(json.dumps(data), encoding="utf-8")
    if declared:
        _declare(monkeypatch, _EXTRA)
    recorder.recover(store, session.id)
    if declared:
        assert layers.points(store, layers.WORLD, ["extra"], session.id)["total"] == 1
        assert (folder / "extra.jsonl").is_file()
        assert store.read(session.id, "extra", 0, 1).rows == [_POINT]
    else:
        assert not (folder / "extra.jsonl").exists()
        with pytest.raises(ValueError, match="invalid session stream"):
            store.append(session.id, "extra", [_POINT])
        with pytest.raises(ValueError, match="invalid session stream"):
            store.read(session.id, "extra", 0, 1)


@pytest.mark.parametrize("air,accuracy", [(False, 5), (True, 55)])
def test_placed_row_keeps_altitude_and_air_accuracy(drive, air, accuracy):
    store, session = drive
    position = Mock(spec=["nearest"])
    position.nearest.return_value = replace(Position(0).nearest(100), alt_m=321)
    live = recorder.DriveRecorder(store, session, position, {}, None)
    obs = sighting(100)
    live.on_observation(replace(obs, source=replace(obs.source, air=air)))
    live.finish(True)
    row, = store.read(session.id, "observations", 0, 1).rows
    assert row["alt_m"] == 321
    assert row["accuracy_m"] == accuracy


def test_only_streams_with_a_view_hold_pending_rows_by_key(drive, monkeypatch):
    store, session = drive
    view = streams.Table("latest", TrackPoint, lambda row: "one", of=_EXTRA)
    _declare(monkeypatch, _EXTRA, view, streams.Stream("raw", None),
             streams.Stream("private", TrackPoint, private=True))
    live = recorder.DriveRecorder(store, session, None, {}, None)
    for _ in range(2):
        assert live._pending["extra"] == {}
        live._pending["extra"]["one"] = _POINT
        live.checkpoint()
    live.finish(True)
    assert store.read(session.id, "extra", 0, 10).rows == [_POINT, _POINT]
    assert store.append(session.id, "raw", [{}]) == 1
    journal = json.loads((store.session_dir(session.id) / "journal.json").read_bytes())
    assert "raw" not in journal and "private" not in journal
    with pytest.raises(ValueError, match="invalid session stream"):
        store.read(session.id, "latest", 0, 1)


def test_points_follow_declared_layers(drive, monkeypatch):
    store, session = drive
    with pytest.raises(ValueError, match="unknown layer"):
        layers.points(store, layers.WORLD, ["extra"], session.id)
    _declare(monkeypatch, _EXTRA)
    store.append(session.id, "extra", [_POINT])
    for kinds in (["extra"], []):
        assert layers.points(store, layers.WORLD, kinds, session.id)["points"] == [
            dict(kind="extra", session=session.id, label="New", lat=1, lon=2, time=10, count=1)
        ]


def test_derived_layer_uses_its_own_key(drive, monkeypatch):
    store, session = drive
    view = streams.Table(
        "by_latitude", TrackPoint, lambda row: str(row["lat"]), of=_EXTRA,
        at=_EXTRA.at, place=_EXTRA.place, layers=("latest",), layer=lambda row: "latest",
    )
    _declare(monkeypatch, _EXTRA, view)
    store.append(session.id, "extra", [_POINT, dict(_POINT, lat=2), dict(_POINT, lon=3)])
    result = layers.points(store, layers.WORLD, ["latest"], session.id)
    assert [(p["lat"], p["lon"]) for p in result["points"]] == [(1, 3), (2, 2)]


def test_only_existing_counts_sources_and_legacy_readers_name_files():
    allowed = {
        "exports.py": {168, 199},
        "legacy_folder.py": {32, 36},
        "recorder.py": {496, 691},
        "report.py": {260, 290},
        "service.py": {42, 43, 52, 110, 160, 169, 219, 231, 232, 235, 567},
    }
    core = Path(__file__).resolve().parents[1] / "src" / "core"
    names = {"alerts", "observations", "aircraft", "mesh_nodes"}
    for path in [*(core / "drive").rglob("*.py"), core / "geo" / "layers.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        lines = {node.lineno for node in ast.walk(tree)
                 if isinstance(node, ast.Constant) and node.value in names}
        assert lines <= allowed.get(path.name, set()), path.name
