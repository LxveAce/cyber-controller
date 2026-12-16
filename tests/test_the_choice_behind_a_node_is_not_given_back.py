"""A firmware choice survives a reconnect on the same node record only. USB identity can't prove
that a returning node or its remote board is the same. Reusing the choice could understate a
command's danger. A replacement record or app restart needs a fresh choice. See
lxveos_cli.c:1881 at 3b1c401.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate, node_provision, safety
from src.core.device_manager import DeviceManager
from src.core.nodes_controller import NodesController
from src.core.port_arbitration import PortArbiter
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from src.ui.web.workspace.kit import registry, routes
from tests import test_web_send_gate
from tests.test_relayed_firmware import ROUTE, ws  # noqa: F401
from tests.test_web_send_gate import FakeSerial
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.test_what_a_relay_s_far_board_raises import NOT_READ

ARMED = "arm state: armed"
# LxveOS's stop of its portal reads as safe there, and as lab-only by the worst reading.
STOP = "evilportal stop"


class RelayPort(FakeSerial):
    """The port arbiter releases a claim on the disconnect notification."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.listeners = []

    def on_state_change(self, cb):
        self.listeners.append(cb)

    def disconnect(self):
        super().disconnect()
        for notify in self.listeners:
            notify(ConnectionState.DISCONNECTED)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(DeviceManager, "scan_ports", lambda *args: [])
    monkeypatch.setattr(test_web_send_gate, "FakeSerial", RelayPort)
    monkeypatch.setattr(test_web_send_gate, "DeviceManager", lambda: DeviceManager(arbiter=PortArbiter()))


def board(serial="0001", firmware="lxvenode") -> Device:
    # A CP2102, the bridge of the Heltec LoRa V3 (src/core/device_detect.py).
    return Device(port="COM9", firmware=firmware, serial_number=serial, vid="10C4", pid="EA60")


@pytest.fixture
def chosen(ws):  # noqa: F811
    """COM9, an LxveNode whose far board a person said runs LxveOS, unplugged."""
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.remove_device("COM9", gone=True)
    return ws


def plug(ws, device: Device):  # noqa: F811
    """*device* found on COM9 again, and connected. Gives its stand-in connection."""
    ws.dm.add_device(device)
    return ws.dm.open_connection("COM9", owner="web")


def test_the_choice_stays_while_the_node_s_record_stays(ws):  # noqa: F811
    node = board()
    ws.connect(node)
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.close_connection("COM9")
    ws.dm.open_connection("COM9", owner="web").emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("lxveos", "armed")


@pytest.mark.parametrize("serial", ["0001", "N2", ""])
def test_a_node_back_on_its_port_is_given_no_choice_whatever_its_usb_identity(chosen, serial):
    back = board(serial)
    plug(chosen, back).emit(ARMED)
    assert (back.relayed_firmware, back.arm_state) == ("", "")
    assert arm_gate.not_known(back)["words"] == NOT_READ
    assert safety.command_danger(STOP, back.firmware, back.relays) == "lab-only"


def test_a_node_away_with_only_a_choice_is_not_kept(chosen):
    assert chosen.dm.list_gone() == []


