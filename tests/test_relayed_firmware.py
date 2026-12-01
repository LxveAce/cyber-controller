"""The firmware of the board an LxveNode relays is the one a person chose. The hub reads the
far board's lines with that firmware's parser from the moment it is chosen, and on every later
attach. Until one is chosen they are read as plain text. Lines are LxveOS's as lxveos_cli.c of
3b1c401 prints them (:1881)."""
from __future__ import annotations

import logging

import pytest

pytest.importorskip("flask")

from src.core.cross_comm_hub import CrossCommHub
from src.models.device import Device
from tests.test_web_send_gate import HDR
from tests.test_web_target_actions import (  # noqa: F401
    Workspace,
    _creds,
    safety_settings,
)

ROUTE = "/api/device/relayed-firmware"
NOT_A_RELAY = "{} is not an LxveNode, so it relays nothing."
NOT_KNOWN = "{} is not a firmware the app knows."
ARMED = "arm state: armed"


class Relay(Workspace):
    """The app over stand-in ports, with the hub built before any connection opens, as the web
    runtime builds it."""

    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)

    def start(self, **kwargs):
        client = super().start(hub=False, **kwargs)
        self.app.config["cc_hub"] = self.hub
        return client

    def node(self, port="COM9", firmware="lxvenode"):
        """The board on *port*, connected. Gives its Device and its stand-in connection."""
        conn = self.open(port, firmware)
        return self.dm.get_device(port), conn

    def connect(self, device: Device):
        """Register *device* and open a connection to its port. Gives the stand-in."""
        self.open(device.port)
        self.dm.close_connection(device.port)
        self.dm.add_device(device)
        return self.dm.open_connection(device.port, owner="web")


@pytest.fixture
def ws(monkeypatch, safety_settings):  # noqa: F811
    apps: list = []
    workspace = Relay(monkeypatch, apps)
    yield workspace
    workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def test_the_far_board_s_lines_are_read_by_the_firmware_a_person_chose(ws):
    node, conn = ws.node()
    assert ws.hub.set_relayed_firmware("COM9", "lxveos") == "lxveos"
    conn.emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("lxveos", "armed")


def test_until_a_firmware_is_chosen_the_far_board_s_lines_are_plain_text(ws):
    node, conn = ws.node()
    conn.emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("", "")


def test_an_empty_choice_reads_the_far_board_s_lines_as_plain_text_again(ws):
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    assert ws.hub.set_relayed_firmware("COM9", "") == ""
    conn.emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("", "")


def test_the_choice_is_kept_by_the_name_the_app_knows_the_firmware_by(ws):
    node, _conn = ws.node()
    assert ws.hub.set_relayed_firmware("COM9", "LxveOS") == "lxveos"
    assert node.relayed_firmware == "lxveos"


def test_a_name_the_app_does_not_know_is_refused_and_changes_nothing(ws):
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    for name in ("nosuch", "generic"):
        with pytest.raises(ValueError) as refused:
            ws.hub.set_relayed_firmware("COM9", name)
        assert str(refused.value) == NOT_KNOWN.format(name)
    conn.emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("lxveos", "armed")


NODE_ITSELF = "{} is the node's own firmware. Name the firmware of the board behind it."


@pytest.mark.parametrize("name", ["lxvenode", "LxveNode"])
def test_the_node_s_own_firmware_is_refused_as_the_far_board_s(ws, name):
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    with pytest.raises(ValueError) as refused:
        ws.hub.set_relayed_firmware("COM9", name)
    assert str(refused.value) == NODE_ITSELF.format(name)
    conn.emit(rx("LXNODE/1 link tier=lora"))
    assert (node.relayed_firmware, node.link) == ("lxveos", {})


def test_the_route_refuses_the_node_s_own_firmware_in_the_same_words(ws):
    ws.node()
    ws.start()
    answer = choose(ws, {"port": "COM9", "firmware": "lxvenode"})
    assert (answer.status_code, answer.get_json()) == (
        400, {"error": NODE_ITSELF.format("lxvenode")})
    assert ws.dm.get_device("COM9").relayed_firmware == ""


def rx(text: str) -> str:
    return "LXNODE/1 rx payload=" + text.encode().hex()


@pytest.mark.parametrize("firmware", ["marauder", ""])
def test_a_port_that_is_not_an_lxvenode_is_refused(ws, firmware):
    board, _conn = ws.node("COM7", firmware)
    with pytest.raises(ValueError) as refused:
        ws.hub.set_relayed_firmware("COM7", "lxveos")
    assert str(refused.value) == NOT_A_RELAY.format("COM7")
    assert board.relayed_firmware == ""


