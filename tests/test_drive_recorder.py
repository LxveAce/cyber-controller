import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from errno import ENOSPC
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.alerts import drive_watch, evidence_log
from src.core.alerts.dragon import DragonLink
from src.core.drive import recorder, service
from src.core.drive.front import Front
from src.core.drive.recorder import (
    DriveRecorder,
    IgnoreList,
    drive_evidence,
    latest_alerts,
    recover,
)
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.protocols.dragon_detector import DragonDetectorProtocol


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
        source=SourceRef("host_wifi", "adapter", via="", hops=None, air=False).to_json(),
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


@pytest.mark.parametrize("fault", ["packet", "middle", "unwritable", "broken", "structure"])
def test_recovery_keeps_a_damaged_journal_and_replays_readable_rows(tmp_path, fault, monkeypatch):
    store = SessionStore(tmp_path)
    session = replace(store.create("live", "survey"), state="running")
    store.save(session)
    folder = store.folder(session.id)
    path = folder / "journal.json"
    points = [dict(time_utc=t, lat=1, lon=2) for t in (10, 11, 12)]
    store.append(session.id, "track", points[:1])
    data = dict(session=session.to_json(), observations=[], alerts=[], mesh_packets=[],
                track=points[1:], cursors=dict(observations=0, alerts=0, mesh_packets=0, track=1))
    if fault == "packet":
        data["mesh_packets"] = [{}]
    elif fault == "middle":
        data["track"].insert(1, {"lat": "north"})
    elif fault == "unwritable":
        data["observations"] = [sighting(12, name="\ud800").to_json(), {}]
    elif fault == "structure":
        del data["cursors"]
    raw = b'{"torn":\xff' if fault == "broken" else json.dumps(data).encode()
    path.write_bytes(raw)
    with monkeypatch.context() as change:
        change.setattr(store, "save", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            recover(store, session.id, restore_parts=True)
    saved = recover(store, session.id, restore_parts=True)
    if fault in ("broken", "structure"):
        expected = "The journal could not be read."
        points = points[:1]
    elif fault == "unwritable":
        expected = "2 journal rows could not be read."
    else:
        expected = "1 journal row could not be read."
    assert [p["time_utc"] for p in store.read(session.id, "track", 0, 10).rows] == [
        p["time_utc"] for p in points
    ]
    text = expected + " The original journal is saved as a .bak file in this drive folder."
    notice, = [w for w in saved.warnings if w.text == text]
    assert notice.lasting and not notice.acknowledged and notice.code == "storage"
    assert path.read_bytes() == raw
    monkeypatch.setattr(recorder, "Thread", Mock())
    resumed = DriveRecorder(store, saved, None, {}, None)
    assert notice in resumed.finish(True).warnings
    assert [p.read_bytes() for p in folder.glob("*.bak")] == [raw]
    assert not store.kept_snapshots(session.id)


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
                    source=SourceRef("board", "adapter", via="", hops=None, air=False))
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
    source = SourceRef("host_wifi", "adapter", via="", hops=None, air=False)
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
    assert latest_alerts(Front(reopened, None, ""), session.id) == [third]
    assert [row["count"] for row in reopened.read(session.id, "alerts", 0, 10).rows] == [2, 3]

    resumed = DriveRecorder(reopened, saved, None, {}, None)
    assert not resumed.update_alert(joined)
    fourth = replace(third, count=4, last_seen=t + 3)
    resumed.on_alert(fourth)
    assert resumed.finish(keep=True).counts["alerts"] == 1
    assert not resumed.update_alert(replace(fourth, count=5))
    assert latest_alerts(Front(reopened, None, ""), session.id) == [fourth]


