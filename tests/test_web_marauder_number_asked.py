"""An action by number on a Marauder board, from the workspace, through the real app, hub and
ingestor, over the stand-in serial port of the send gate's tests.

Every line a board prints here is what the app's reader makes of what the firmware prints
(ESP32 Marauder v1.20.0 and v1.21.0, kept source): the echo of each command behind the prompt
(CommandLine.cpp:86-87, 270), the start of scanall (:985-986), the stop line (:392), a scan row
(WiFiScan.cpp:7580-7678) and the answer to ``info -a`` (tests/marauder_answers.py).
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app
from tests.marauder_lines import SCANALL_START
from tests.test_gps_sure_by_what_the_board_showed import _Board
from tests.test_marauder_numbers_not_sure import printed, read
from tests.test_web_gps_port import _NORTH
from tests.test_web_target_actions import (  # noqa: F401
    Workspace,
    _creds,
    safety_settings,
    ws,
)

A = "02:00:00:00:00:0a"
B = "02:00:00:00:00:0b"
C = "02:00:00:00:00:0c"


def emit(conn, *texts: str) -> None:
    """The board prints *texts*, and the reader hands over their lines."""
    for line in read(*texts):
        conn.emit(line)


def scanned(ws, conn, *rows: str) -> None:
    """The person starts scanall on COM7 and the board prints its start and *rows*."""
    assert ws.post("/api/command", {"port": "COM7", "command": "scanall"}).status_code == 200
    emit(conn, "> #scanall\r\n", SCANALL_START + "\r\n", *rows)


# -- what holds already: no number the board may not hold, no position taken as sure --------

def test_a_name_with_a_line_end_leaves_no_action_by_number_and_its_run_writes_nothing(ws):
    ws.start()
    conn = ws.board()
    scanned(ws, conn, printed(A, "Home"), printed(B, "\n"), printed(C, "Lab"))
    assert conn.wire == ["scanall\n"]

    for mac, number in ((A, 0), (C, 2)):
        key = ws.pool.get("ap:" + mac).key
        [board] = ws.actions(key).get_json()["boards"]
        run = ws.run({"target": key, "port": "COM7", "action": "Deauth AP",
                      "lines": [f"select -a {number}", "attack -t deauth"]})

        assert not any(action["uses_index"] for action in board["actions"])
        assert (run.status_code, run.get_json()) == (404, {
            "error": "That board offers no action of that name for this target now. "
                     "Nothing was sent.", "sent": 0})
    assert conn.wire == ["scanall\n"]


class _Written(_Board):
    """The stand-in connection of the position tests, which keeps what is written to it."""

    line_ending = "\n"

    def __init__(self, port):
        super().__init__(port)
        self.wire: list[str] = []

    def write(self, text):
        self.wire.append(text)


@pytest.fixture
def position(monkeypatch):
    """A Marauder board on COM7 connected through the real app and the hub the web runtime puts
    on it. Gives its connection, the device manager and a way to ask /api/gps."""
    made = []
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder"))
    board = _Written("COM7")

    def open_connection(port, baud=115200, owner=None):
        dm._connections[port] = board
        dm._devices[port].connected = True
        dm._fire_conn_opened(port, board)
        return board

    monkeypatch.setattr(dm, "open_connection", open_connection)
    hub = CrossCommHub(dm)
    app, _sio = create_app(dm, FlashEngine(), hub.bus, hub.pool)
    app.config["cc_hub"] = hub
    made.append((app, hub))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    assert client.post("/api/connect", json={"port": "COM7"},
                       headers={"X-CSRF-Token": "tok"}).status_code == 200
    yield board, dm, lambda: client.get("/api/gps").get_json()
    for app, hub in made:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
        hub.close()


def test_a_position_from_a_marauder_board_after_the_app_stopped_its_scan_is_not_sure(position):
    # The board prints no state of what runs. A scan started on its own screen after the app's
    # stopscan prints names from the air, and no line of the board's would say so.
    board, dm, gps = position
    dm.send_text("COM7", "scanall", origin=Origin.PERSON)
    board.say("> #scanall", SCANALL_START)
    dm.send_text("COM7", "stopscan", origin=Origin.PERSON)
    board.say("> #stopscan", "Stopping WiFi tran/recv")

    board.say(_NORTH)

    assert board.wire == ["scanall", "stopscan"]
    data = gps()
    assert (data["has_fix"], data["sure"]) == (True, False)
    assert data["why"] == (
        "The position came from COM7. The app does not know what COM7 is running. If it prints "
        "what other devices send, a device nearby could have sent this position as a name.")
