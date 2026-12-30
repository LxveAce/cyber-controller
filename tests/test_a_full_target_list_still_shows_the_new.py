"""A flood of targets must leave room for new sightings. Tail detection, camera alerts and
handshake lookup all depend on the list staying current.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.core import cross_comm, target_ingest
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.tail_detect import PersistenceTracker, listen_for_tails
from src.models.target import Target, TargetType
from src.protocols.base import ParsedEvent
from src.protocols.flock_you import FlockYouProtocol
from src.ui.web.app import create_app

LIMIT = 5
# A detection line as a Flock-You board prints it.
FLOCK_LINE = (
    '{"event":"detection","detection_method":"wifi_wildcard_probe_ie_sig","protocol":"wifi_2_4ghz",'
    '"mac_address":"AA:BB:CC:11:22:33","oui":"AABBCC","device_name":"","rssi":-61,"channel":6,'
    '"frequency":2437,"ssid":"FlockCam"}'
)


@pytest.fixture(autouse=True)
def _setup(monkeypatch, tmp_path):
    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", LIMIT)
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class Tracker(PersistenceTracker):
    """Tail detection on the test's clock: the time the app hands in is set aside."""

    def __init__(self):
        super().__init__(window_seconds=300, num_windows=4)
        self.now = 0.0

    def tails(self, now, min_persistence=0.5):
        return super().tails(self.now, min_persistence)


class Board:
    port = "COM9"

    def on_line(self, callback):
        self.feed = callback


class Says:
    """A protocol that reads each line as the event the test gave it."""

    def __init__(self, events):
        self.events = events

    def parse_line(self, line):
        return self.events.get(line)


def _client(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
        sess["user"] = "admin"
    return client


def _ap(n: int, **fields) -> Target:
    return Target(mac=f"02:00:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.AP,
                  **fields)


def _ble(n: int) -> Target:
    return Target(mac=f"02:bb:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.BLE)


def _hub_app(fill):
    hub = CrossCommHub(DeviceManager())
    for n in range(LIMIT):
        hub.pool.add(fill(n))
    app, _ = create_app(hub.dm, FlashEngine(), hub.bus, hub.pool)
    app.config["cc_hub"] = hub
    return hub, _client(app)


def test_a_device_that_follows_is_named_with_the_list_full(monkeypatch, request):
    tracker = Tracker()
    clock = SimpleNamespace(time=lambda: tracker.now, monotonic=time.monotonic)
    monkeypatch.setattr(target_ingest, "time", clock)
    hub = CrossCommHub(DeviceManager())
    request.addfinalizer(hub.close)
    listen_for_tails(hub.feed, tracker)
    for n in range(LIMIT):
        hub.pool.add(_ap(n))
    app, _ = create_app(hub.dm, FlashEngine(), hub.bus, hub.pool, tail_tracker=tracker)
    request.addfinalizer(app.extensions["cc_finish_close"])
    request.addfinalizer(app.extensions["cc_begin_close"])
    board = Board()
    mac = "02:cc:00:00:00:01"
    hub.ingestor.attach(board, Says({
        "new": ParsedEvent(event_type="ble_found", raw="new", data={"mac": mac, "name": "Tag"}),
    }))
    for window in range(4):
        tracker.now = window * 300.0
        board.feed("new")
        assert hub.feed.idle(10)

    assert len(hub.pool.all()) == LIMIT
    assert mac in [target.mac for target in hub.pool.all()]
    tails = _client(app).get("/api/tails").get_json()
    assert [(tail["device"], tail["windows"]) for tail in tails] == [("ble:02:cc:00:00:00:01", 4)]


def test_a_camera_a_board_found_has_a_row_with_the_list_full():
    hub, client = _hub_app(_ble)
    board = Board()
    hub.ingestor.attach(board, FlockYouProtocol())

    board.feed(FLOCK_LINE)

    rows = client.get("/api/targets").get_json()
    assert [(row["target_type"], row["mac"]) for row in rows if row["target_type"] == "alpr"] == [
        ("alpr", "aa:bb:cc:11:22:33")]
    assert len(rows) == LIMIT


def test_a_handshake_has_its_network_name_with_the_list_full():
    hub, _ = _hub_app(_ble)
    board = Board()
    bssid = "02:00:00:aa:bb:0b"
    hub.ingestor.attach(board, Says({
        "scan": ParsedEvent(event_type="ap_found", raw="scan",
                            data={"bssid": bssid, "ssid": "Home", "channel": 6, "rssi": -50}),
        "handshake": ParsedEvent(event_type="handshake_captured", raw="handshake",
                                 data={"bssid": bssid}),
    }))

    board.feed("scan")
    board.feed("handshake")

    assert [(capture.bssid, capture.ssid, capture.channel) for capture in hub.captures.all()] == [
        (bssid, "Home", 6)]


def test_a_target_seen_again_every_few_stays_through_a_flood_in_the_order_last_seen():
    hub, client = _hub_app(_ble)
    own = _ap(1, ssid="Mine")

    for n in range(5000):
        hub.pool.add(_ble(100 + n))
        if n % 3 == 2:
            hub.pool.add(own)
    hub.pool.add(_ble(9000))

    rows = client.get("/api/targets").get_json()
    assert [(row["target_type"], row["mac"]) for row in rows] == [
        ("ble", _ble(5097).mac), ("ap", own.mac), ("ble", _ble(5098).mac),
        ("ble", _ble(5099).mac), ("ble", _ble(9000).mac)]
    assert client.get("/api/targets/state").get_json()["dropped"] == 5002