def test_drive_saves_each_sighting_before_publishing_merged_cards(tmp_path):
    store = SessionStore(tmp_path)
    radio = SimpleNamespace(status=lambda: {}, start=lambda *_: None,
                            stop_session=lambda *_, **__: None)
    services = {"drive_store": store, "survey": Front(store, None, ""), "hostradio": radio}
    hub = FieldHub()
    ctx = SimpleNamespace(hub=hub, service=services.get, health=lambda: {},
                          load_settings=lambda: {"alerts": {"watch": ["test"]}}, patch_settings=None)
    watch = services["alert_watch"] = drive_watch.build(ctx)
    drive = service.build(ctx)
    observers = []
    parser = DragonDetectorProtocol()
    ingestor = SimpleNamespace(parser_for=lambda _: parser, add_event_observer=observers.append,
                               remove_event_observer=observers.remove)
    link = DragonLink(ingestor, None, hub)
    reports = []
    hub.subscribe("detector", reports.append)
    session = drive.start({"sources": ["hostradio"], "ignore": ["02:00:00:00:00:01"]})
    log = drive_evidence(Front(store, None, ""), session.id)
    seen = []
    hub.subscribe("alert", lambda card: seen.append((card.count, len(list(log.entries())))))
    first = replace(sighting(session.started_at, rssi=-42), lat=1.0, lon=2.0)
    second = replace(first, heard_at=first.heard_at + 1, lat=3.0, rssi=-75,
                     source=replace(first.source, id="second"))
    try:
        hub.publish("observation", first)
        hub.publish("observation", sighting(session.started_at, 1))
        hub.publish("observation", second)
        observers[0](parser.parse_line("ALERT Flock: North / -57 dBm / payload marker"), "replay")
    finally:
        link.close()
        saved = drive.stop(session.id, keep=True)

    assert hub.callback_errors == 0 and watch.status()["errors"] == 0
    assert seen == [(1, 1), (2, 2), (1, 3)]
    assert saved.counts["alerts"] == 2
    card, dragon = latest_alerts(Front(store, None, ""), session.id)
    assert (card.count, card.rssi_peak, card.sources) == (2, -42, (first.source, second.source))
    assert dragon.transport == "dragon"
    assert watch.feed().rows == [card.to_json(), dragon.to_json()]
    rows = list(drive_evidence(Front(SessionStore(tmp_path), None, ""), session.id).entries())
    assert len({r.id for r in rows}) == 3
    assert [r.count for r in rows] == [1, 1, 1]
    assert [r.rssi_peak for r in rows] == [-42, -75, -57]
    assert [r.sources for r in rows[:2]] == [(first.source,), (second.source,)]
    assert [r.receiver["lat"] for r in rows[:2]] == [1, 3]
    assert rows[1].first_seen == rows[1].last_seen == second.heard_at
    assert rows[2] == replace(reports[0], session_id=session.id)


