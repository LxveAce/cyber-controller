from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from random import Random
from threading import Barrier, Event
from time import time
from types import SimpleNamespace

import pytest

from src.core.alerts import finder
from src.core.drive import board_feed, service
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.observe.bridge import typed
from src.core.observe.feed import AtClose, Closing, EventFeed, Heard, Link, Listening
from src.protocols.dragon_detector import NAME as DRAGON
from src.protocols.lxveos import LxveOSProtocol
from src.protocols.quartermaster_node import NAME as QUARTERMASTER

MAC = "02:00:00:00:00:AB"
AP = dict(bssid=MAC, ssid="test", channel=6, rssi=-42, encryption="WPA2")
CLIENT = dict(client_mac=MAC, rssi=-57)
BLE = dict(mac=MAC, name="watch", rssi=-50, type="random")
REPORT = dict(label="tag", addressable=False, format="live", rssi=-60)

HEARD = Heard(session=1, seq=9, port="board", firmware="test", link=Link.WIRED,
              at=55.0, wall=123.5)
BASE = Observation(
    kind="wifi", address=MAC, address_type="", name="", name_hex=None, auth="", auth_raw=None,
    channel=None, frequency_mhz=None, band="", rssi=-57, rssi_estimated=False, flags=None,
    mfgr_id=None, rcois="", heard_at=100.0, received_at=100.0, lat=None, lon=None, alt_m=None,
    accuracy_m=None, source=SourceRef("board", "board", via="", hops=None, air=False), session_id="drive",
    seq=None, advertisement_hex=None, label=None,
)
OLD_AP = replace(BASE, name="test", auth="WPA2", channel=6, rssi=-42)
OLD_BLE = replace(BASE, kind="ble", name="watch", address_type="random", rssi=-50)
OLD_REPORT = replace(BASE, kind="ble", name="tag", label="tag", address=None, rssi=-60)


class BoardInput:
    def __init__(self):
        self.feed = EventFeed()
        self.feed.open(1)
        self.sequence = 0

    def publish(self, kind, data, port="board", *, firmware="test", wall=None):
        self.sequence += 1
        heard = replace(HEARD, port=port, seq=self.sequence, firmware=firmware,
                        wall=time() if wall is None else wall)
        self.feed.publish(typed(kind, data), heard, "")
        assert self.feed.idle(5)


@contextmanager
def board_rows(session_id):
    inputs = BoardInput()
    hub = FieldHub()
    rows = []
    hub.subscribe("observation", rows.append)
    source = board_feed.BoardSource(inputs, hub)
    source.start(session_id, {})
    try:
        yield inputs, rows
    finally:
        source.stop()


@pytest.fixture
def road():
    feed = EventFeed()
    feed.open(1)
    hub = FieldHub()
    rows = []
    hub.subscribe("observation", rows.append)
    source = board_feed.BoardSource(
        SimpleNamespace(feed=feed), hub,
        SimpleNamespace(list_connected=lambda: [SimpleNamespace(port="board")]),
    )
    yield SimpleNamespace(source=source, feed=feed, hub=hub, rows=rows)
    feed.shutdown()


def receive(road, kind, data):
    road.source.start("drive", {})
    road.feed.publish(typed(kind, data), HEARD, "private-marker")
    assert road.feed.idle(2)
    assert road.feed.handlers()[0].failed == 0
    return road.rows


@pytest.mark.parametrize("kind, data, old", [
    ("ap_found", AP, OLD_AP),
    ("client_found", CLIENT, BASE),
    ("ble_found", BLE, OLD_BLE),
    ("ble_observation", REPORT, OLD_REPORT),
    ("ap_found", dict(AP, name_incomplete=True), replace(OLD_AP, name="")),
])
def test_board_rows_keep_their_fields_and_use_the_readers_clock(road, kind, data, old):
    rows = receive(road, kind, data)
    assert rows == [replace(old, received_at=HEARD.wall, heard_at=HEARD.wall)]
    assert "private-marker" not in repr(rows)


