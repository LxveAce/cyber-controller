"""A version reading, and the update offered from it, reach only the board and the connection the
reading was made on.

The serial connections are stand-ins that record what reaches their wire, and the flash engine
answers each flash with a record once it holds the port as the engine holds it. No tool starts,
no port opens and nothing reaches a board.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import device_manager as dm_module
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome, _AnotherBoard, another_board
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web import app as webapp
from tests.test_web_send_gate import HDR, Audit, FakeSerial

TOKEN = "0123456789abcdef0123456789abcdef"
COMMAND = "protocolinfo --machine " + TOKEN
REPLY = (Path(__file__).parent / "fixtures/marauder/v1_21_1_protocolinfo_647_657.txt"
         ).read_text(encoding="utf-8").splitlines()[1]
MARAUDER = "ESP32 Marauder"
UPDATE = {"port": "COM7", "profile_id": MARAUDER, "mode": "app"}


class Engine(FlashEngine):
    """Notes each flash it is asked for once it holds the port, and checks the board there as the
    engine does."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.asked = []
        #: Set by a test: runs on the flash's thread before it holds the port.
        self.before = None

    def flash_outcome(self, port, profile, progress_callback=None, *, work_id="",
                      pre_backup=False, same_board=None):
        if self.before is not None:
            self.before()
        try:
            with self._port_guard(port, "flash", work_id, same_board):
                self.asked.append((port, profile.name, profile.flash_mode))
        except _AnotherBoard:
            return FlashOutcome(False, message=another_board(port), wrote=False)
        return FlashOutcome(True, wrote=True, verified=True)


class Rig:
    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        arbiter = PortArbiter()
        self.dm = DeviceManager(arbiter=arbiter)
        self.dm.scan_ports = self.dm.list_devices
        self.engine = Engine(arbiter=arbiter)
        self.audit = Audit()
        self.closed = False
        # Each board answers a version read with its own echo and reply.
        monkeypatch.setattr(dm_module, "SerialConnection",
                            lambda port, baud=115200, line_ending="\n", dtr=False:
                            FakeSerial(port, line_ending, ["> #" + COMMAND, REPLY]))
        monkeypatch.setattr(webapp.secrets, "token_hex", lambda _length: TOKEN)
        self.dm.add_device(Device(port="COM7", firmware="marauder"))
        self.conn = self.dm.open_connection("COM7", owner="web")
        bus = EventBus()
        self.app, _io = webapp.create_app(self.dm, self.engine, bus, TargetPool(bus),
                                          audit=self.audit)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"

    def post(self, path, body):
        return self.client.post(path, json=body, headers=HDR)

    def read(self):
        return self.post("/api/command", {"port": "COM7", "command": "protocolinfo",
                                          "read_version": True})

    def ghostesp_in_its_place(self):
        """The connection on COM7 is replaced by one to a board running GhostESP."""
        self.dm.close_connection("COM7")
        self.dm.get_device("COM7").firmware = "ghostesp"
        self.other = self.dm.open_connection("COM7", owner="web")

    def another_marauder_in_its_place(self):
        """Another Marauder board is registered on COM7, as a swap of cables does."""
        self.dm.add_device(Device(port="COM7", serial_number="another", firmware="marauder"))
        self.other = self.dm.open_connection("COM7", owner="web")

    def finished(self):
        """Close the app, which waits for the work it started, and give what the engine did."""
        if not self.closed:
            self.closed = True
            self.app.extensions["cc_begin_close"]()
            self.app.extensions["cc_finish_close"]()
        return self.engine.asked


@pytest.fixture
def rig(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))
    made = Rig(monkeypatch)
    yield made
    made.finished()


def test_an_update_from_a_reading_is_flashed_on_the_board_read_and_uses_the_reading_up(rig):
    read = rig.read().get_json()
    assert read["running"] == "v1.21.1" and read["reading"]
    started = rig.post("/api/flash", {**UPDATE, "reading": read["reading"]})
    assert started.status_code == 200, started.get_json()
    # The reading was handed over with the board. It offers no second update.
    again = rig.post("/api/flash", {**UPDATE, "reading": read["reading"]})
    assert again.status_code == 409 and again.get_json()["error"] == "stale_read"
    assert rig.finished() == [("COM7", MARAUDER, "app")]
    assert rig.conn.is_connected is False