def test_related_reports_keep_their_own_keys_and_sources_on_one_card(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    hub = FieldHub()
    watch = drive_watch.DriveWatch(hub, lambda: {"alerts": {"watch": ["test"]}}, tmp_path, front=Front(store, None, ""))
    t = session.started_at
    first = sighting(t)
    second = replace(sighting(t + 1, 1), kind="ble", address_type="public",
                     source=SourceRef("host_ble", "other", via="", hops=None, air=False))
    report = Alert(
        id="dragon-1", time_utc=t + 2, category="mine", label="Watch list hit", confidence="high",
        evidence=("first clue", "second clue"), transport="dragon", key=first.address, name="test",
        vendor="", rssi_peak=-62, count=1, first_seen=t + 2, last_seen=t + 2,
        sources=(SourceRef("dragon", "replay", via="", hops=None, air=False),), receiver=None,
        priority=3, state="new", incident="", session_id=None,
    )
    watch.start(session.id)
    hub.publish("observation", first)
    hub.publish("observation", second)
    hub.publish("detector", report)
    hub.publish("observation", replace(first, heard_at=t + 3))
    watch.stop()

    card, = watch.feed().rows
    assert card["count"] == 4 and len(card["sources"]) == 3
    rows = list(drive_evidence(Front(store, None, ""), session.id).entries())
    assert [r.key for r in rows] == [first.address, second.address, report.key, first.address]
    assert [r.transport for r in rows] == ["wifi", "ble", "dragon", "wifi"]
    assert rows[2] == replace(report, session_id=session.id)
    assert all(r.count == 1 and len(r.sources) == 1 for r in rows)


def test_restart_keeps_complete_evidence_once_and_separates_the_torn_tail(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    hub = FieldHub()
    settings = {"alerts": {"watch": ["test"]}}
    watch = drive_watch.DriveWatch(hub, lambda: settings, tmp_path, front=Front(store, None, ""))
    watch.start(session.id)
    for offset in (0, 1):
        hub.publish("observation", sighting(session.started_at + offset))
    watch.stop()
    log = drive_evidence(Front(store, None, ""), session.id)
    original = list(log.entries())
    assert len(original) == 2
    files.append_bytes(log.path, b'{"id":"torn\xe2')
    prefix = log.path.read_bytes()

    reopened = SessionStore(tmp_path)
    for _ in range(2):
        recover(reopened, session.id)
        assert list(drive_evidence(Front(reopened, None, ""), session.id).entries()) == original
    resumed = drive_watch.DriveWatch(hub, lambda: settings, tmp_path, front=Front(reopened, None, ""))
    resumed.start(session.id)
    hub.publish("observation", sighting(session.started_at + 2))
    resumed.stop()
    assert log.path.read_bytes().startswith(prefix)
    rows = list(log.entries())
    assert rows[:2] == original
    assert [r.time_utc for r in rows] == [session.started_at + i for i in range(3)]


@pytest.mark.parametrize("low_space", [True, False])
def test_full_storage_reports_missed_evidence_and_preserves_prior_rows(tmp_path, monkeypatch, low_space):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    hub = FieldHub()
    watch = drive_watch.DriveWatch(hub, lambda: {"alerts": {"watch": ["test"]}}, tmp_path, front=Front(store, None, ""))
    watch.start(session.id)
    hub.publish("observation", sighting(session.started_at))
    watch.stop()
    log = drive_evidence(Front(store, None, ""), session.id)
    before = log.path.read_bytes()
    recorder = DriveRecorder(store, session, None, {}, None)

    def full(*args):
        raise OSError(ENOSPC, "disk full")

    if low_space:
        monkeypatch.setattr(evidence_log.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    else:
        monkeypatch.setattr(evidence_log, "append_private_lines", full)
    watch.start(session.id)
    for offset in (1, 2):
        hub.publish("observation", sighting(session.started_at + offset))
    watch.stop()
    assert watch.status()["evidence_missed"] == 2
    assert watch.status()["evidence_saved"] == 0
    assert watch.feed().rows[0]["count"] == 2
    assert log.path.read_bytes() == before
    assert len(list(log.entries())) == 1
    recorder.finish(keep=True)
    saved = store.load(session.id)
    assert any(w.lasting and "alert evidence" in w.text for w in saved.warnings)


def test_evidence_respects_session_ignore_and_signal_filters_before_merging(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    hub = FieldHub()
    settings = {"alerts": {"watch": ["test*"], "floor": -80}, "drive": {"ignore": ["test private"]}}
    watch = drive_watch.DriveWatch(hub, lambda: settings, tmp_path, front=Front(store, None, ""))
    watch.start(session.id)
    watch.quiet(1)
    hit = sighting(session.started_at)
    for row in (hit, replace(hit, name="test private"), replace(hit, rssi=-90),
                replace(hit, session_id="other"), replace(hit, heard_at=hit.heard_at + 1)):
        hub.publish("observation", row)
    watch.stop()
    rows = list(drive_evidence(Front(store, None, ""), session.id).entries())
    assert [r.state for r in rows] == ["silenced", "silenced"]
    assert watch.feed().rows[0]["count"] == 2


@pytest.mark.parametrize("case", [
    "observations", "ignored", "alerts", "mesh_packets", "mesh_nodes", "aircraft",
    "dropped", "unsettled", "alert_suppressed", "evidence", "track",
])
def test_a_held_recorder_makes_its_drive_with_the_first_thing_heard(tmp_path, case):
    store = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    t = session.started_at
    prefs = {"ignore": ["skip"]}
    recorder = DriveRecorder(store, session, None, prefs, {"disk_free_bytes": 1}, held=True)
    recorder.count_alerts()
    recorder.checkpoint()
    assert recorder.warnings() and store.list() == []
    alert = Alert.from_json(dict(
        id="event", time_utc=t, category="test", label="", confidence="low", evidence=[],
        transport="mesh", key="ab123456", name="", vendor="", count=1, first_seen=t,
        last_seen=t, sources=[], priority=1, state="new", incident="",
    ))
    if case == "observations":
        recorder.on_observation(sighting(t))
    elif case == "ignored":
        recorder.on_observation(sighting(t, name="skip"))
    elif case == "alerts":
        recorder.on_alert(alert)
    elif case == "mesh_packets":
        recorder.on_mesh_packet(MeshPacket(
            1, t, "meshtastic", 915000000, 7, 125000, -60, 9, 8, "ab123456", "", {}, None))
    elif case == "mesh_nodes":
        recorder.on_mesh_node(MeshPeer.from_json(dict(
            network="meshtastic", node_id="ab123456", public_key="", name="", short_name="",
            role="", first_seen=t, last_seen=t, heard=1, origin="air", via_mqtt=False,
        )))
    elif case == "aircraft":
        recorder.on_aircraft(Aircraft.from_json(dict(
            icao="ABC123", callsign="", category="", first_seen=t, last_seen=t,
            messages=1, position_valid=False, source="external",
        )))
    elif case == "dropped":
        recorder.count_lost(1)
    elif case == "unsettled":
        recorder.count_lost(0, unsettled=True)
    elif case == "alert_suppressed":
        recorder.count_alerts(suppressed=1)
    elif case == "evidence":
        assert recorder.evidence.append(alert)
    elif case == "track":
        recorder.position = SimpleNamespace(current=lambda: Position(0).nearest(t))
        recorder._sample_position()
        recorder.checkpoint()
        assert store.list() == []
        assert recorder.refuse() is None
        assert not store.folder(session.id).exists()
        return
    recorder.checkpoint()
    other = SessionStore(tmp_path)
    assert other.load(session.id).state == "running"
    saved = recorder.refuse()
    assert saved.state == "stopped" and other.load(session.id) == saved
    if case == "evidence":
        assert list(drive_evidence(Front(other, None, ""), session.id).entries()) == [alert]
    elif case == "unsettled":
        assert any(w.lasting for w in saved.warnings)
    elif case in ("ignored", "dropped", "alert_suppressed"):
        assert saved.counts[case] == 1
    else:
        assert len(other.read(session.id, case, 0, 2).rows) == 1


@pytest.mark.parametrize("first", ["row", "refusal"])
def test_a_row_and_a_refusal_have_one_order(tmp_path, first):
    entered, resume = Event(), Event()

    def nearest(at):
        entered.set()
        assert resume.wait(10)

    store = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    position = SimpleNamespace(nearest=nearest)
    recorder = DriveRecorder(store, session, position, {}, None, held=True)
    with ThreadPoolExecutor(1) as pool:
        row = pool.submit(recorder.on_observation, sighting(session.started_at))
        try:
            assert entered.wait(5)
            if first == "refusal":
                assert recorder.refuse() is None
        finally:
            resume.set()
        row.result(5)
    if first == "row":
        assert recorder.refuse().state == "stopped"
        assert len(store.read(session.id, "observations", 0, 2).rows) == 1
    else:
        assert not any(recorder.counters().values())
        assert DriveRecorder.active(store, session.id) is None
        recorder.finish(True)
        recorder.checkpoint()
        assert not store.folder(session.id).exists()


def test_failed_first_publish_does_not_consume_the_batch(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    recorder = DriveRecorder(store, session, None, {}, None, held=True)
    recorder.on_observation(sighting(100))
    with monkeypatch.context() as patch:
        def full(session):
            raise OSError(ENOSPC, "full")

        patch.setattr(store, "publish", full)
        recorder.checkpoint()
        assert not store.list()
        assert recorder.counters()["pending"] == 1
        assert any(w.lasting for w in recorder.warnings())
    assert recorder.refuse().state == "stopped"
    assert len(store.read(session.id, "observations", 0, 2).rows) == 1


def test_refusal_cannot_release_a_later_hold(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.drive.store.time.time", lambda: 1700000000)
    store = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    recorder = DriveRecorder(store, session, None, {}, None, held=True)
    assert recorder.refuse() is None
    later = store.hold("live", "Walk")
    assert later.id == session.id
    assert recorder.refuse() is None
    recorder.publish()
    assert store.folder(later.id).is_dir() and not store.list()


@pytest.mark.parametrize("policy", ["full", "representative"])
def test_held_recording_saves_on_the_first_upkeep_with_a_row(tmp_path, monkeypatch, policy):
    store = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    monkeypatch.setattr(recorder, "Thread", Mock())
    current = DriveRecorder(store, session, None, {"row_policy": policy}, None, held=True)
    monkeypatch.setattr(recorder, "time", SimpleNamespace(time=recorder.time.time, monotonic=lambda: 1))

    def tick():
        stop = Mock()
        stop.wait.side_effect = [False, True]
        stop.is_set.return_value = False
        recorder._upkeep(lambda: current, stop)

    current.count_alerts()
    tick()
    assert store.list() == []
    current.on_observation(sighting(100))
    tick()
    assert len(store.read(session.id, "observations", 0, 2).rows) == 1
    current.on_observation(sighting(101))
    tick()
    assert len(store.read(session.id, "observations", 0, 2).rows) == 1
    current.finish(True)


def test_empty_refusal_closes_the_gate_before_releasing_the_row_lock(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    current = DriveRecorder(store, session, None, {}, None, held=True)
    stop = current._stop.set
    attempted = Event()

    def last_row():
        if current._lock.acquire(blocking=False):
            current._lock.release()
        else:
            attempted.set()
        current.on_observation(sighting(100))
        attempted.set()

    def stop_with_row_waiting():
        pending.append(pool.submit(last_row))
        assert attempted.wait(5)
        stop()

    pending = []
    with ThreadPoolExecutor(1) as pool:
        monkeypatch.setattr(current._stop, "set", stop_with_row_waiting)
        assert current.refuse() is None
        pending[0].result(5)
    assert not current.counters()["wifi"]
    assert not store.folder(session.id).exists()
