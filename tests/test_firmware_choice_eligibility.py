"""The web choice is for a line based board with its own commands."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, PortState, can_choose_firmware
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.protocols import list_protocols
from src.ui.web.app import create_app
from tests.test_broadcast import _Bus
from tests.test_node_link import _pair
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    raw = False

    def __init__(self, port):
        super().__init__(port)
        self.byte_listeners = []

    def set_dtr(self, value):
        self.dtr = value

    def on_bytes(self, cb):
        self.byte_listeners.append(cb)

    def remove_byte_callback(self, cb):
        self.byte_listeners.remove(cb)

    def remove_state_callback(self, cb):
        pass


def client_for(dm, monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    return client


@pytest.mark.parametrize("firmware", ["meshtastic", "lxvenode"])
def test_route_refuses_a_stream_or_node_without_a_board_write(monkeypatch, tmp_path, firmware):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    CrossCommHub(bench.dm)
    client = client_for(bench.dm, monkeypatch, tmp_path)

    response = client.post("/api/device/firmware", json={"port": PORT, "firmware": firmware},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert "Identify" in response.get_json()["error"]
    assert bench.dm.get_device(PORT).firmware == "marauder"
    assert (board.wire, board.raw) == ([], False)


def test_line_firmware_without_a_stop_line_gets_the_right_refusal(monkeypatch, tmp_path):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    client = client_for(bench.dm, monkeypatch, tmp_path)

    response = client.post("/api/device/firmware",
                           json={"port": PORT, "firmware": "bluestress"},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert "no STOP ALL line" in response.get_json()["error"]
    assert "Identify" in response.get_json()["error"]
    assert bench.dm.get_device(PORT).firmware == "marauder"
    assert board.wire == []


def test_bruce_scan_table_does_not_allow_a_hand_choice_without_a_stop_line(monkeypatch, tmp_path):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    client = client_for(bench.dm, monkeypatch, tmp_path)
    device = bench.dm.get_device(PORT)
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED

    response = client.post("/api/device/firmware",
                           json={"port": PORT, "firmware": "bruce"},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "This firmware has no STOP ALL line, so a press of STOP ALL would send nothing to a board "
        "chosen as it. Press Identify to name the board.")
    assert device.firmware == "marauder" and not device.firmware_forced
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert board.wire == []


def test_every_registered_firmware_needs_a_line_command_and_a_stop_row_for_hand_choice():
    expected = {
        "marauder": True,
        "ghost-esp": True,
        "bruce": False,
        "flipper": True,
        "halehound": False,
        "lxveos": True,
        "lxvenode": False,
        "meshtastic": False,
        "esp32-div": False,
        "esp32-div-serial": False,
        "bw16": True,
        "bluejammer": False,
        "nrf-bluenullifier2": False,
        "bluestress": False,
        "flock-you": False,
        "drone-mesh": False,
        "csi-sensor": False,
        "esp_at": False,
        "quartermaster-node": True,
        "dragon-detector": False,
        "generic": False,
        "raw": False,
    }
    assert set(list_protocols()) == set(expected)
    for firmware, permitted in expected.items():
        assert can_choose_firmware(firmware) is permitted, firmware


def test_route_refuses_to_choose_a_node_links_own_firmware(monkeypatch, tmp_path):
    host, host_gateway, _node, _node_gateway = _pair()
    dm = DeviceManager()
    device = Device(port=host.port, firmware="lxvenode")
    dm.add_device(device)
    dm.attach_connection(device, host)
    client = client_for(dm, monkeypatch, tmp_path)

    response = client.post("/api/device/firmware",
                           json={"port": host.port, "firmware": "marauder"},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert "Identify" in response.get_json()["error"]
    assert device.firmware == "lxvenode" and not device.firmware_forced
    assert host_gateway.sent == []


def test_node_link_replaced_after_route_check_is_refused(monkeypatch, tmp_path):
    host, host_gateway, _node, _node_gateway = _pair()
    dm = DeviceManager()
    device = Device(port=host.port, firmware="lxvenode")
    dm.add_device(device)
    dm.attach_connection(device, host)
    client = client_for(dm, monkeypatch, tmp_path)
    get_connection = dm.get_connection
    seen = []

    def older_view(port):
        seen.append(port)
        return (SimpleNamespace(gateway_port=None) if len(seen) == 1
                else get_connection(port))

    monkeypatch.setattr(dm, "get_connection", older_view)
    response = client.post("/api/device/firmware",
                           json={"port": host.port, "firmware": "marauder"},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert device.firmware == "lxvenode" and not device.firmware_forced
    assert host_gateway.sent == []


def test_direct_legacy_node_choice_cannot_claim_that_a_plain_board_has_nothing_to_stop(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    assert bench.dm.set_firmware(PORT, "lxvenode", forced=True, require_live=True)

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert board.wire == []
    assert "nothing of its own to stop" not in plan.skipped[0][2]
    assert "may still be transmitting" in plan.skipped[0][2]
