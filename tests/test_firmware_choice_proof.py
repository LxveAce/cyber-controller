"""A chosen name cannot borrow proof from the earlier firmware."""
from __future__ import annotations

import time

import pytest

from src.core.device_manager import DeviceManager, NotIdentified, Origin, PortState
from src.models.device import Device
from tests.test_device_handshake import GHOST_HELP, MARAUDER_HELP
from tests.test_node_link import _pair, pump
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def test_choice_drops_old_proof_until_its_own_identify_answers(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED

    assert bench.dm.set_firmware(PORT, "ghost-esp", forced=True, require_live=True)
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        bench.dm.send_text(PORT, "scanap", origin=Origin.AUTOMATIC)
    assert board.wire == []

    def answer():
        board.on_write = None
        for line in GHOST_HELP:
            board.prints(line)

    board.on_write = answer
    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and result.firmware == "ghost-esp"
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert bench.dm.get_device(PORT).firmware_forced is True


def test_same_name_choice_and_clear_keep_its_proof_but_advance_generation(monkeypatch):
    bench = Bench(monkeypatch)
    bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    before = bench.dm.stop_selection(PORT).generation

    assert bench.dm.set_firmware(PORT, "marauder", forced=True, require_live=True)
    chosen = bench.dm.stop_selection(PORT).generation
    assert chosen > before
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED

    assert bench.dm.set_firmware(PORT, "marauder", forced=True, require_live=True)
    repeated = bench.dm.stop_selection(PORT).generation
    assert repeated > chosen
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED

    assert bench.dm.clear_firmware_choice(PORT) == "marauder"
    assert bench.dm.stop_selection(PORT).generation > repeated
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED


class AuthenticatedLink:
    is_connected = True

    def __init__(self):
        self.authenticated_at = time.monotonic()

    def write(self, text):
        raise AssertionError("a firmware choice wrote to the link")


def test_choice_drops_a_links_authentication_proof_too():
    dm = DeviceManager()
    device = Device(port="node:9", firmware="marauder")
    dm.add_device(device)
    link = AuthenticatedLink()
    dm.attach_connection(device, link)
    assert dm.port_state(device.port) is PortState.IDENTIFIED

    assert dm.set_firmware(device.port, "ghost-esp", forced=True, require_live=True)

    assert dm.port_state(device.port) is PortState.UNKNOWN
    assert link.authenticated_at is None


def test_choice_drops_real_nodelink_proof_over_stand_in_gateways():
    host, host_gateway, node, node_gateway = _pair()
    node.write("hello")
    pump(node_gateway, host_gateway)
    assert host.authenticated_at is not None
    dm = DeviceManager()
    device = Device(port=host.port, firmware="marauder")
    dm.add_device(device)
    dm.attach_connection(device, host)
    assert dm.port_state(device.port) is PortState.IDENTIFIED

    assert dm.set_firmware(device.port, "ghost-esp", forced=True, require_live=True)

    assert host.authenticated_at is None
    assert dm.port_state(device.port) is PortState.UNKNOWN
    assert host_gateway.sent == []


class AnsweringLink(AuthenticatedLink):
    def __init__(self):
        super().__init__()
        self.callbacks = []

    def on_line(self, cb):
        self.callbacks.append(cb)

    def remove_line_callback(self, cb):
        self.callbacks.remove(cb)

    def write(self, text):
        for line in MARAUDER_HELP:
            for cb in list(self.callbacks):
                cb(line)


def test_identify_keeps_its_own_answered_link_proof():
    dm = DeviceManager()
    device = Device(port="node:9", firmware="ghost-esp")
    dm.add_device(device)
    link = AnsweringLink()
    dm.attach_connection(device, link)

    result = dm.identify(device.port, origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and result.firmware == "marauder"
    assert device.firmware == "marauder"
    assert dm.port_state(device.port) is PortState.IDENTIFIED