@pytest.mark.parametrize("change", ["ghostesp_in_its_place", "another_marauder_in_its_place"])
def test_a_replacement_after_the_reading_check_is_refused_and_left_connected(rig, change):
    """The reading check passes, and the connection is replaced while the route loads the
    profile. The replacement is not closed and gets no flash."""
    reading = rig.read().get_json()["reading"]
    load = rig.engine.load_profile

    def loaded(path):
        getattr(rig, change)()
        return load(path)
    rig.monkeypatch.setattr(rig.engine, "load_profile", loaded)
    refused = rig.post("/api/flash", {**UPDATE, "reading": reading})
    assert refused.status_code == 409, refused.get_json()
    assert refused.get_json()["error"] == "stale_read"
    assert rig.other.is_connected is True and rig.dm.get_connection("COM7") is rig.other
    assert "flash" not in rig.audit.actions()
    assert rig.finished() == []


def test_a_board_set_to_other_firmware_after_the_handover_gets_no_update(rig):
    """The route handed the board read over. A firmware set for the port before the flash holds
    it ends the flash with nothing written."""
    reading = rig.read().get_json()["reading"]
    rig.engine.before = lambda: rig.dm.set_firmware("COM7", "ghostesp", forced=True)
    assert rig.post("/api/flash", {**UPDATE, "reading": reading}).status_code == 200
    assert rig.finished() == []


@pytest.mark.parametrize("change", ["ghostesp_in_its_place", "another_marauder_in_its_place",
                                    "set_to_ghostesp"])
def test_a_version_read_goes_only_to_the_connection_and_board_it_was_asked_of(rig, change):
    """The connection or the board changes as the read registers for its reply. The read line
    goes nowhere: not to the replacement, and not to a board the app no longer knows as
    Marauder."""
    rig.set_to_ghostesp = lambda: rig.dm.set_firmware("COM7", "ghostesp", forced=True)
    register = rig.conn.on_line

    def registered(callback):
        register(callback)
        getattr(rig, change)()
    rig.conn.on_line = registered
    refused = rig.read()
    assert refused.status_code == 409, refused.get_json()
    body = refused.get_json()
    assert body["error"] == "stale_read" and "reading" not in body and "nothing was sent" in (
        body["message"])
    assert rig.conn.wire == []
    if change != "set_to_ghostesp":
        assert rig.other.wire == []
    assert "serial_command" not in rig.audit.actions()


def test_a_read_with_no_matching_reply_gives_no_reading_to_offer_an_update_from(rig):
    """A silent board, or a line that is not this read's reply, gives no version and nothing an
    update could be offered from. A full flash stays the person's own reviewed choice."""
    rig.conn._reply[:] = ["> #" + COMMAND, REPLY.replace("v1.21.1", "not-a-version")]
    silent = rig.read()
    assert silent.status_code == 200
    assert silent.get_json()["running"] is None and "reading" not in silent.get_json()
    rig.conn._reply.clear()
    silent = rig.read()
    assert silent.status_code == 200
    assert silent.get_json()["running"] is None and "reading" not in silent.get_json()
    refused = rig.post("/api/flash", {**UPDATE, "reading": TOKEN})
    assert (refused.status_code, refused.get_json()["error"]) == (409, "stale_read")
    assert rig.finished() == []


@pytest.mark.parametrize("at", ["handoff", "close", "detached"])
def test_an_update_does_not_follow_a_reused_link(rig, at):
    reading = rig.read().get_json()["reading"]
    before = rig.dm.bind("COM7")
    receiver, method = ((rig.conn, "disconnect") if at == "detached" else
                        (rig.dm, "close_connection" if at == "close" else "hand_over"))
    original = getattr(receiver, method)

    def reconnect(*args, **kwargs):
        if at == "detached":
            original()
            rig.other = rig.dm.open_connection("COM7", owner="web")
            return
        rig.conn.disconnect()
        rig.conn.connect()
        assert rig.dm.bind("COM7").epoch != before.epoch
        return original(*args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(receiver, method, reconnect)
        response = rig.post("/api/flash", {**UPDATE, "reading": reading})
    live = rig.other if at == "detached" else rig.conn
    assert rig.dm.get_connection("COM7") is live and live.is_connected
    assert rig.dm.get_device("COM7").connected
    assert response.status_code == 409
    assert rig.finished() == []


@pytest.mark.parametrize("at", ["handoff", "close", "after close"])
def test_a_connection_that_appears_during_handoff_is_left_open(rig, at):
    rig.dm.close_connection("COM7")
    name = "hand_over" if at == "handoff" else "close_connection"
    operation = getattr(rig.dm, name)

    def opened(*args, **kwargs):
        if at == "after close":
            result = operation(*args, **kwargs)
        rig.other = rig.dm.open_connection("COM7", owner="web")
        return result if at == "after close" else operation(*args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(rig.dm, name, opened)
        response = rig.post("/api/flash", {**UPDATE, "mode": "full"})
    assert rig.other.is_connected and rig.dm.get_connection("COM7") is rig.other
    assert response.status_code == 409
    assert rig.finished() == []
