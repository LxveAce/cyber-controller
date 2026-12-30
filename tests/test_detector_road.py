import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from src.core.alerts.dragon import DragonLink
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.quiet_hours import DEFAULT_HOURS
from src.core.drive import board_feed
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder, drive_evidence, latest_alerts
from src.core.drive.store import SessionStore
from src.core.field.alert import Alert
from src.core.field.hub import FieldHub
from src.protocols import get_protocol
from src.protocols.drone_mesh import DroneFound, DroneMeshProtocol
from src.protocols.events import TextLine
from src.ui.web.workspace.handlers.alert_switch import _Delivery
from tests.test_board_road import HEARD
from tests.test_drone_mesh_protocol import _FULL, _HEARTBEAT
from tests.test_feed_tap import PATIENCE, PORT, FakeConnection, listen, settle
from tests.test_feed_tap import rig as rig

DRONE = "Drone: aa:bb:cc:dd:ee:ff RSSI:0"
FIX = " https://maps.google.com/?q=37.774929,-122.419418"
PILOT = "Pilot:" + FIX


@pytest.fixture
def board(rig):
    reader, wire = rig.wire(DroneMeshProtocol(), FakeConnection())
    hub = FieldHub()
    rows = {name: [] for name in ("detector", "observation", "frame", "alert")}
    for name, received in rows.items():
        hub.subscribe(name, received.append)
    devices = SimpleNamespace(list_connected=lambda: [wire])
    source = board_feed.BoardSource(reader, hub, devices)
    yield SimpleNamespace(reader=reader, wire=wire, hub=hub, source=source, **rows)
    source.stop()
    assert hub.callback_errors == 0


def test_one_usb_report_reaches_only_the_detector_channel(board, rig):
    inbox = listen(board.reader.feed, DroneFound)
    old = []
    board.reader.add_event_observer(lambda event, port: old.append(event))
    assert board.source.start("drive", {"ports": [PORT]})["running"]
    board.wire.feed(_FULL)
    settle(board.reader.feed)
    event, heard = inbox.only()
    assert len(old) == 1 and old[0].event is event
    assert rig.pool.count == 0
    assert not board.observation and not board.frame and not board.alert
    assert len(board.detector) == 1
    report, = board.detector
    assert re.fullmatch("drone-[0-9a-f]{32}", report.id)
    assert report.to_json() == dict(
        id=report.id, time_utc=heard.wall, first_seen=heard.wall, last_seen=heard.wall,
        category="drone", label="Drone", confidence="high", priority=3, count=1,
        transport="drone-mesh", key=PORT + ":drone", rssi_peak=-63,
        sources=[dict(family="board", id=PORT, via="", hops=None, air=False)],
        evidence=["Remote ID reported by the detector board. "
                  "Identity and position are self-reported."],
        name="", vendor="", incident="", receiver=None, state="new", session_id="drive")
    assert Alert.from_json(json.loads(json.dumps(report.to_json()))) == report


def test_mesh_continuations_are_decided_without_loss(board):
    board.source.start("survey", {})
    for line in (_HEARTBEAT, "noise", PILOT, DRONE + FIX, PILOT, PILOT, DRONE, DRONE):
        board.wire.feed(line)
    settle(board.reader.feed)
    assert board.source._run.decided == 5
    status = board.source.stop()
    assert status["lost"] == status["dropped"] == 0
    assert [(r.rssi_peak, r.confidence, r.priority) for r in board.detector] == [
        (0, "high", 3), (0, "medium", 2), (0, "medium", 2)]
    assert len({r.id for r in board.detector}) == 3
    assert {r.key for r in board.detector} == {PORT + ":drone"}
    assert not board.observation and not board.frame and not board.alert


def test_usb_missing_zero_out_of_range_and_private_text(board):
    board.source.start("drive", {})
    for extra in ({}, {"rssi": 0}, {"rssi": -129}, {"rssi": 128},
                  {"basic_id": "private\0" * 500, "rssi": -50}, {"rssi": -61}):
        board.wire.feed(json.dumps(dict(mac="private-mac", **extra)))
    settle(board.reader.feed)
    assert [r.rssi_peak for r in board.detector] == [None] * 4 + [-50, -61]
    assert [r.priority for r in board.detector] == [2, 2, 2, 2, 3, 2]
    assert "private" not in repr(board.detector)
    assert board.source.stop()["dropped"] == 0


def test_whole_port_and_firmware_checked_before_publication(board):
    board.reader.feed.open(100)
    board.source.start("drive", {})
    event = DroneMeshProtocol().parse_line(_FULL)
    stamp = replace(HEARD, session=100, firmware="drone-mesh", port=PORT)
    for heard in (replace(stamp, firmware="other"), replace(stamp, port="x" * 58),
                  replace(stamp, port="x" * 59), replace(stamp, port="bad\0port"), stamp):
        board.reader.feed.publish(event, heard, "")
    settle(board.reader.feed)
    assert board.source._run.decided == 5
    status = board.source.stop()
    assert status["dropped"] == 2 and status["lost"] == 0
    assert [r.key for r in board.detector] == ["x" * 58 + ":drone", PORT + ":drone"]