def test_a_port_with_no_board_is_refused(ws):
    with pytest.raises(ValueError) as refused:
        ws.hub.set_relayed_firmware("COM5", "lxveos")
    assert str(refused.value) == NOT_A_RELAY.format("COM5")


def test_a_choice_made_before_the_connection_is_read_when_it_opens(ws):
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="lxveos")
    ws.connect(node).emit(ARMED)
    assert node.arm_state == "armed"


def test_a_board_that_becomes_an_lxvenode_is_read_by_its_chosen_firmware(ws):
    node = Device(port="COM9", firmware="marauder", relayed_firmware="lxveos")
    conn = ws.connect(node)
    ws.dm.set_firmware("COM9", "lxvenode")
    conn.emit(ARMED)
    assert node.arm_state == "armed"


def test_a_board_that_is_no_lxvenode_is_attached_without_a_failure(ws, caplog):
    with caplog.at_level(logging.ERROR, logger="src.core.cross_comm_hub"):
        ws.node("COM7", "marauder")
        ws.dm.set_firmware("COM7", "lxveos")
    assert caplog.records == []


def test_the_choice_is_kept_with_the_device_as_its_firmware_is():
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="lxveos")
    said = node.to_dict()
    assert said["relayed_firmware"] == "lxveos"
    assert Device.from_dict(said).relayed_firmware == "lxveos"


# -- the route ---------------------------------------------------------------------------------

def choose(ws, body, headers=HDR):
    return ws.client.post(ROUTE, json=body, headers=headers)


def test_the_route_sets_the_firmware_the_far_board_runs(ws):
    node, conn = ws.node()
    ws.start()
    answer = choose(ws, {"port": "COM9", "firmware": "LxveOS"})
    assert (answer.status_code, answer.get_json()) == (
        200, {"port": "COM9", "relayed_firmware": "lxveos"})
    conn.emit(ARMED)
    assert node.arm_state == "armed"


@pytest.mark.parametrize(("port", "firmware", "words"), [
    ("COM9", "nosuch", NOT_KNOWN.format("nosuch")),
    ("COM7", "lxveos", NOT_A_RELAY.format("COM7"))])
def test_the_route_refuses_in_the_same_words(ws, port, firmware, words):
    ws.node()
    ws.node("COM7", "marauder")
    ws.start()
    answer = choose(ws, {"port": port, "firmware": firmware})
    assert (answer.status_code, answer.get_json()) == (400, {"error": words})
    assert ws.dm.get_device(port).relayed_firmware == ""


def test_the_route_refuses_a_port_the_app_does_not_know(ws, monkeypatch):
    ws.start()
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: [])
    answer = choose(ws, {"port": "COM5", "firmware": "lxveos"})
    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "Unknown/unregistered port: COM5"})


def test_the_route_refuses_a_port_that_is_no_name(ws):
    ws.node()
    ws.start()
    answer = choose(ws, {"port": ["COM9"], "firmware": "lxveos"})
    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "Unknown/unregistered port: ['COM9']"})


@pytest.mark.parametrize("firmware", [None, 3, ["lxveos"]])
def test_the_route_refuses_a_firmware_that_is_no_name(ws, firmware):
    ws.node()
    ws.start()
    answer = choose(ws, {"port": "COM9", "firmware": firmware})
    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "firmware is the name of a firmware, or empty."})


def test_the_route_asks_for_the_request_token(ws):
    node, _conn = ws.node()
    ws.start()
    answer = choose(ws, {"port": "COM9", "firmware": "lxveos"}, headers={})
    assert answer.status_code == 403
    assert node.relayed_firmware == ""


def test_the_route_asks_for_a_session(ws):
    node, _conn = ws.node()
    ws.start()
    with ws.client.session_transaction() as sess:
        sess.clear()
    answer = choose(ws, {"port": "COM9", "firmware": "lxveos"})
    assert answer.status_code == 401
    assert node.relayed_firmware == ""


def test_the_route_says_when_the_device_layer_is_not_running(ws):
    ws.node()
    ws.start()
    ws.app.config["cc_hub"] = None
    answer = choose(ws, {"port": "COM9", "firmware": "lxveos"})
    assert (answer.status_code, answer.get_json()) == (
        503, {"error": "The device layer is not running in this window."})