def test_a_record_put_over_the_node_s_own_is_given_no_choice(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    over = board()
    ws.dm.add_device(over)
    assert over.relayed_firmware == ""


def test_a_record_that_comes_with_a_choice_of_its_own_keeps_its_own(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    over = Device(port="COM9", firmware="lxvenode", relayed_firmware="marauder")
    ws.dm.add_device(over)
    assert over.relayed_firmware == "marauder"


def test_a_node_a_person_removed_takes_its_choice_with_it(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.remove_device("COM9")
    back = board()
    ws.dm.add_device(back)
    assert back.relayed_firmware == ""


def test_a_new_start_of_the_app_shows_no_choice(ws):  # noqa: F811
    ws.node()
    ws.start()
    listed = ws.client.get("/api/devices").get_json()
    devices = listed if isinstance(listed, list) else listed["devices"]
    assert [d["relayed_firmware"] for d in devices if d["port"] == "COM9"] == [""]


def test_nodes_discovery_includes_the_link_panel_and_its_commands():
    script = "pages/devices/nodes/node-desk.js"
    hosts = [module for module in routes.discover() if script in module["extensions"]]
    host, = hosts
    assert host["slug"] == host["page"] == "nodes"
    assert {"name": "node-desk", "title": "Pairing and gateway status"} in host["panels"]
    bundle, = registry.load_manifests({"pages/devices/nodes.json"})
    commands = {item["id"] for item in bundle["commands"]}
    assert {"nodes.pair", "nodes.pairAgain", "nodes.status", "nodes.parser"} <= commands


def test_reported_name_is_separate_from_selecting_and_clearing_the_parser(ws):  # noqa: F811
    node, _ = ws.node()
    node.telemetry["target_said"] = "marauder"
    ws.node("COM7", "marauder")
    client = ws.start()
    data = client.get(ROUTE).get_json()
    assert "lxveos" in data["parsers"]
    assert not {"generic", "lxvenode"}.intersection(data["parsers"])
    relay, = data["relays"]
    assert relay["connected"] and not relay["simulated"]
    assert relay["reported"] == "marauder" and relay["relayed_firmware"] == ""
    request = dict(port="COM9", generation=relay["generation"], previous="", firmware="lxveos")
    assert client.post(ROUTE, json=request).status_code == 403
    assert ws.post(ROUTE, request).get_json()["relayed_firmware"] == "lxveos"
    assert ws.post(ROUTE, request).status_code == 409
    assert ws.post(ROUTE, dict(request, previous="lxveos", firmware="")).status_code == 200
    assert node.relayed_firmware == ""
    assert ws.app.test_client().get(ROUTE).status_code == 401


def test_a_review_cannot_follow_a_port_to_another_device(ws):  # noqa: F811
    ws.connect(board())
    relay, = ws.start().get(ROUTE).get_json()["relays"]
    ws.dm.remove_device("COM9")
    request = dict(port="COM9", generation=relay["generation"], previous="", firmware="lxveos")
    assert ws.post(ROUTE, request).status_code == 409
    replacement = board()
    plug(ws, replacement)
    assert ws.post(ROUTE, request).status_code == 409
    assert replacement.relayed_firmware == ""


def test_simulation_cannot_bind_a_board_parser_even_with_an_old_client(ws):  # noqa: F811
    node, link = ws.node()
    link.simulated = True
    client = ws.start()
    relay, = client.get(ROUTE).get_json()["relays"]
    assert relay["simulated"] and relay["relayed_firmware"] == ""
    request = dict(port=node.port, firmware="lxveos")
    assert ws.post(ROUTE, request).status_code == 409
    assert ws.post(ROUTE, dict(request, previous="", generation=relay["generation"])).status_code == 409
    link.emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("", "")
    ws.dm.remove_device(node.port)
    assert client.get(ROUTE).get_json()["relays"] == []


def test_failed_pairing_preserves_the_attached_peer(monkeypatch):
    dm = DeviceManager()
    gateway = FakeSerial("gateway")
    gateway.connect()
    dm.attach_connection(Device(port=gateway.port), gateway)
    peer = FakeSerial("node:7")
    peer.connect()
    peer.gateway_port = gateway.port
    peer.on_rx_advance = lambda callback: None
    monkeypatch.setattr(node_provision, "open_node_link", lambda *args, **kwargs: peer)

    def refuse(*args, **kwargs):
        raise node_provision.NodeProvisionError("Pairing refused")

    monkeypatch.setattr(node_provision, "enroll_node", refuse)
    controller = NodesController(dm, vault_getter=dict, enrollment=object())
    controller.attach_via_port(7, gateway.port, label="Ridge")
    received = []
    peer.on_line(received.append)
    with pytest.raises(node_provision.NodeProvisionError):
        controller.pair(7, rotate=True)
    assert controller.attached_ids() == [7]
    assert dm.get_connection(peer.port) is peer and peer.is_connected
    dm.get_connection(peer.port).emit("still here")
    assert received == ["still here"]
