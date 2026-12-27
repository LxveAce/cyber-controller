"""/api/gps names the board that gave the position it answers.

The lines come from stand-ins for a board's connection, handed to the real app through /api/connect.
Nothing opens a port.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web import app as webapp
from src.ui.web.app import create_app

_NORTH = "$GPGGA,123519,3751.65,N,12212.00,W,1,08,0.9,545.4,M,46.9,M,,*56"
_SOUTH = "$GPGGA,184353.07,1929.045,S,02410.506,E,1,04,2.6,100.00,M,-33.9,M,,0000*6D"


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class _Board:
    """Stands in for a live serial connection: it keeps the callbacks and says lines to them."""

    is_connected = True

    def __init__(self):
        self.callbacks = []

    def write(self, text):
        raise AssertionError("nothing is written to a board here")

    def on_line(self, callback):
        self.callbacks.append(callback)

    def remove_line_callback(self, callback):
        if callback in self.callbacks:
            self.callbacks.remove(callback)

    def say(self, line):
        for callback in list(self.callbacks):
            callback(line)


def _air(**by_port):
    return lambda _hub, port: by_port[port]


class _Rig:
    def __init__(self, monkeypatch, *ports, air=None):
        if air is not None:
            monkeypatch.setattr(webapp, "_prints_from_air", air)
        self.dm = DeviceManager()
        self.boards = {port: _Board() for port in ports}
        monkeypatch.setattr(
            self.dm, "scan_ports", lambda: [Device(port=port, name="ESP32") for port in ports])

        def open_connection(port, baud=115200, owner=None):
            self.dm._connections[port] = self.boards[port]
            self.dm._devices[port].connected = True
            return self.boards[port]

        monkeypatch.setattr(self.dm, "open_connection", open_connection)
        self.app, _sio = create_app(self.dm, FlashEngine(), EventBus(), TargetPool())
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"

    def connect(self, port):
        response = self.client.post(
            "/api/connect", json={"port": port}, headers={"X-CSRF-Token": "tok"})
        assert response.status_code == 200
        return self.boards[port]

    def gps(self):
        return self.client.get("/api/gps").get_json()


def test_with_no_fix_the_answer_is_as_before(monkeypatch):
    rig = _Rig(monkeypatch, "COM7")
    rig.connect("COM7")
    assert rig.gps() == {"has_fix": False}


def test_the_answer_names_the_port_that_gave_the_fix(monkeypatch):
    rig = _Rig(monkeypatch, "COM7")
    rig.connect("COM7").say(_NORTH)
    data = rig.gps()
    assert data["has_fix"] is True
    assert data["port"] == "COM7"
    assert round(data["lat"], 2) == 37.86


def test_two_ports_each_give_a_fix_and_the_newer_is_named(monkeypatch):
    rig = _Rig(monkeypatch, "COM7", "COM9")
    north = rig.connect("COM7")
    south = rig.connect("COM9")
    north.say(_NORTH)
    south.say(_SOUTH)
    assert rig.gps()["port"] == "COM9"
    north.say(_NORTH)
    data = rig.gps()
    assert data["port"] == "COM7"
    assert round(data["lat"], 2) == 37.86


def test_with_no_hub_every_position_is_marked_not_sure_with_its_port(monkeypatch):
    rig = _Rig(monkeypatch, "COM7")
    rig.connect("COM7").say(_NORTH)
    data = rig.gps()
    assert data["sure"] is False
    assert data["why"] == (
        "The position came from COM7. The app does not know what COM7 is running. "
        "If it prints what other devices send, a device nearby could have sent this position "
        "as a name.")


def test_a_port_running_sniffbeacon_gives_way_to_the_other_ports_fix(monkeypatch):
    rig = _Rig(monkeypatch, "COM7", "COM9", air=_air(COM7=(), COM9=("sniffbeacon",)))
    north = rig.connect("COM7")
    south = rig.connect("COM9")
    north.say(_NORTH)
    south.say(_SOUTH)
    data = rig.gps()
    assert data["port"] == "COM7"
    assert data["sure"] is True
    assert "why" not in data


def test_with_only_the_port_running_sniffbeacon_its_fix_is_answered_marked(monkeypatch):
    rig = _Rig(monkeypatch, "COM9", air=_air(COM9=("sniffbeacon",)))
    rig.connect("COM9").say(_SOUTH)
    data = rig.gps()
    assert data["port"] == "COM9"
    assert data["sure"] is False
    assert data["why"] == (
        "The position came from COM9, which is running sniffbeacon and prints what other devices "
        "send. A device nearby could have sent it as a name.")


def test_a_second_connect_on_one_board_feeds_the_tracker_once(monkeypatch):
    rig = _Rig(monkeypatch, "COM7")
    board = rig.connect("COM7")
    rig.connect("COM7")
    assert len(board.callbacks) == 1


def test_closing_the_app_takes_every_feed_off_its_board(monkeypatch):
    rig = _Rig(monkeypatch, "COM7", "COM9")
    boards = [rig.connect("COM7"), rig.connect("COM9")]
    rig.app.extensions["cc_begin_close"]()
    rig.app.extensions["cc_finish_close"]()
    assert [board.callbacks for board in boards] == [[], []]


# A network's name that is a whole GPS sentence with its right sum: 27 bytes, a name of 32 at most.
_NAMED = "$GPRMC,,A,1000,N,1000,E*01"
_SCAN = [
    "RSSI: -50 Ch: 6 BSSID: aa:bb:cc:dd:ee:01 ESSID: cafe",
    "RSSI: -61 Ch: 1 BSSID: aa:bb:cc:dd:ee:02 ESSID: printer",
]


def _said_among_the_scan(board, where):
    lines = list(_SCAN)
    lines.insert({"first": 0, "middle": 1, "last": 2}[where], _NAMED)
    for line in lines:
        board.say(line)


@pytest.mark.parametrize("where", ["first", "middle", "last"])
def test_a_name_that_is_a_sentence_on_a_port_showing_a_scan_is_a_fix_marked_not_sure(
        monkeypatch, where):
    rig = _Rig(monkeypatch, "COM9", air=_air(COM9=("sniffbeacon",)))
    _said_among_the_scan(rig.connect("COM9"), where)
    data = rig.gps()
    assert data["has_fix"] is True
    assert data["sure"] is False
    assert "running sniffbeacon and prints what other devices send" in data["why"]


@pytest.mark.parametrize("where", ["first", "middle", "last"])
def test_a_name_that_is_a_sentence_on_a_port_nothing_is_known_of_is_not_sure_either(
        monkeypatch, where):
    rig = _Rig(monkeypatch, "COM9")
    _said_among_the_scan(rig.connect("COM9"), where)
    data = rig.gps()
    assert data["has_fix"] is True
    assert data["sure"] is False
    assert "The app does not know what COM9 is running." in data["why"]


def test_a_sentence_inside_a_scan_row_is_no_fix(monkeypatch):
    rig = _Rig(monkeypatch, "COM9")
    rig.connect("COM9").say(f"RSSI: -50 Ch: 6 BSSID: aa:bb:cc:dd:ee:01 ESSID: {_NAMED}")
    assert rig.gps() == {"has_fix": False}


def test_a_line_said_after_the_app_began_to_close_reaches_no_tracker(monkeypatch):
    from src.core import gps_tracker

    fed = []

    class Spy(gps_tracker.GpsTracker):
        def update(self, line, port, *, token=None):
            fed.append((line, port))

    monkeypatch.setattr(gps_tracker, "GpsTracker", Spy)
    rig = _Rig(monkeypatch, "COM7")
    board = rig.connect("COM7")
    board.say(_NORTH)
    assert fed == [(_NORTH, "COM7")]
    rig.app.extensions["cc_begin_close"]()
    board.say(_SOUTH)
    assert fed == [(_NORTH, "COM7")]
    rig.app.extensions["cc_finish_close"]()


def test_replacing_the_link_ignores_a_queued_line_and_late_close(monkeypatch):
    rig = _Rig(monkeypatch, "COM7")
    closes = []
    first = rig.boards["COM7"]
    first.on_state_change = closes.append
    rig.dm._fire_conn_opened("COM7", first)
    rig.connect("COM7").say(_NORTH)
    assert rig.gps()["lat"] > 0
    queued = first.callbacks[-1]
    second = rig.boards["COM7"] = _Board()
    second.on_state_change = closes.append
    rig.dm._connections["COM7"] = second
    rig.dm._fire_conn_opened("COM7", second)
    assert rig.gps() == {"has_fix": False}
    rig.connect("COM7").say(_SOUTH)
    queued(_NORTH)
    closes[0](None)
    assert rig.gps()["lat"] < 0
    closes[-1](None)
    second.say(_NORTH)
    assert rig.gps() == {"has_fix": False}
    rig.app.extensions["cc_begin_close"]()
    rig.app.extensions["cc_finish_close"]()