@pytest.mark.parametrize("kind, data, old, expected", [
    pytest.param("ap_found", dict(AP, ssid="x" * 65), replace(OLD_AP, name="x" * 64),
                 replace(OLD_AP, name=""), id="omit-cut-network-name"),
    pytest.param("ble_found", dict(BLE, name="x" * 65, label="tag"),
                 replace(OLD_BLE, name="x" * 64, label="tag"),
                 replace(OLD_BLE, name="tag", label="tag"), id="prefer-label-to-cut-name"),
    pytest.param("ble_found", dict(BLE, label="x" * 65), replace(OLD_BLE, label="x" * 64),
                 OLD_BLE, id="omit-cut-device-label"),
    pytest.param("ble_observation", dict(REPORT, label="x" * 65),
                 replace(OLD_REPORT, name="x" * 64, label="x" * 64), None,
                 id="refuse-cut-report-label"),
    pytest.param("ap_found", dict(AP, encryption="W" * 161), ValueError("invalid Observation.auth"),
                 replace(OLD_AP, auth=""), id="keep-sighting-with-unknown-security"),
    pytest.param("ap_found", dict(AP, encryption=3), ValueError("invalid Observation.auth"),
                 replace(OLD_AP, auth="3"), id="keep-numeric-security-as-text"),
])
def test_intended_change_from_the_dictionary_reader(road, kind, data, old, expected):
    rows = receive(road, kind, data)
    assert [replace(row, heard_at=100.0, received_at=100.0) for row in rows] != [old]
    if expected is None:
        assert rows == []
        assert road.source.status()["dropped"] == 1
    else:
        assert rows == [replace(expected, received_at=HEARD.wall, heard_at=HEARD.wall)]


def test_board_fields_reach_the_recorder_whole(road):
    ap, = receive(road, "ap_found", dict(bssid=MAC.replace(":", "-"), ch=11, band="2.4",
                                        encryption="W" * 160))
    assert (ap.address, ap.channel, ap.band, ap.auth, ap.rssi) == (MAC, 11, "2.4", "W" * 160, None)
    _, device = receive(road, "ble_found", dict(BLE, company=123, type="unknown"))
    assert (device.mfgr_id, device.address_type) == (123, "")


def test_invalid_readings_and_truncated_reports_are_refusals(road):
    for data in (dict(AP, rssi=1), dict(AP, channel=234)):
        assert not receive(road, "ap_found", data)
    assert not receive(road, "ble_observation", dict(REPORT, label_truncated=True))
    assert road.source.status()["dropped"] == 3
    assert road.source.stop() == dict(stopped(), dropped=3)


def test_only_selected_board_sightings_reach_the_hub(road):
    road.source.start("drive", {"ports": ["board"]})
    for heard in (replace(HEARD, firmware=DRAGON), replace(HEARD, firmware=QUARTERMASTER),
                  replace(HEARD, port="other")):
        road.feed.publish(typed("ap_found", AP), heard, "")
    road.feed.publish(typed("rogue_ap", AP), HEARD, "")
    assert road.feed.idle(2)
    assert not road.rows and road.source.status()["dropped"] == 0
    assert road.feed.handlers()[0].failed == 0
    assert road.source.stop() == stopped()


def test_listening_exists_only_while_running(road):
    assert not road.feed.handlers()
    assert road.source.stop() == stopped()
    road.source.start("drive", {})
    state, = road.feed.handlers()
    assert (state.name, state.queue, state.at_close, state.raw) == (
        "drive road", 2048, AtClose.DRAIN, False,
    )
    assert road.source.stop() == stopped()
    assert not road.feed.handlers()


def stopped(lost=0, settling=False):
    return dict(ok=not settling, reason="A board row was still being saved." if settling else "",
                running=False, session_id=None, dropped=0, ports=None, lost=lost, settling=settling)


def send(road, count=1):
    event = typed("ap_found", AP)
    for i in range(count):
        road.feed.publish(event, replace(HEARD, seq=i + 1), "")


@contextmanager
def held_reader(road):
    entered, release = Event(), Event()

    def hold(item):
        entered.set()
        assert release.wait(10)

    road.hub.subscribe("observation", hold)
    road.source.start("drive", {})
    try:
        send(road)
        assert entered.wait(2)
        yield release
    finally:
        release.set()
        assert road.feed.idle(3)
        assert not road.hub.callback_errors


def test_publisher_can_fill_the_mailbox_while_a_reader_waits(road):
    with held_reader(road):
        send(road, 2049)
        state, = road.feed.handlers()
        assert state.waiting == 2048 and state.dropped == road.source.status()["lost"] == 1
    assert road.source.stop() == stopped(1)
    assert len(road.rows) == 2049


