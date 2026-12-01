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


class _Rig:
    def __init__(self, monkeypatch, *ports):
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