def test_dragon_and_text_readers_keep_their_own_paths(board):
    board.source.start("drive", {})
    link = DragonLink(board.reader, None, board.hub)
    texts = listen(board.reader.feed, TextLine)
    try:
        for name in ("raw", "meshtastic"):
            wire = FakeConnection(name)
            board.reader.attach(wire, get_protocol(name))
            wire.feed(_FULL)
            wire.feed(DRONE)
        wire = FakeConnection("link")
        board.reader.attach(wire, get_protocol("dragon-detector"))
        wire.feed("BADGE_INFO v1")
        wire.feed("ALERT Unsupported: private / -52 dBm / private")
        wire.feed("ALERT Drone / Remote ID: private / -52 dBm / Drone frame reported")
        board.wire.feed(_FULL)
        settle(board.reader.feed)
        assert [r.text for r in texts.records] == [_FULL, DRONE] * 2
        assert link.status()["unknown"] == 1 and link.status()["versions"] == {"link": "v1"}
        assert [r.transport for r in board.detector] == ["dragon", "drone-mesh"]
        assert not board.observation and not board.frame and not board.alert
    finally:
        link.close()


def test_passive_selected_reconnected_and_automatic_inputs(board):
    board.source.start(None, {})
    board.wire.feed(_FULL)
    settle(board.reader.feed)
    assert board.source._run.decided == 0
    board.source.stop()
    inbox = listen(board.reader.feed, DroneFound)
    assert not board.source.start("drive", {"ports": ["absent"]})["ok"]
    board.source.start("drive", {"ports": [PORT]})
    assert board.source.start("other", {})["session_id"] == "drive"
    other = FakeConnection("other")
    board.reader.attach(other, DroneMeshProtocol())
    other.feed(_FULL)
    board.wire.feed(_FULL)
    settle(board.reader.feed)
    board.reader.detach(board.wire)
    board.wire.feed(_FULL)
    event, heard = inbox.got[-1]
    board.reader.feed.publish(event, heard, "")
    board.reader.attach(board.wire, DroneMeshProtocol())
    board.wire.feed(_FULL)
    assert board.source.stop()["lost"] == 1
    assert board.source.stop()["lost"] == 1
    board.wire.feed(_FULL)
    board.source.start("next", {})
    other.feed(_FULL)
    board.wire.feed(_FULL)
    assert board.source.stop()["lost"] == 0
    assert [(r.session_id, r.sources[0].id) for r in board.detector] == [
        ("drive", PORT), ("drive", PORT), ("next", "other"), ("next", PORT)]


@pytest.mark.parametrize("stage", ["conversion", "handoff", "drain"])
def test_stop_accounts_for_the_call_in_progress_and_the_mailbox(board, monkeypatch, stage):
    entered, release = Event(), Event()
    convert = board_feed._detector

    def hold(*args):
        entered.set()
        assert release.wait(PATIENCE)
        if stage == "conversion":
            return convert(*args)

    if stage == "conversion":
        monkeypatch.setattr(board_feed, "_detector", hold)
    else:
        board.hub.subscribe("detector", hold)
    if stage != "drain":
        monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0)
    board.source.start("drive", {})
    with ThreadPoolExecutor(1) as pool:
        try:
            board.wire.feed(DRONE)
            assert entered.wait(PATIENCE)
            if stage == "drain":
                board.wire.feed(PILOT)
                board.wire.feed(_FULL)
                pending = pool.submit(board.source.stop)
            else:
                for _ in range(2049):
                    board.wire.feed(DRONE)
                state, = board.reader.feed.handlers()
                assert (state.waiting, state.dropped) == (2048, 1)
                status = board.source.stop()
                assert status["lost"] == 2049 + (stage == "conversion")
                assert status["settling"] == (stage == "handoff")
        finally:
            release.set()
        if stage == "drain":
            status = pending.result(PATIENCE)
            assert status["lost"] == status["dropped"] == 0
            assert board.source._run.decided == 3
    settle(board.reader.feed)
    assert board.source.status()["ok"]
    assert len(board.detector) == {"conversion": 0, "handoff": 1, "drain": 2}[stage]


@pytest.mark.parametrize("mode", ["default", "all", "local", "paused"])
def test_drive_reopens_originals_separately_from_notices(board, tmp_path, mode):
    store = SessionStore(tmp_path)
    saved = store.create("live", "Reports")
    recorder = DriveRecorder(store, saved, None, {}, None)
    board.hub.subscribe("alert", recorder.on_alert)
    settings = {"quiet_hours": DEFAULT_HOURS}
    if mode != "default":
        settings["categories"] = ["drone"]
    watch = DriveWatch(board.hub, lambda: {"alerts": settings}, tmp_path, front=Front(store, None, ""))
    processed = Event()
    seen = []
    try:
        assert watch.start(saved.id)["ok"]
        deliver = _Delivery(watch, mode) if mode in ("local", "paused") else watch._process

        def process(channel, item):
            deliver(channel, item)
            seen.append(item)
            if len(seen) == 2:
                processed.set()

        watch._process = process
        board.source.start(saved.id, {})
        board.wire.feed(_FULL)
        settle(board.reader.feed)
        board.hub.publish("detector", replace(board.detector[0], session_id="other"))
        board.wire.feed(_FULL)
        settle(board.reader.feed)
        assert processed.wait(PATIENCE)
        assert board.source._run.decided == 2
    finally:
        watch.stop()
        board.source.stop()
        recorder.finish(keep=True)
    assert not watch.errors
    assert seen == [r for r in board.detector if r.session_id == saved.id]
    assert len({r.id for r in seen}) == 2
    reopened = SessionStore(tmp_path)
    originals = list(drive_evidence(Front(reopened, None, ""), saved.id).entries())
    assert originals == ([] if mode == "default" else seen)
    notices = latest_alerts(Front(reopened, None, ""), saved.id)
    assert len(notices) == len(watch.feed().rows) == int(mode == "all")
    assert {r.id for r in board.alert} == {r.id for r in notices}
    if notices:
        assert notices[0].count == 2 and notices[0].id not in {r.id for r in originals}
