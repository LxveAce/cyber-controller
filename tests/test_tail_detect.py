"""The tracker scores repeated sightings using ArgeliusLabs' Chasing-Your-Tail-NG method. A
controlled clock lets us count mobile devices across windows while excluding stationary access
points.
"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import oui, tail_detect, target_ingest, update_checker
from src.core.cross_comm import TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.metrics import MetricsModel, ReadingKind
from src.core.observe.bridge import typed
from src.core.observe.feed import AtClose, EventFeed, Heard, Link
from src.core.tail_detect import PersistenceTracker, tails_to_alerts
from src.models.target import Target, TargetType
from src.protocols.base import ParsedEvent
from src.protocols.events import BleSeen, ClientSeen, LineKind, TextLine
from src.ui.web import app as web
from src.ui.web.workspace.handlers import wire_diagnostics

W = 100
ADDRESS = "02:ab:00:00:00:02"
BLE = f"ble:{ADDRESS}"
CLIENT = f"client:{ADDRESS}"


@pytest.fixture
def build(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(update_checker.UpdateChecker, "start", lambda self: True)
    monkeypatch.setattr(DeviceManager, "scan_ports", lambda self: [])
    pool = TargetPool()

    def start():
        return web._build_web_runtime(
            DeviceManager(), FlashEngine(), pool.bus, pool, host="127.0.0.1",
            port=12345, audit=None, desktop_token=None)

    return start


@pytest.fixture
def runtime(build, monkeypatch):
    tracker = PersistenceTracker()
    factory = Mock(return_value=tracker)
    monkeypatch.setattr(tail_detect, "PersistenceTracker", factory)
    app, socket, owner = build()
    try:
        factory.assert_called_once_with()
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "tok"
            session["user"] = "admin"
        yield SimpleNamespace(app=app, client=client, tracker=tracker, socket=socket,
                              hub=app.config["cc_hub"], owner=owner)
    finally:
        owner.close()


def _workers():
    return [t for t in threading.enumerate() if t.name == "feed tail tracker"]


def test_runtime_registers_one_reader_and_joins_it_on_close(runtime):
    feed = runtime.hub.feed
    assert [s.name for s in feed.handlers()].count("tail tracker") == 1
    assert runtime.app.extensions["cc_observed"] is runtime.hub.store
    worker, = _workers()
    assert runtime.client.get("/api/tails").json == []
    page = runtime.client.get("/reform?workspace=legacy")
    assert page.status_code == 200
    for control in ("tail-threshold", "tail-rows", "tail-ignored", "tail-restore"):
        assert f'id="{control}"' in page.text
    assert [s.name for s in feed.handlers()].count("tail tracker") == 1
    runtime.owner.close()
    runtime.owner.close()
    worker.join(10)
    assert not worker.is_alive()


def test_pool_changes_only_notify_when_allowed(runtime, monkeypatch):
    observe = Mock(wraps=runtime.tracker.observe)
    monkeypatch.setattr(runtime.tracker, "observe", observe)
    emit = Mock()
    monkeypatch.setattr(runtime.socket, "emit", emit)
    pool = runtime.hub.pool
    with monkeypatch.context() as gate:
        for mac, status in ((ADDRESS, None), ("02:ab:00:00:00:03", object())):
            gate.setattr(web.gate_api, "shut", Mock(return_value=status))
            for _ in range(2):
                pool.add(Target(mac=mac, target_type=TargetType.BLE))
    assert [c.args[1]["mac"] for c in emit.call_args_list
            if c.args[0] == "target_discovered"] == [ADDRESS]
    observe.assert_not_called()
    assert runtime.client.get("/api/tails?min_persistence=0").json == []


def test_failed_read_is_distinct_from_no_matches(runtime, monkeypatch, caplog):
    monkeypatch.setattr(runtime.tracker, "tails", Mock(side_effect=RuntimeError("broken")))
    response = runtime.client.get("/api/tails")
    assert response.status_code == 500
    assert response.json == {"error": "Repeated sightings could not be read."}
    assert any(r.exc_info and r.exc_info[0] is RuntimeError for r in caplog.records)


class _Board:
    def __init__(self, port, hub):
        self.port = port
        hub.ingestor.attach(self, self)

    def on_line(self, callback):
        self.receive = callback

    def parse_line(self, line):
        return self.event

    def send(self, kind, **data):
        self.event = ParsedEvent(event_type=kind, data=data, raw="raw-marker")
        self.receive("raw-marker")


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(wall=299, time=lambda: clock.wall, monotonic=time.monotonic)
    monkeypatch.setattr(target_ingest, "time", clock)
    monkeypatch.setattr(web, "time", clock)
    return clock


def test_only_board_sightings_count_and_names_must_be_whole(runtime, monkeypatch, clock):
    hub, tracker = runtime.hub, runtime.tracker
    observe = Mock(wraps=tracker.observe)
    monkeypatch.setattr(tracker, "observe", observe)
    first, second = _Board("port-a", hub), _Board("port-b", hub)
    first.send("ble_found", mac=ADDRESS, name="Ta", name_incomplete=True)
    first.send("client_found", client_mac=ADDRESS.upper(), ap_mac="02:cc:00:00:00:01")
    assert hub.feed.idle(10)
    assert observe.call_count == 2
    assert [hit.label for hit in tracker.tails(clock.wall, 0)] == ["", ""]
    with monkeypatch.context() as labels:
        labels.setattr(oui, "lookup_vendor", lambda address: "Maker")
        rows = runtime.client.get("/api/tails?min_persistence=0").json
        assert [(r["device"], r["label"]) for r in rows] == [(BLE, "Maker"), (CLIENT, "Maker")]

    clock.wall = 300
    second.send("client_found", client_mac=ADDRESS)
    second.send("ble_found", mac=ADDRESS, name="Tag")
    first.send("ble_found", mac=ADDRESS, name="Cut", name_incomplete=True)
    second.send("ble_found", mac=ADDRESS)
    first.send("ap_found", bssid=ADDRESS)
    first.send("rogue_ap", bssid=ADDRESS)
    first.send("ap_found", run=1, index=2, ssid="Listed")
    first.send("ble_observation", label="Unknown", rssi=-42, format="live", addressable=False)
    first.send("probe_request", mac=ADDRESS)
    first.event = TextLine(text="hello", kind=LineKind.INFO)
    first.receive("raw-marker")
    assert hub.feed.idle(10)
    assert observe.call_count == 6
    assert "raw-marker" not in repr(tracker.tails(clock.wall, 0))
    monkeypatch.setattr(oui, "lookup_vendor", lambda address: "")
    expected = [{"device": BLE, "label": "Tag", "persistence": 0.5, "windows": 2},
                {"device": CLIENT, "label": ADDRESS, "persistence": 0.5, "windows": 2}]
    for query in ("", "?min_persistence=0", "?min_persistence=0.5"):
        assert runtime.client.get("/api/tails" + query).json == expected
    assert runtime.client.get("/api/tails?min_persistence=1").json == []
    with runtime.app.app_context():
        rows = wire_diagnostics._feed()["handlers"]
    state, = (s for s in hub.feed.handlers() if s.name == "tail tracker")
    assert state.calls == 6 and state.failed == 0
    assert dict(asdict(state), at_close="drop") in rows


def test_tails_requires_login_and_one_finite_minimum(runtime):
    assert runtime.app.test_client().get("/api/tails").status_code == 401
    for value in ("", "nan", "inf", "-inf", "invalid", "-0.01", "1.01", "0&min_persistence=1"):
        response = runtime.client.get("/api/tails?min_persistence=" + value)
        assert response.status_code == 400


@pytest.mark.parametrize("stage", ["register", "app"])
def test_startup_failure_closes_the_feed(build, monkeypatch, stage):
    workers = []

    def fail(*args, **kwargs):
        workers.extend(_workers())
        raise RuntimeError("cannot start")

    if stage == "app":
        monkeypatch.setattr(web, "create_app", fail)
    else:
        monkeypatch.setattr(tail_detect, "listen_for_tails", fail)
    with pytest.raises(RuntimeError, match="cannot start"):
        build()
    assert len(workers) == (1 if stage == "app" else 0)
    for worker in workers:
        worker.join(10)
    assert not _workers()


def _heard(wall, seq=1, session=1):
    return Heard(session=session, seq=seq, port=f"port-{session}", firmware="fake",
                 link=Link.WIRED, at=9000.0 + seq, wall=wall)


def test_delayed_delivery_counts_receipt_windows_and_leaves_other_readers_free(monkeypatch):
    tracker = PersistenceTracker()
    entered, release, later = threading.Event(), threading.Event(), threading.Event()
    take = tracker.take

    def held(event, heard):
        entered.set()
        assert release.wait(10)
        take(event, heard)

    def other(event, heard):
        if heard.seq == 3:
            later.set()

    monkeypatch.setattr(tracker, "take", held)
    feed = EventFeed()
    feed.open(1)
    try:
        register = Mock(wraps=feed.on)
        monkeypatch.setattr(feed, "on", register)
        listener = tail_detect.listen_for_tails(feed, tracker)
        register.assert_called_once_with(held, BleSeen, ClientSeen, name="tail tracker",
                                         queue=4096, at_close=AtClose.DROP, raw=False)
        feed.on(other, BleSeen, name="independent", queue=3, at_close=AtClose.DROP)
        event = typed("ble_found", {"mac": ADDRESS, "name": "Tag"})
        feed.publish(event, _heard(299), "")
        assert entered.wait(10)
        feed.publish(event, _heard(300, 2), "")
        feed.publish(event, _heard(301, 3), "")
        assert later.wait(10)
        assert listener.state().waiting == 2
        assert tracker.tails(905, 0) == []
        release.set()
        assert feed.idle(10)
        assert listener.state().failed == 0
        assert tracker.tails(905) == [tail_detect.TailHit(BLE, "Tag", 0.5, 2)]
        assert tracker.tails(1205) == []
        assert tracker.tails(1205, 0) == [tail_detect.TailHit(BLE, "Tag", 0.25, 1)]
        assert tracker.tails(1505, 0) == []
        assert BLE not in tracker._label
    finally:
        release.set()
        assert feed.shutdown().wait(10)


def test_advancing_windows_expire_names_without_reads(monkeypatch):
    tracker = PersistenceTracker(window_seconds=10, num_windows=2)
    prune = Mock(wraps=tracker.prune)
    monkeypatch.setattr(tracker, "prune", prune)
    ble = typed("ble_found", {"mac": ADDRESS, "name": "Tag"})
    client = typed("client_found", {"mac": ADDRESS})
    tracker.take(ble, _heard(9))
    tracker.take(ble, _heard(10, session=2))
    tracker.take(ble, _heard(11))
    tracker.take(ble, _heard(9))
    assert tracker.score(BLE, 9) == 0.5
    assert tracker.score(BLE, 11) == 1
    tracker.take(client, _heard(30))
    assert [c.args for c in prune.call_args_list] == [(9,), (10,), (9,), (30,)]
    assert BLE not in tracker._seen and BLE not in tracker._label
    tracker.take(ble, _heard(31))
    tracker.add_ignore(BLE)
    tracker.take(ble, _heard(32))
    assert BLE not in tracker._seen and BLE not in tracker._label
    with pytest.raises(TypeError):
        tracker.take(TextLine(text="hello", kind=LineKind.INFO), _heard(35))


def test_clock_correction_resumes_expiry_without_reads(monkeypatch):
    tracker = PersistenceTracker(window_seconds=10, num_windows=2)
    prune = Mock(wraps=tracker.prune)
    monkeypatch.setattr(tracker, "prune", prune)
    for i, wall in enumerate((86430, 31, 45, 61)):
        address = f"02:ab:00:00:00:{i:02x}"
        tracker.take(typed("ble_found", {"mac": address, "name": f"Tag {i}"}), _heard(wall))

    assert tracker._seen == {"ble:02:ab:00:00:00:00": {8643}, "ble:02:ab:00:00:00:03": {6}}
    assert tracker._label == {"ble:02:ab:00:00:00:00": "Tag 0", "ble:02:ab:00:00:00:03": "Tag 3"}
    assert [c.args for c in prune.call_args_list] == [(86430,), (31,), (45,), (61,)]


def test_clock_changes_match_pruning_before_each_observation():
    tracker = PersistenceTracker(window_seconds=10, num_windows=2)
    expected = PersistenceTracker(window_seconds=10, num_windows=2)
    walls = (9, 10, 11, 9, 30, 86430, 31, 45, 44, 61, 59, 60, 200, 100, 101, 139, 140, 5, 141)
    for i, wall in enumerate(walls):
        address = f"02:ab:00:00:00:{i % 5:02x}"
        name = f"Tag {i}" if i % 2 else ""
        tracker.take(typed("ble_found", {"mac": address, "name": name}), _heard(wall))
        expected.prune(wall)
        expected.observe("ble:" + address, wall, name)
        assert tracker._seen == expected._seen
        assert tracker._label == expected._label


def test_one_window_prunes_once(monkeypatch):
    tracker = PersistenceTracker()
    prune = Mock(wraps=tracker.prune)
    monkeypatch.setattr(tracker, "prune", prune)
    ble = typed("ble_found", {"mac": ADDRESS})
    tracker.take(ble, _heard(86430))
    for seq in range(500):
        tracker.take(ble, _heard(seq // 2, seq + 2))
    assert [call.args for call in prune.call_args_list] == [(86430,), (0,)]


def test_add_ignore_holds_tracker_lock_during_removal(monkeypatch):
    tracker = PersistenceTracker()
    tracker.observe(BLE, 9, "Tag")
    lock = threading.Lock()
    monkeypatch.setattr(tracker, "_lock", lock)

    class IgnoreSet(set):
        def add(self, device):
            assert lock.locked()
            super().add(device)

    class TrackedDict(dict):
        def pop(self, device, *default):
            assert lock.locked()
            return super().pop(device, *default)

    tracker.ignore = IgnoreSet()
    tracker._seen = TrackedDict(tracker._seen)
    tracker._label = TrackedDict(tracker._label)
    tracker.add_ignore(BLE)
    assert not lock.locked()
    assert BLE in tracker.ignore and BLE not in tracker._seen and BLE not in tracker._label


def test_feed_counts_failed_call_then_delivers_the_next(monkeypatch):
    tracker = PersistenceTracker()
    observe = tracker.observe

    def fail_once(*args, **kwargs):
        monkeypatch.setattr(tracker, "observe", observe)
        raise RuntimeError("failed observation")

    monkeypatch.setattr(tracker, "observe", fail_once)
    feed = EventFeed()
    feed.open(1)
    try:
        listener = tail_detect.listen_for_tails(feed, tracker)
        event = typed("client_found", {"client_mac": ADDRESS})
        feed.publish(event, _heard(299), "")
        feed.publish(event, _heard(300, 5), "")
        assert feed.idle(10)
        state = listener.state()
        assert (state.calls, state.failed, state.dropped) == (2, 1, 0)
        assert tracker.score(CLIENT, 300) == 0.25
    finally:
        assert feed.shutdown().wait(10)


def test_two_boards_share_one_client_score(runtime, clock):
    first = _Board("port-a", runtime.hub)
    first.send("client_found", client_mac=ADDRESS.upper())
    assert runtime.hub.feed.idle(10)
    runtime.hub.ingestor.detach(first)
    clock.wall = 300
    second = _Board("port-b", runtime.hub)
    second.send("client_found", client_mac=ADDRESS)
    assert runtime.hub.feed.idle(10)
    assert runtime.tracker.score(CLIENT, clock.wall) == 0.5
    assert [row["device"] for row in runtime.client.get("/api/tails").json] == [CLIENT]
    for wall in (600, 900):
        clock.wall = wall
        second.send("client_found", client_mac=ADDRESS)
        assert runtime.hub.feed.idle(10)
    assert runtime.client.get("/api/tails?min_persistence=1").json == [
        {"device": CLIENT, "label": ADDRESS, "windows": 4, "persistence": 1.0}]


def test_a_read_keeps_one_snapshot_while_a_board_reports_another_device(monkeypatch):
    tracker = PersistenceTracker()
    tracker.observe(BLE, 299, "Tag")
    feed = EventFeed()
    feed.open(1)
    entered = threading.Event()
    score = tracker.score
    take = tracker.take

    def arriving(event, heard):
        entered.set()
        take(event, heard)

    def during_read(device, now):
        feed.publish(typed("client_found", {"mac": ADDRESS}), _heard(300), "")
        assert entered.wait(10)
        return score(device, now)

    monkeypatch.setattr(tracker, "take", arriving)
    monkeypatch.setattr(tracker, "score", during_read)
    try:
        tail_detect.listen_for_tails(feed, tracker)
        assert tracker.tails(300, 0) == [tail_detect.TailHit(BLE, "Tag", 0.25, 1)]
        assert feed.idle(10)
        assert score(CLIENT, 300) == 0.25
    finally:
        assert feed.shutdown().wait(10)


def test_only_valid_unnamed_device_keys_use_the_offline_vendor(monkeypatch):
    lookup = Mock(return_value="")
    monkeypatch.setattr(oui, "lookup_vendor", lookup)
    for key, label in (("other", "mine"), ("ble:short", ""), ("other:" + ADDRESS, ""),
                       (BLE, "Headphones")):
        assert tail_detect.tail_label(tail_detect.TailHit(key, label, 1, 4)) == label
    lookup.assert_not_called()
    hit = tail_detect.TailHit("client:" + ADDRESS.upper(), "", 1, 4)
    assert tail_detect.tail_label(hit) == ADDRESS
    lookup.assert_called_once()


def test_score_is_fraction_of_recent_windows_seen():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2):
        t.observe("aa:bb", b * W + 5)
    now = 3 * W + 5
    assert t.score("aa:bb", now) == 0.75


def test_tails_applies_threshold_and_sorts_strongest_first():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2, 3):
        t.observe("A", b * W + 5)
    for b in (2, 3):
        t.observe("B", b * W + 5)
    t.observe("C", 3 * W + 5)
    hits = t.tails(3 * W + 5, min_persistence=0.5)
    assert [h.device for h in hits] == ["A", "B"]
    assert hits[0].persistence == 1.0 and hits[0].windows == 4


def test_ignore_list_devices_are_never_scored():
    t = PersistenceTracker(window_seconds=W, num_windows=4, ignore={"me"})
    t.observe("me", 5)
    assert t.score("me", 5) == 0.0
    assert t.tails(3 * W + 5, min_persistence=0.0) == []


def test_add_ignore_drops_an_already_tracked_device():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2, 3):
        t.observe("A", b * W + 5)
    t.add_ignore("A")
    assert t.tails(3 * W + 5, min_persistence=0.5) == []


def test_prune_drops_stale_windows():
    t = PersistenceTracker(window_seconds=W, num_windows=2)
    t.observe("A", 0 * W + 5)          # bucket 0 (stale)
    t.observe("A", 5 * W + 5)          # bucket 5
    t.prune(5 * W + 5)
    assert t.score("A", 5 * W + 5) == 0.5


def test_tails_to_alerts_emits_alert_only_for_flagged_tails():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2, 3):
        t.observe("A", b * W + 5)
    for b in (2, 3):
        t.observe("B", b * W + 5)
    t.observe("C", 3 * W + 5)
    m = MetricsModel()
    tails_to_alerts(t, m, 3 * W + 5, min_persistence=0.5)
    assert m.latest("A", ReadingKind.ALERT) is not None
    assert m.latest("B", ReadingKind.ALERT) is not None
    assert m.latest("C", ReadingKind.ALERT) is None
    a = m.latest("A", ReadingKind.ALERT)
    assert a.extra.get("tail") is True and a.extra.get("windows") == 4
    assert "possible tail" in a.label


def test_tails_to_alerts_skips_ignored_devices():
    t = PersistenceTracker(window_seconds=W, num_windows=4, ignore={"me"})
    for b in (0, 1, 2, 3):
        t.observe("me", b * W + 5)
    m = MetricsModel()
    tails_to_alerts(t, m, 3 * W + 5, min_persistence=0.5)
    assert m.latest("me", ReadingKind.ALERT) is None