def test_stop_drains_waiting_rows_to_the_recorder(road, tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "test")
    recorder = DriveRecorder(store, session, None, {"row_policy": "full"}, None)
    road.source.start(session.id, {})
    road.hub.subscribe("observation", recorder.on_observation)
    try:
        with ThreadPoolExecutor(1) as pool, held_reader(road) as release:
            send(road, 5)
            assert road.feed.handlers()[0].waiting == 5
            result = pool.submit(road.source.stop)
            release.set()
            assert result.result(2) == stopped()
            assert recorder.counters()["wifi"] == 6
    finally:
        saved = recorder.finish(True)
    assert saved.counts["rows"] == 6 and not saved.warnings


def test_full_mailbox_counts_evictions_and_unstarted_rows(road, monkeypatch):
    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0.05)
    with held_reader(road):
        send(road, 2051)
        assert road.source.status()["lost"] == 3
        assert road.source.stop() == stopped(2051, True)
        assert road.feed.handlers()[0].lost == 2048
    assert road.source.status() == stopped(2051)
    assert road.source.start("next", {})["lost"] == 0
    assert road.source.stop() == stopped()


def test_stop_counts_and_fences_a_conversion_at_the_deadline(road, monkeypatch):
    entered, release = Event(), Event()
    convert = board_feed._observation

    def hold(*args):
        entered.set()
        assert release.wait(10)
        return convert(*args)

    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0.05)
    monkeypatch.setattr(board_feed, "_observation", hold)
    road.source.start("drive", {})
    try:
        send(road)
        assert entered.wait(2)
        assert road.source.stop() == stopped(1)
        assert road.source.start("next", {})["lost"] == 0
    finally:
        release.set()
    assert road.feed.idle(2)
    assert not road.rows
    assert road.source.stop() == stopped()


def test_handoff_at_the_deadline_is_uncertain_and_status_stays_available(road, monkeypatch):
    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0.1)
    with ThreadPoolExecutor(1) as pool, held_reader(road):
        said = pool.submit(road.source.status).result(1)
        assert said["running"] and said["ok"] and not said["settling"]
        assert pool.submit(road.source.stop).result(1) == stopped(settling=True)
        assert pool.submit(road.source.status).result(1) == stopped(settling=True)
    assert road.source.status() == stopped()


def test_concurrent_stops_return_the_same_loss(road, monkeypatch):
    entered = Event()
    calls = []
    close = Listening.close

    def closing(*args, **kwargs):
        entered.set()
        calls.append(args[0])
        return close(*args, **kwargs)

    monkeypatch.setattr(Listening, "close", closing)
    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0.3)
    with ThreadPoolExecutor(2) as pool, held_reader(road):
        send(road, 3)
        first = pool.submit(road.source.stop)
        assert entered.wait(2) and not road.source.running()
        second = pool.submit(road.source.stop)
        assert first.result(2) == second.result(2) == stopped(3, True)
    assert road.source.stop() == stopped(3)
    assert len(calls) == 1


def test_drain_delivers_while_another_thread_holds_source_lock(road):
    with held_reader(road) as release:
        send(road)
        with road.source._lock:
            release.set()
            assert road.source.stop() == stopped()
            assert len(road.rows) == 2


def test_overlong_report_reaches_validation_without_a_partial_identity(road, monkeypatch):
    submitted = []
    validate = Observation.from_json

    def read(row):
        submitted.append((row["name"], row["label"]))
        return validate(row)

    monkeypatch.setattr(Observation, "from_json", read)
    assert not receive(road, "ble_observation", dict(REPORT, label="x" * 65))
    assert submitted == [("", None)]


@pytest.fixture
def recording(road, tmp_path):
    store = SessionStore(tmp_path)
    watch = SimpleNamespace(start=lambda *_: None, stop=lambda: None)
    services = dict(drive_store=store, boards=road.source, alert_watch=watch)
    drive = service.build(SimpleNamespace(hub=road.hub, service=services.get,
                                          load_settings=dict, health=None))
    yield drive, store
    drive.close()


