"""The live scan can see a device that was already plugged in at startup even if the registry
is empty. The page must offer Connect before commands can reach it. All serial connections here
are fake."""
from __future__ import annotations

import errno
from unittest.mock import Mock

import pytest
import serial

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui import terminal
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class _FakeConn:
    is_connected = True

    def __init__(self):
        self.writes: list[str] = []

    def write(self, s):
        self.writes.append(s)


def _client(dm):
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return client


def _post(client, path, body):
    body = dict(body, _csrf="tok")
    return client.post(path, json=body, headers={"X-CSRF-Token": "tok"})


def test_devices_page_lists_scanned_startup_port_with_connect(monkeypatch):
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM5", name="ESP32")])
    body = _client(dm).get("/devices").get_data(as_text=True)

    assert "No devices detected" not in body
    assert "COM5" in body
    assert "btn-connect" in body and 'data-port="COM5"' in body


def test_connect_registers_opens_and_command_reaches_connection(monkeypatch):
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM5", name="ESP32")])

    fake = _FakeConn()

    def _open(port, baud=115200, owner=None):
        # Match the registry changes made by open_connection.
        dm._connections[port] = fake
        dm._devices[port].connected = True
        return fake

    monkeypatch.setattr(dm, "open_connection", _open)

    client = _client(dm)

    resp = _post(client, "/api/connect", {"port": "COM5"})
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "connected"
    assert dm.get_device("COM5") is not None
    assert dm.get_connection("COM5") is fake

    asked = _post(client, "/api/command", {"port": "COM5", "command": "reboot"})
    assert asked.status_code == 403 and asked.get_json()["needs_confirm"] is True
    assert fake.writes == []
    resp = _post(client, "/api/command", {"port": "COM5", "command": "reboot", "confirm": True})
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "sent"
    assert fake.writes == ["reboot"], "the command must actually reach the opened serial connection"


def test_command_without_connect_still_reports_no_connection(monkeypatch):
    # A known port may still have no open connection.
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM5", name="ESP32")])
    resp = _post(_client(dm), "/api/command", {"port": "COM5", "command": "reboot"})
    assert resp.status_code == 400
    assert "No active connection" in resp.get_json()["error"]


def test_connect_unknown_port_rejected(monkeypatch):
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [])
    resp = _post(_client(dm), "/api/connect", {"port": "COM9"})
    assert resp.status_code == 400
    assert "Unknown/unregistered port" in resp.get_json()["error"]


@pytest.fixture
def held_port(monkeypatch):
    dm = DeviceManager()
    dm.add_device(Device(port="SIM7"))
    monkeypatch.setattr(dm, "scan_ports", dm.list_devices)

    def refuse(handle):
        raise serial.SerialException(errno.EAGAIN, "private detail")

    monkeypatch.setattr(serial.Serial, "open", refuse)
    return dm


def test_connect_reports_a_lock_conflict_without_exposing_system_details(held_port):
    response = _post(_client(held_port), "/api/connect", {"port": "SIM7"})

    assert response.status_code == 400
    message = response.get_json()["error"]
    assert "Another program holds the port" in message
    assert "private detail" not in message
    assert held_port.get_connection("SIM7") is None


def test_arrival_note_explains_a_lock_conflict(held_port, monkeypatch):
    monkeypatch.setattr("src.core.device_manager.connect_on_arrival_enabled", lambda: True)
    _client(held_port)
    held_port._fire_arrived(held_port.get_device("SIM7"))
    assert "Another program holds the port" in held_port.arrival_note("SIM7")


def test_terminal_explains_a_lock_conflict(held_port, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", Mock(side_effect=["/connect SIM7", "/quit"]))
    assert terminal.run(held_port, FlashEngine()) == 0
    assert "Another program holds the port" in capsys.readouterr().err
