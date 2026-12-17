"""What every route that refuses or shows a busy port says of a port a tool may still hold.

A port stays busy while a tool the app ended there is not seen gone, although no work runs on
it. A person told that such a port is busy with a flash waits for nothing, and is not told that
unplugging the board frees it. The engine is real, and its table holds the port; no tool is
started and no port is opened.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

pytest.importorskip("flask")

from flask import session

import src.ui.web.app as webapp
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FirmwareProfile, FlashEngine
from src.models.device import Device

PORT = "PORT-OF-A-TEST"
TOKEN = {"X-CSRF-Token": "tok"}
NOT_GONE = (f"A tool the app ended on {PORT} has not gone yet and may still hold the port. "
            "Unplug the board, or close the app and open it again.")


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class NotGone:
    """A tool the app ended and does not see gone."""

    @staticmethod
    def gone() -> bool:
        return False


@contextmanager
def running(engine):
    """Work runs on the port while the block lasts."""
    with engine._port_guard(PORT, "flash", "running"):
        yield


@contextmanager
def held(engine):
    """No work runs on the port, and a tool the app ended there is not seen gone."""
    with engine._port_guard(PORT, "backup", "over"):
        engine._busy_ports[PORT].held.append(NotGone())
    yield


class Rig:
    """The real app around a real engine, with a board of the test on the port."""

    def __init__(self, monkeypatch):
        self.engine = FlashEngine()
        monkeypatch.setattr(self.engine, "load_profile", lambda path: FirmwareProfile())
        # A file the firmware list reads: the flash route refuses a profile it cannot read.
        readable = webapp.flash_badges.PROFILES_DIR / "bruce.json"
        monkeypatch.setattr(webapp, "_load_profiles", lambda: {"a-firmware": readable})
        self.devices = DeviceManager()
        self.devices.add_device(Device(port=PORT, name="a board of the test",
                                       firmware="marauder"))
        self.handlers = {}
        on = webapp.SocketIO.on

        def keeping(sio, message, namespace=None):
            decorate = on(sio, message, namespace=namespace)

            def keep(handler):
                self.handlers[message] = handler
                return decorate(handler)

            return keep

        monkeypatch.setattr(webapp.SocketIO, "on", keeping)
        self.app, _sio = webapp.create_app(self.devices, self.engine, EventBus(), TargetPool())
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"

    def post(self, path, **asked):
        answer = self.client.post(path, json=asked, headers=TOKEN)
        return answer.status_code, answer.get_json()

    def typed(self, monkeypatch):
        """What the terminal's socket says to a command typed for the port."""
        said = []
        monkeypatch.setattr(webapp, "emit", lambda event, payload=None, **_how: said.append(
            (event, payload)))
        with self.app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            session["authenticated"] = True
            session["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            self.handlers["send_command"]({"port": PORT, "command": "help"})
        return said

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()


@pytest.fixture
def rig(monkeypatch):
    made = Rig(monkeypatch)
    yield made
    made.close()


#: Each route that refuses a busy port, what it is asked, and the words it has for work that
#: runs on the port.
REFUSING = [
    ("/api/flash", {"profile_id": "a-firmware"}, f"Port {PORT} is busy with another operation"),
    ("/api/connect", {}, f"Port {PORT} is busy with a flash operation"),
    ("/api/device/identify", {}, f"Port {PORT} is busy with a flash operation"),
    ("/api/command", {"command": "help"}, f"Port {PORT} is busy with a flash operation"),
    ("/api/device/gate-unlock", {"password": "a password"},
     f"Port {PORT} is busy with a flash operation"),
    ("/api/macros/run", {"name": "a macro"}, f"Port {PORT} is busy with a flash operation"),
]


@pytest.mark.parametrize("path, more, words", REFUSING, ids=[path for path, *_ in REFUSING])
def test_a_route_refuses_a_port_a_tool_may_hold_in_the_words_that_say_so(rig, path, more,
                                                                         words):
    with running(rig.engine):
        busy = rig.post(path, port=PORT, **more)
    with held(rig.engine):
        refused = rig.post(path, port=PORT, **more)

    assert busy == (409, {"error": words}), "work that runs keeps the words it had"
    assert refused == (409, {"error": NOT_GONE})


def test_a_broadcast_skips_a_port_a_tool_may_hold_in_the_words_that_say_so(rig):
    with running(rig.engine):
        busy = rig.post("/api/broadcast", command="help", ports=[PORT])
    with held(rig.engine):
        refused = rig.post("/api/broadcast", command="help", ports=[PORT])

    assert busy[0] == refused[0] == 200
    assert busy[1]["results"] == [{"port": PORT, "error": "busy with a flash operation"}]
    assert refused[1]["results"] == [{"port": PORT, "error": NOT_GONE}]
    assert refused[1]["sent"] == 0


def test_the_terminal_says_a_port_a_tool_may_hold_is_held_and_sends_nothing(rig, monkeypatch):
    with running(rig.engine):
        busy = rig.typed(monkeypatch)
    with held(rig.engine):
        refused = rig.typed(monkeypatch)

    assert busy == [("serial_output",
                     {"port": PORT, "app": True, "line":
                      f"[Port {PORT} is busy with a flash]"})]
    assert refused == [("serial_output", {"port": PORT, "app": True, "line": f"[{NOT_GONE}]"})]


def test_health_lists_a_port_a_tool_may_hold_apart_and_does_not_call_it_flashing(rig):
    with running(rig.engine):
        flashing = rig.client.get("/api/health").get_json()
    with held(rig.engine):
        over = rig.client.get("/api/health").get_json()
        with rig.engine._port_guard("PORT-OF-ANOTHER-TEST", "flash", "running"):
            both = rig.client.get("/api/health").get_json()

    assert (over["flash_status"], over["busy_ports"]) == ("idle", [])
    assert over["held_ports"] == [PORT]
    assert (flashing["flash_status"], flashing["busy_ports"], flashing["held_ports"]) == (
        "flashing", [PORT], [])
    assert (both["flash_status"], both["busy_ports"], both["held_ports"]) == (
        "flashing", ["PORT-OF-ANOTHER-TEST"], [PORT])