def test_a_late_handoff_cannot_change_the_finished_recording(road, recording, monkeypatch):
    entered, release = Event(), Event()

    def hold(row):
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0.05)
    road.hub.subscribe("observation", hold)
    drive, store = recording
    session = drive.start({"sources": ["boards"]})
    try:
        send(road)
        assert entered.wait(2)
        with pytest.raises(RuntimeError, match=r"^boards did not stop\.$"):
            drive.stop(session.id, keep=False, confirm_discard=True)
        saved = store.load(session.id)
        assert saved.state == "stopped" and saved.counts["dropped"] == saved.counts["rows"] == 0
        assert [w.text for w in saved.warnings] == ["Recording may be incomplete."]
    finally:
        release.set()
        assert road.feed.idle(2)
    assert not road.hub.callback_errors
    assert road.source.status() == stopped()
    assert store.load(session.id) == saved


def test_lxveos_name_bytes_survive_recording_and_keep_finder_on_the_first_device(
        road, tmp_path, monkeypatch):
    now = 100.0
    monkeypatch.setattr(finder, "time", lambda: now)
    first, second = "02:00:00:00:00:14", "02:00:00:00:00:15"
    listener = finder.Finder(road.hub, SimpleNamespace(nearest=lambda _: None))
    listener.start(first)
    store = SessionStore(tmp_path)
    session = store.create("live", "names")
    recorder = DriveRecorder(store, session, None, {"row_policy": "full"}, None)
    road.hub.subscribe("observation", recorder.on_observation)
    road.source.start(session.id, {})
    parser = LxveOSProtocol()
    try:
        for seq, (address, suffix, signal) in enumerate(
                [(first, "ff", -55), (second, "fe", -54), (second, "fe", -53)], 1):
            line = (f"LXVEOS/1 ble addr={address} type=random rssi={signal} "
                    f"name=546167{suffix} company=76")
            parsed = parser.parse_line(line)
            heard = replace(HEARD, seq=seq, firmware=parser.protocol_name, wall=now)
            road.feed.publish(typed(parsed.event_type, parsed.data), heard, line)
            assert road.feed.idle(2)
            now += 7 if seq == 1 else 1
        result = listener.read()
    finally:
        road.source.stop()
        recorder.finish(True)
        listener.close()
    assert not road.hub.callback_errors
    rows = store.read(session.id, "observations", 0, 3).rows
    assert [(row["name"], row["mfgr_id"]) for row in rows] == [("Tag\ufffd", 76)] * 3
    assert [row["name_hex"] for row in rows] == ["546167ff", "546167fe", "546167fe"]
    assert (result["address"], result["moves"]) == (first, 0)


def test_client_channel_is_kept(road):
    client, = receive(road, "client_found", dict(CLIENT, channel=11))
    assert client.channel == 11


def test_connected_excludes_the_detector(road):
    devices = SimpleNamespace(list_connected=lambda: [
        SimpleNamespace(port="board"), SimpleNamespace(port="detector"),
    ])
    parsers = {"board": SimpleNamespace(protocol_name="demo"),
               "detector": SimpleNamespace(protocol_name=DRAGON)}
    source = board_feed.BoardSource(SimpleNamespace(feed=road.feed, parser_for=parsers.get),
                                    road.hub, devices)
    assert source.connected() == ["board"]


def test_stop_clears_selected_ports(road):
    assert road.source.start("drive", {"ports": ["board"]})["ports"] == ("board",)
    assert road.source.stop()["ports"] is None
    assert road.source.status()["ports"] is None


def test_a_listing_without_an_address_is_skipped_only_for_an_eligible_board(road):
    road.source.start("drive", {"ports": ["board"]})
    listed = typed("ap_found", dict(index=1, run=1, ssid="no address"))
    for heard in (HEARD, replace(HEARD, port="other"), replace(HEARD, firmware=DRAGON),
                  replace(HEARD, firmware=QUARTERMASTER)):
        road.feed.publish(listed, heard, "")
    assert road.feed.idle(2)
    assert not road.rows and road.feed.handlers()[0].failed == 0
    assert road.source.status()["dropped"] == 1
    assert road.source.stop() == dict(stopped(), dropped=1)


def test_a_row_in_hand_at_disconnect_counts_as_lost(road):
    road.source.start("drive", {})
    event = typed("ap_found", AP)
    road.feed.close(HEARD.session)
    road.feed.publish(event, HEARD, "")
    assert road.feed.idle(2)
    assert road.feed.handlers()[0].late == 1 and not road.rows
    assert road.source.status()["lost"] == 1
    assert road.source.stop() == stopped(1)


