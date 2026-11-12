"""Every way the workspace writes to a device goes through one gate on the server.

A port waiting at its Dead Man's Switch prompt takes no command (409). A dangerous command needs
a literal ``confirm: true`` unless the user turned confirmations off (403). What is sent goes out
with the terminator its firmware reads.
"""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("flask")

from flask import session

from src.config import settings as app_settings
from src.core import device_manager as dm_module
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web import app as webapp

PROMPT_LINE = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."
HDR = {"X-CSRF-Token": "tok"}


class FakeSerial:
    """Stands in for SerialConnection and records what reaches the wire, terminator included."""

    def __init__(self, port, line_ending="\n", reply=()):
        self.port = port
        self.line_ending = line_ending
        self.is_connected = False
        self.wire: list[str] = []
        self._cbs: list = []
        self._reply = list(reply)

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._cbs:
            self._cbs.remove(cb)

    def on_state_change(self, cb):
        pass

    def connect(self):
        self.is_connected = True

    def disconnect(self):
        self.is_connected = False

    def emit(self, line):
        for cb in list(self._cbs):
            cb(line)

    def write(self, text):
        self.wire.append(text + self.line_ending)
        for line in self._reply:
            self.emit(line)


class Audit:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def record(self, action, details):
        self.records.append((action, dict(details)))

    def actions(self):
        return [action for action, _details in self.records]


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def settings(monkeypatch):
    """Set what the two Safety switches and the one-time notice say."""
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))

    def set_(confirm=True, suppress=False, acknowledged=False):
        state["safety"] = {"confirm_dangerous": confirm, "suppress_all_warnings": suppress}
        state["_disclaimer_ack"] = acknowledged
    return set_


@pytest.fixture
def socket_handlers(monkeypatch):
    captured: dict = {}
    original = webapp.SocketIO.on

    def patched(self, message, namespace=None):
        register = original(self, message, namespace=namespace)

        def capture(handler):
            captured[message] = handler
            return register(handler)
        return capture

    monkeypatch.setattr(webapp.SocketIO, "on", patched)
    return captured


class Rig:
    def __init__(self, monkeypatch, apps):
        self._monkeypatch = monkeypatch
        self._apps = apps
        self.dm = DeviceManager()
        self.bus = EventBus()
        self.pool = TargetPool(self.bus)
        self.audit = Audit()
        self.conns: dict[str, FakeSerial] = {}
        self.app = None
        self.client = None

    def open(self, port="COM7", firmware="marauder", reply=()):
        self._monkeypatch.setattr(
            dm_module, "SerialConnection",
            lambda port_, baud=115200, line_ending="\n": FakeSerial(port_, line_ending, reply))
        self.dm.add_device(Device(port=port, firmware=firmware))
        conn = self.dm.open_connection(port, owner="web")
        self.conns[port] = conn
        return conn

    def start(self, **kwargs):
        self.app, _sio = webapp.create_app(
            self.dm, FlashEngine(), self.bus, self.pool, audit=self.audit, **kwargs)
        self._apps.append(self.app)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        return self.client

    def post(self, path, body):
        return self.client.post(path, json=body, headers=HDR)

    def socket(self, handler, payload, monkeypatch):
        emitted: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            webapp, "emit", lambda event, data=None, **_k: emitted.append((event, data or {})))
        with self.app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            session["authenticated"] = True
            session["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            handler(payload)
        return emitted


@pytest.fixture
def rig(monkeypatch, settings):
    settings()
    apps: list = []
    yield Rig(monkeypatch, apps)
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


# ── a gated port takes no command ─────────────────────────────────────

def test_command_to_a_gated_port_is_refused_with_409(rig):
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT_LINE)

    response = rig.post("/api/command", {"port": "COM7", "command": "unlock hunter2"})
    assert response.status_code == 409
    body = response.get_json()
    assert body["gated"] is True and "Dead Man's Switch" in body["error"]
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert conn.wire == []
    assert not any("hunter2" in str(details) for _action, details in rig.audit.records)


def test_socket_command_to_a_gated_port_is_refused(rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT_LINE)

    emitted = rig.socket(socket_handlers["send_command"],
                         {"port": "COM7", "command": "help", "confirm": True}, monkeypatch)
    assert conn.wire == []
    assert any("Dead Man's Switch" in data.get("line", "") for _event, data in emitted)


# ── a dangerous command needs a real confirmation ─────────────────────

def test_dangerous_command_without_confirm_is_refused_with_its_danger_class(rig):
    conn = rig.open()
    rig.start()

    response = rig.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})
    assert response.status_code == 403
    body = response.get_json()
    assert body["needs_confirm"] is True
    assert body["danger"] == "lab-only"
    assert "attack -t deauth" in body["label"]
    assert conn.wire == []


