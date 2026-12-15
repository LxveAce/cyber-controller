from dataclasses import replace

import pytest

from src.core.drive.recorder import DriveRecorder, IgnoreList, latest_alerts, recover
from src.core.drive.store import SessionStore
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.geo import Fix
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import Observation
from src.core.field.source import SourceRef


class Position:
    def __init__(self, start):
        self.start = start

    def nearest(self, t):
        elapsed = t - self.start
        if elapsed < 100 or 400 <= elapsed < 500:
            return None
        return Fix(
            time_utc=t, lat=40.0, lon=-73.0, alt_m=None, speed_mps=None,
            track_deg=None, hdop=1.0, accuracy_m=None, quality="3d",
            satellites=8, source="gpsd", sure=True,
        )


def sighting(t, index=0, rssi=-50, name="test"):
    return Observation.from_json(dict(
        kind="wifi", address=f"02:00:00:00:{index // 256:02X}:{index % 256:02X}",
        address_type="", name=name, auth="", band="", rssi=rssi, rcois="",
        rssi_estimated=False, heard_at=t, received_at=t,
        source=SourceRef("host_wifi", "adapter", "", None, False).to_json(),
    ))


def test_gaps_preserve_unplaced_rows_and_live_cursor(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    start = session.started_at
    recorder = DriveRecorder(store, session, Position(start), {}, None)
    for i in range(1000):
        recorder.on_observation(sighting(start + i, i))
    first = recorder.recent(0, 3)
    second = recorder.recent(first.next_cursor, 2)
    assert [row["seq"] for row in first.rows + second.rows] == [1, 2, 3, 4, 5]
    saved = recorder.finish(keep=True)
    assert (saved.counts["placed"], saved.counts["unplaced"]) == (800, 200)
    rows = store.read(session.id, "observations", 0, 1001).rows
    assert len(rows) == 1000
    assert sum(row["lat"] is None for row in rows) == 200
    assert all(row["accuracy_m"] == 5.0 for row in rows if row["lat"] is not None)
    assert len(store.read(session.id, "track", 0, 1000).rows) == 800


def test_recovery_preserves_closed_parts_and_latest_aircraft(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    t = session.started_at
    recorder = DriveRecorder(store, session, Position(t), {"part_rows": 2}, None)
    plane = Aircraft.from_json(dict(
        icao="ABC123", callsign="", category="", first_seen=t, last_seen=t,
        messages=1, position_valid=False, source="external",
    ))
    for i in range(3):
        recorder.on_observation(sighting(t + 100 + i, i))
    recorder.on_aircraft(plane)
    recorder.checkpoint()
    complete = store.load(session.id).parts[0]
    recorder.on_aircraft(replace(plane, messages=2, last_seen=t + 1))
    recorder.checkpoint()
    del recorder

    reopened = SessionStore(tmp_path)
    saved = recover(reopened, session.id)
    assert saved.state == "incomplete"
    assert saved.parts[0] == complete and complete.state == "complete"
    assert saved.parts[1].state == "incomplete"
    assert recover(reopened, session.id) == saved
    assert [r["seq"] for r in reopened.read(session.id, "observations", 0, 10).rows] == [1, 2, 3]
    assert [r["messages"] for r in reopened.read(session.id, "aircraft", 0, 10).rows] == [2]


def test_exclusions_and_representative_points_span_checkpoints(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    t = session.started_at + 100
    entries = [" Private ", "02-00-00-00-00-0a", "test*"]
    assert not IgnoreList(entries).matches(sighting(t, name="private"))
    recorder = DriveRecorder(store, session, Position(t - 100), {"ignore": entries}, None)
    recorder.on_observation(sighting(t, 9, name="Private"))
    recorder.on_observation(sighting(t, 10))
    recorder.on_observation(sighting(t, rssi=-55))
    recorder.checkpoint()
    for i, signal in enumerate((-93, -80, -40), 1):
        recorder.on_observation(sighting(t + i, rssi=signal))
    assert recorder.finish(keep=True).counts["ignored"] == 2
    rows = store.read(session.id, "observations", 0, 10).rows
    assert sorted(r["rssi"] for r in rows) == [-80, -40]


@pytest.mark.parametrize("policy", ["representative", "full"])
def test_placed_bluetooth_groups_by_label_without_inventing_addresses(tmp_path, policy):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    t = session.started_at + 100
    recorder = DriveRecorder(store, session, Position(session.started_at), {"row_policy": policy}, None)
    first = replace(sighting(t, name=""), kind="ble", address=None, label="North",
                    source=SourceRef("board", "adapter", "", None, False))
    second = replace(first, label="South")
    classic = replace(first, kind="bt")
    fallback = replace(first, label=None, name="West")
    for obs in (first, second, classic, fallback):
        recorder.on_observation(obs)
    recorder.checkpoint()
    recorder.on_observation(replace(first, heard_at=t + 1, name="Beacon"))
    recorder.on_observation(replace(fallback, heard_at=t + 1, label="West", name="Beacon"))
    saved = recorder.finish(keep=True)

    assert saved.counts["placed"] == 6
    rows = store.read(session.id, "observations", 0, 10).rows
    assert len(rows) == 4
    assert all(row["address"] is None for row in rows)
    assert {Observation.from_json(row).key for row in rows} == {
        first.key, second.key, classic.key, fallback.key,
    }
    assert {(row["kind"], row["label"]) for row in rows if row["label"]} == {
        ("ble", "North"), ("ble", "South"), ("bt", "North"),
    }


def test_full_track_retries_a_partial_batch_once(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    t = session.started_at + 100
    health = {"battery_percent": 4, "charging": False}
    recorder = DriveRecorder(store, session, Position(t - 100), {"row_policy": "full"}, health)
    for elapsed, signal in [(0, -60), (1, -56), (2, -52), (60, -52)]:
        recorder.on_observation(sighting(t + elapsed, rssi=signal))
    append = store.append

    def interrupted(id, stream, rows):
        append(id, stream, rows[:1])
        raise OSError("storage full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "append", interrupted)
        recorder.checkpoint()
    assert any(w.lasting for w in recorder.warnings())
    saved = recorder.finish(keep=True)
    assert saved.state == "stopped"
    assert any("battery" in w.text for w in recorder.warnings())
    recorder.on_observation(sighting(t + 61, rssi=-40))
    assert recorder.finish(keep=True) == saved
    rows = store.read(session.id, "observations", 0, 10).rows
    assert [r["rssi"] for r in rows] == [-60, -56, -52]


def test_resume_keeps_peers_and_appends_packets_and_alerts(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    t = session.started_at
    recorder = DriveRecorder(store, session, None, {}, None)
    peer = MeshPeer.from_json(dict(
        network="meshtastic", node_id="ab123456", public_key="", name="", short_name="",
        role="", first_seen=t, last_seen=t, heard=1, origin="air", via_mqtt=False,
    ))
    packet = MeshPacket(1, t, peer.network, 915000000, 7, 125000, -60, 9, 8, peer.node_id, "", {}, None)
    alert = Alert.from_json(dict(
        id="event", time_utc=t, category="test", label="", confidence="low", evidence=[],
        transport="mesh", key=peer.node_id, name="", vendor="", count=1, first_seen=t,
        last_seen=t, sources=[], priority=1, state="new", incident="",
    ))
    recorder.on_mesh_node(peer)
    recorder.on_mesh_packet(packet)
    recorder.on_alert(alert)
    saved = recorder.finish(keep=True)
    resumed = DriveRecorder(store, saved, None, {}, None)
    resumed.on_mesh_node(replace(peer, heard=2))
    resumed.on_mesh_packet(replace(packet, seq=2))
    resumed.on_alert(replace(alert, session_id="another"))
    resumed.finish(keep=True)
    assert [r["heard"] for r in store.read(session.id, "mesh_nodes", 0, 10).rows] == [2]
    assert [r["seq"] for r in store.read(session.id, "mesh_packets", 0, 10).rows] == [1, 2]
    assert [r["session_id"] for r in store.read(session.id, "alerts", 0, 10).rows] == [session.id]


def test_joined_alert_keeps_one_identity_across_checkpoints_and_resume(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    t = session.started_at
    source = SourceRef("host_wifi", "adapter", "", None, False)
    first = Alert.from_json(dict(
        id="event", time_utc=t, category="test", label="", confidence="high",
        evidence=["initial"], transport="wifi", key="device", name="", vendor="",
        rssi_peak=-70, count=1, first_seen=t, last_seen=t, sources=[source.to_json()],
        priority=1, state="new", incident="", session_id=session.id,
    ))
    recorder = DriveRecorder(store, session, None, {}, None)
    assert not recorder.update_alert(first)
    recorder.on_alert(first)
    joined = replace(first, count=2, last_seen=t + 1, rssi_peak=-60,
                     sources=(source, replace(source, id="second")))
    assert recorder.update_alert(joined)
    recorder.checkpoint()
    assert store.read(session.id, "alerts", 0, 10).rows == [joined.to_json()]

    third = replace(joined, count=3, last_seen=t + 2)
    assert not recorder.update_alert(replace(third, session_id="another"))
    assert not recorder.update_alert(replace(third, last_seen=t))
    assert recorder.update_alert(third)
    recorder.checkpoint()
    del recorder

    reopened = SessionStore(tmp_path)
    saved = recover(reopened, session.id)
    assert saved.counts["alerts"] == 1
    assert latest_alerts(reopened, session.id) == [third]
    assert [row["count"] for row in reopened.read(session.id, "alerts", 0, 10).rows] == [2, 3]

    resumed = DriveRecorder(reopened, saved, None, {}, None)
    assert not resumed.update_alert(joined)
    fourth = replace(third, count=4, last_seen=t + 3)
    resumed.on_alert(fourth)
    assert resumed.finish(keep=True).counts["alerts"] == 1
    assert not resumed.update_alert(replace(fourth, count=5))
    assert latest_alerts(reopened, session.id) == [fourth]