def test_an_unchosen_port_cannot_displace_a_chosen_row(road, monkeypatch):
    monkeypatch.setattr(board_feed, "MAILBOX_SIZE", 1)
    road.source.start("drive", {"ports": ["board"]})
    with held_reader(road):
        road.feed.publish(typed("ap_found", dict(AP, ssid="second")), replace(HEARD, seq=2), "")
        for seq in (3, 4):
            road.feed.publish(typed("ap_found", AP), replace(HEARD, port="other", seq=seq), "")
        assert road.source.status()["lost"] == 0
    assert road.source.stop() == stopped()
    assert [(row.source.id, row.name) for row in road.rows] == [("board", "test"), ("board", "second")]


def test_only_a_wanted_row_can_displace_another_or_count_as_late(road, monkeypatch):
    monkeypatch.setattr(board_feed, "MAILBOX_SIZE", 1)
    result = road.source.start("drive", {"ports": ["board", "missing"]})
    assert result["ports"] == ("board",)
    event = typed("ap_found", AP)
    ignored = [(event, replace(HEARD, port="missing")), (event, replace(HEARD, firmware=DRAGON)),
               (event, replace(HEARD, firmware=QUARTERMASTER)), (typed("rogue_ap", AP), HEARD)]
    with held_reader(road):
        road.feed.publish(event, HEARD, "")
        road.feed.publish(typed("ap_found", dict(AP, ssid="last")), HEARD, "")
        for record, heard in ignored:
            road.feed.publish(record, heard, "")
        assert road.source.status()["lost"] == 1
        road.feed.close(HEARD.session)
        for record, heard in ignored:
            road.feed.publish(record, heard, "")
        road.feed.publish(event, HEARD, "")
        assert road.source.status()["lost"] == 2
    assert road.source.stop() == stopped(2)
    assert [row.name for row in road.rows] == ["test", "last"]


def test_automatic_selection_follows_new_ports_across_sessions(road):
    assert road.source.start("drive", {})["ports"] is None
    for session, port in enumerate(("board", "new", "renamed"), 1):
        if session > 1:
            road.feed.close(session - 1)
            road.feed.open(session)
        road.feed.publish(typed("ap_found", AP), replace(HEARD, session=session, port=port), "")
    assert road.source.stop() == stopped()
    assert [row.source.id for row in road.rows] == ["board", "new", "renamed"]


@pytest.mark.parametrize("point, stored, lost", [
    ("returned", 1, 0), ("between", 0, 1), ("dispatched", 0, 1), ("publishing", 1, 0),
])
def test_saved_loss_at_each_stage_of_one_call(road, recording, monkeypatch, point, stored, lost):
    entered, release = Event(), Event()
    observe = board_feed._Run.observe

    def pause():
        entered.set()
        assert release.wait(10)

    def handler(run, event, heard):
        if point in ("dispatched", "between"):
            pause()
        observe(run, event, heard)
        if point == "returned":
            pause()

    monkeypatch.setattr(board_feed._Run, "observe", handler)
    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0)
    drive, store = recording
    session = drive.start({"sources": ["boards"]})
    run = road.source._run
    if point == "publishing":
        road.hub.subscribe("observation", lambda row: pause())
    if point == "between":
        # Let the handler return just as stop asks the feed for its final count.
        state = Listening.state
        in_flight = Closing.in_flight.fget

        def read(count, obj):
            if run.stopped:
                release.set()
                assert road.feed.idle(5)
            return count(obj)

        monkeypatch.setattr(Closing, "in_flight", property(lambda c: read(in_flight, c)))
        monkeypatch.setattr(Listening, "state", lambda listening: read(state, listening))

    try:
        send(road)
        assert entered.wait(5)
        if point == "publishing":
            with pytest.raises(RuntimeError, match=r"^boards did not stop\.$"):
                drive.stop(session.id, keep=True)
        else:
            drive.stop(session.id, keep=True)
        saved = store.load(session.id)
        assert len(store.read(session.id, "observations", 0, 2).rows) == stored
        assert (saved.counts["rows"], saved.counts["dropped"]) == (stored, lost)
        if point == "between":
            assert release.is_set()
        assert run.listening.state().calls == 1
        assert run.unsettled == (point == "publishing")
        if point == "publishing":
            assert any(w.text == "Recording may be incomplete." for w in saved.warnings)
    finally:
        release.set()
        assert road.feed.idle(5)
    assert run.listening.state().calls == 1
    assert store.load(session.id) == saved
    assert road.source.status() == stopped(lost)


