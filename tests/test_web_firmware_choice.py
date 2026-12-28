from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager, PortState
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app


class Connection:
    is_connected = True

    def __init__(self):
        self.writes = []

    def write(self, text):
        self.writes.append(text)


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    dm = DeviceManager()
    device = Device(port="TEST_PORT", connected=True)
    dm.add_device(device)
    connection = Connection()
    dm.attach_connection(device, connection)
    app, _ = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    return dm, connection, client


def post(client, firmware, *, port="TEST_PORT", token=True):
    headers = {"X-CSRF-Token": "tok"} if token else {}
    return client.post("/api/device/firmware", json={"port": port, "firmware": firmware},
                       headers=headers)


def test_choose_and_clear_firmware_without_board_write(workspace):
    dm, connection, client = workspace
    chosen = post(client, "Ghost ESP")
    assert chosen.status_code == 200
    body = chosen.get_json()
    assert body["firmware"] == "ghost-esp"
    assert body["firmware_forced"] is True
    assert body["port_state"] == PortState.UNKNOWN.value
    assert "not proved" in body["message"]
    assert dm.get_device("TEST_PORT").firmware == "ghost-esp"
    assert dm.get_device("TEST_PORT").firmware_forced is True

    cleared = post(client, "")
    assert cleared.status_code == 200
    body = cleared.get_json()
    assert body["firmware"] == ""
    assert body["firmware_forced"] is False
    assert body["port_state"] == PortState.UNKNOWN.value
    assert ("A new press of STOP ALL will send this board nothing until it has a name."
            in body["message"])
    assert connection.writes == []


@pytest.mark.parametrize("firmware", ["bogus", "generic", "raw", 3])
def test_bad_firmware_is_refused_without_change(workspace, firmware):
    dm, connection, client = workspace
    response = post(client, firmware)
    assert response.status_code == 400
    assert dm.get_device("TEST_PORT").firmware == ""
    assert connection.writes == []


def test_missing_or_dead_port_is_refused(workspace):
    dm, connection, client = workspace
    assert post(client, "ghost-esp", port="MISSING").status_code == 400
    connection.is_connected = False
    assert post(client, "ghost-esp").status_code == 400
    assert dm.get_device("TEST_PORT").firmware == ""


def test_port_that_dies_after_the_route_check_is_not_changed(workspace, monkeypatch):
    dm, connection, client = workspace
    state = dm.port_state

    def dies_after_check(port):
        observed = state(port)
        connection.is_connected = False
        return observed

    monkeypatch.setattr(dm, "port_state", dies_after_check)
    response = post(client, "ghost-esp")

    assert response.status_code == 400
    assert dm.get_device("TEST_PORT").firmware == ""


def test_route_requires_session_and_request_token(workspace):
    _, connection, client = workspace
    assert post(client, "ghost-esp", token=False).status_code == 403
    with client.session_transaction() as session:
        session.clear()
    assert post(client, "ghost-esp").status_code == 401
    assert connection.writes == []