def test_only_a_literal_true_confirms(rig):
    conn = rig.open()
    rig.start()
    for value in ("true", 1, "yes"):
        response = rig.post(
            "/api/command", {"port": "COM7", "command": "attack -t deauth", "confirm": value})
        assert response.status_code == 403
    assert conn.wire == []


def test_confirmed_dangerous_command_is_written_once(rig):
    conn = rig.open()
    rig.start()

    response = rig.post(
        "/api/command", {"port": "COM7", "command": "attack -t deauth", "confirm": True})
    assert response.status_code == 200
    assert conn.wire == ["attack -t deauth\n"]
    assert "serial_command" in rig.audit.actions()


def test_a_filled_in_template_is_gated_like_its_catalog_entry(rig):
    conn = rig.open()
    rig.start()
    assert rig.post("/api/command", {"port": "COM7", "command": "spoofat -t 0"}).status_code == 403
    assert conn.wire == []


def test_danger_follows_the_firmware_of_the_port(rig):
    marauder = rig.open("COM7", "marauder")
    stress = rig.open("COM8", "bluestress")
    rig.start()

    assert rig.post("/api/command", {"port": "COM7", "command": "START"}).status_code == 200
    refused = rig.post("/api/command", {"port": "COM8", "command": "START"})
    assert refused.status_code == 403 and refused.get_json()["danger"] == "illegal-tx"
    assert marauder.wire == ["START\n"] and stress.wire == []


def test_with_confirmations_turned_off_no_confirm_is_needed(rig, settings):
    conn = rig.open()
    rig.start()
    settings(confirm=False)

    response = rig.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})
    assert response.status_code == 200
    assert conn.wire == ["attack -t deauth\n"]


def test_suppressing_warnings_counts_only_after_the_notice_was_acknowledged(rig, settings):
    conn = rig.open()
    rig.start()

    settings(suppress=True, acknowledged=False)
    assert rig.post(
        "/api/command", {"port": "COM7", "command": "attack -t deauth"}).status_code == 403
    settings(suppress=True, acknowledged=True)
    assert rig.post(
        "/api/command", {"port": "COM7", "command": "attack -t deauth"}).status_code == 200
    assert conn.wire == ["attack -t deauth\n"]


def test_a_safe_command_is_sent_without_asking(rig):
    conn = rig.open()
    rig.start()
    response = rig.post("/api/command", {"port": "COM7", "command": "scanall"})
    assert response.status_code == 200 and response.get_json()["status"] == "sent"
    assert conn.wire == ["scanall\n"]


def test_socket_dangerous_command_asks_then_sends_when_confirmed(rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    handler = socket_handlers["send_command"]

    asked = rig.socket(handler, {"port": "COM7", "command": "attack -t deauth"}, monkeypatch)
    assert conn.wire == []
    event, data = next(item for item in asked if item[0] == "confirm_required")
    assert data["port"] == "COM7" and data["command"] == "attack -t deauth"
    assert data["danger"] == "lab-only" and "attack -t deauth" in data["label"]

    rig.socket(handler, {"port": "COM7", "command": "attack -t deauth", "confirm": True},
               monkeypatch)
    assert conn.wire == ["attack -t deauth\n"]


# ── what is sent goes out the way the firmware reads it ───────────────

def test_a_cr_firmware_gets_cr_on_the_wire(rig):
    # The workspace opens the port first and learns the firmware from the probe afterwards.
    conn = rig.open(firmware="")
    rig.start()
    rig.dm.set_firmware("COM7", "flipper")
    assert rig.post("/api/command", {"port": "COM7", "command": "device_info"}).status_code == 200
    assert conn.wire == ["device_info\r"]


def test_a_firmware_identified_after_connect_gets_its_terminator(rig, socket_handlers, monkeypatch):
    conn = rig.open(firmware="")
    rig.start()
    rig.dm.set_firmware("COM7", "esp_at")
    rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "AT+GMR"},
               monkeypatch)
    assert conn.wire == ["AT+GMR\r\n"]


def test_a_device_without_a_text_channel_is_refused(rig):
    conn = rig.open(firmware="meshtastic")
    rig.start()
    response = rig.post("/api/command", {"port": "COM7", "command": "nodes"})
    assert response.status_code == 400
    assert "no text command channel" in response.get_json()["error"]
    assert conn.wire == []


def test_a_web_send_resets_the_scan_state_the_hub_keeps(rig):
    hub = CrossCommHub(rig.dm, rig.bus, rig.pool)
    conn = rig.open()
    rig.start()
    parser = hub.ingestor.parser_for("COM7")
    for line in ("ESSID: HomeNet", "BSSID: aa:bb:cc:11:22:33", "RSSI: -50"):
        conn.emit(line)
    assert parser._ap_indices == {"aa:bb:cc:11:22:33": 0}

    assert rig.post("/api/command", {"port": "COM7", "command": "clearlist -a"}).status_code == 200
    assert parser._ap_indices == {}
    hub.close()