def test_a_draining_passive_capture_refuses_start_but_answers_status(road, monkeypatch):
    entered = Event()
    close = Listening.close

    def closing(listening, deadline):
        entered.set()
        return close(listening, deadline)

    monkeypatch.setattr(Listening, "close", closing)
    road.source.start(None, {})
    with ThreadPoolExecutor(2) as pool, held_reader(road) as release:
        send(road, 2)
        result = pool.submit(road.source.stop)
        assert entered.wait(2)
        assert not pool.submit(road.source.status).result(2)["running"]
        start = road.source.start("next", {})
        assert start == dict(ok=False, reason="Board input is still stopping.")
        release.set()
        assert result.result(2) == stopped()
    assert len(road.rows) == 3 and all(row.session_id is None for row in road.rows)
    assert road.source.start("next", {})["running"]
    assert road.source.stop() == stopped()


def test_four_publishers_account_for_every_row_at_ten_random_stops(road, recording, monkeypatch):
    drive, store = recording
    events = (typed("ap_found", AP), typed("ap_found", dict(index=1, run=1, ssid="no address")))
    observe = board_feed._Run.observe
    random = Random(61)
    per_thread = 5000

    def publish(session):
        start.wait(10)
        for seq in range(1, per_thread + 1):
            road.feed.publish(events[seq % 2], replace(HEARD, session=session, seq=seq), "")

    def hold(run, event, heard):
        nonlocal delivered
        observe(run, event, heard)
        delivered += 1
        if delivered == cut:
            reached.set()
            assert release.wait(30)

    monkeypatch.setattr(board_feed._Run, "observe", hold)
    monkeypatch.setattr(board_feed, "DRAIN_SECONDS", 0)
    for session in range(2, 5):
        road.feed.open(session)
    with ThreadPoolExecutor(4) as pool:
        for cut in random.sample(range(2, 1000), 10):
            start, reached, release = Barrier(4), Event(), Event()
            delivered = 0
            session = drive.start({"sources": ["boards"], "row_policy": "full"})
            try:
                list(pool.map(publish, range(1, 5)))
                assert reached.wait(10)
                drive.stop(session.id, keep=True)
            finally:
                release.set()
            assert road.feed.idle(5)
            saved = store.load(session.id)
            stored = len(store.read(session.id, "observations", 0, 4 * per_thread).rows)
            status = road.source.status()
            assert saved.counts["rows"] == stored
            assert saved.counts["dropped"] == status["lost"]
            assert stored + status["dropped"] == cut
            assert stored + status["dropped"] + status["lost"] == 4 * per_thread


def test_two_stop_requests_keep_the_source_busy_until_the_result(road, monkeypatch):
    road.source.start(None, {})
    run = road.source._run
    stop = run.stop
    ready, release = Barrier(3), Event()

    def waiting():
        ready.wait(5)
        assert release.wait(10)
        stop()

    monkeypatch.setattr(run, "stop", waiting)
    with ThreadPoolExecutor(2) as pool:
        stops = [pool.submit(road.source.stop) for _ in range(2)]
        try:
            ready.wait(5)
            assert road.source.status() == dict(stopped(), busy=True,
                                                reason="Board input is still stopping.")
        finally:
            release.set()
        assert [future.result(5) for future in stops] == [stopped(), stopped()]
    assert road.source.status() == stopped()


def test_a_reader_cannot_orphan_its_own_listening(road):
    refused = []

    def stop_inside(row):
        try:
            road.source.stop()
        except RuntimeError as error:
            refused.append(str(error))

    road.hub.subscribe("observation", stop_inside)
    started = road.source.start("drive", {"ports": ["board"]})
    send(road)
    assert road.feed.idle(2)
    assert refused == ["a handler cannot close its own listening from inside its own call"]
    assert road.source.running() and road.source.status() == started
    assert road.source.stop() == stopped()
    assert not road.feed.handlers()
