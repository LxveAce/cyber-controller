"""/api/gps is sure of a position only from a port whose board is known to run nothing that
prints what other devices send.

The app asks the hub's ingestor about the port a fix came from (``prints_from_air``): the names
of what the board showed start on this connection that prints from the air, an empty tuple when
it is known that nothing such runs, None when that is not known. Only the empty tuple makes a
position sure.

The lines come from a stand-in for a board's connection, handed to the real app and to the hub
the web runtime puts on it through /api/connect. Nothing opens a port. The LxveOS line is as
lxveos_cli.c of 3b1c401 prints it (kept source).
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app
from tests.test_prints_from_air_by_port import PORTAL_UP
from tests.test_web_gps_port import _NORTH, _creds  # noqa: F401


class _Board:
    """Stands in for a live serial connection: it keeps the callbacks and says lines to them."""

    is_connected = True

    def __init__(self, port):
        self.port = port
        self.callbacks = []

    def write(self, text):
        raise AssertionError("nothing is written to a board here")

    def on_line(self, callback):
        self.callbacks.append(callback)

    def remove_line_callback(self, callback):
        if callback in self.callbacks:
            self.callbacks.remove(callback)

    def on_state_change(self, callback):
        pass

    def say(self, *lines):
        for line in lines:
            for callback in list(self.callbacks):
                callback(line)


@pytest.fixture
def connect(monkeypatch):
    """Connects a board of the firmware given on COM7, through the real app and its hub, and
    gives the stand-in of its connection and a way to ask /api/gps."""
    made = []

    def connect(firmware):
        dm = DeviceManager()
        dm.add_device(Device(port="COM7", firmware=firmware))
        board = _Board("COM7")

        def open_connection(port, baud=115200, owner=None):
            dm._connections[port] = board
            dm._devices[port].connected = True
            dm._fire_conn_opened(port, board)  # a new connection: the hub attaches its ingestor
            return board

        monkeypatch.setattr(dm, "open_connection", open_connection)
        hub = CrossCommHub(dm)
        app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
        app.config["cc_hub"] = hub
        made.append((app, hub))
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        response = client.post(
            "/api/connect", json={"port": "COM7"}, headers={"X-CSRF-Token": "tok"})
        assert response.status_code == 200
        return board, lambda: client.get("/api/gps").get_json()

    yield connect
    for app, hub in made:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
        hub.close()


def test_a_position_from_an_lxveos_board_known_to_run_nothing_from_the_air_is_sure(connect):
    board, gps = connect("lxveos")

    board.say(_NORTH)

    data = gps()
    assert (data["has_fix"], data["port"], data["sure"]) == (True, "COM7", True)
    assert "why" not in data


def test_a_position_from_a_board_that_showed_its_portal_start_is_not_sure_and_names_it(connect):
    board, gps = connect("lxveos")

    board.say(PORTAL_UP, _NORTH)

    data = gps()
    assert (data["has_fix"], data["sure"]) == (True, False)
    assert data["why"] == (
        "The position came from COM7, which is running the evil portal and prints what other "
        "devices send. A device nearby could have sent it as a name.")


def test_a_position_from_a_port_with_no_table_is_not_sure_and_says_the_app_does_not_know(
        connect):
    board, gps = connect("marauder")

    board.say(_NORTH)

    data = gps()
    assert (data["has_fix"], data["sure"]) == (True, False)
    assert data["why"] == (
        "The position came from COM7. The app does not know what COM7 is running. If it prints "
        "what other devices send, a device nearby could have sent this position as a name.")
