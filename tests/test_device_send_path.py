"""One way to write a command to a device.

Every surface sends through ``DeviceManager.send_text``: it refuses a port waiting at its Dead
Man's Switch prompt, stamps the terminator the firmware reads, refuses a device with no text
channel, and tells listeners what was sent so scan state stays in step.
"""
from __future__ import annotations

import pytest

from src.core import device_manager as dm_module
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, PortGated, SendRefused
from src.core.node_link import NodeLink
from src.models.device import Device
from src.protocols.marauder import MarauderProtocol
from tests.marauder_lines import start_scanall
from tests.ports import PERSON

PROMPT_LINE = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."


class FakeSerial:
    #: Its DTR line, low as a port opens unless a person said the board is a Flipper.
    dtr = False

    def __init__(self, port="COM7", baud=115200, line_ending="\n"):
        self.port = port
        self.line_ending = line_ending
        self.is_connected = False
        self.wire: list[str] = []
        self._cbs: list = []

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

    def set_dtr(self, value):
        self.dtr = value

    @property
    def dtr_taken(self):
        return self.dtr

    def write(self, text):
        self.dtr_at_write = self.dtr_taken
        self.wire.append(text + self.line_ending)


@pytest.fixture
def open_port(monkeypatch):
    def open_(firmware="", manager=None):
        conn = FakeSerial()
        monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: conn)
        manager = manager or DeviceManager()
        manager.add_device(Device(port=conn.port, firmware=firmware))
        manager.open_connection(conn.port)
        return manager, conn
    return open_


def test_the_terminator_follows_the_firmware_known_at_send_time(open_port):
    manager, conn = open_port()
    manager.send_text(conn.port, "help", origin=PERSON)
    manager.set_firmware(conn.port, "flipper")
    manager.send_text(conn.port, "device_info", origin=PERSON)
    manager.set_firmware(conn.port, "esp_at")
    manager.send_text(conn.port, "AT+GMR", origin=PERSON)

    assert conn.wire == ["help\n", "device_info\r", "AT+GMR\r\n"]


def test_a_gated_port_is_refused_and_nothing_is_written(open_port):
    manager, conn = open_port()
    conn.emit(PROMPT_LINE)

    with pytest.raises(PortGated) as refusal:
        manager.send_text(conn.port, "help", origin=PERSON)
    assert "Dead Man's Switch" in str(refusal.value)
    assert conn.wire == []


def test_a_node_link_writes_nothing_through_a_gateway_waiting_at_its_prompt(open_port):
    # A node link's frames travel over its gateway's serial port, so that port's prompt gates it.
    manager, gateway = open_port()
    link = NodeLink(gateway, bytes(32), 5)
    manager.attach_connection(Device(port=link.port, firmware="node"), link)
    manager.send_text(link.port, "scanap", origin=PERSON)
    assert len(gateway.wire) == 1

    gateway.emit(PROMPT_LINE)
    with pytest.raises(PortGated):
        manager.send_text(link.port, "scanap", origin=PERSON)
    with pytest.raises(PortGated):
        manager.identify(link.port, origin=PERSON, settle=0.05)
    assert len(gateway.wire) == 1


def test_a_node_link_is_unlocked_by_answering_its_gateway(open_port):
    manager, gateway = open_port()
    link = NodeLink(gateway, bytes(32), 5)
    manager.attach_connection(Device(port=link.port, firmware="node"), link)
    gateway.emit(PROMPT_LINE)

    manager.unlock_gate(link.port, "hunter2", timeout=0.05)
    assert gateway.wire == ["unlock hunter2\n"]


def test_a_device_without_a_text_channel_is_refused(open_port):
    manager, conn = open_port(firmware="meshtastic")

    with pytest.raises(SendRefused):
        manager.send_text(conn.port, "nodes", origin=PERSON)
    assert conn.wire == []


def test_a_port_without_a_live_connection_is_refused():
    manager = DeviceManager()
    manager.add_device(Device(port="COM7"))
    with pytest.raises(SendRefused):
        manager.send_text("COM7", "help", origin=PERSON)


def test_listeners_hear_what_was_sent_and_cannot_fail_the_send(open_port):
    manager, conn = open_port(firmware="marauder")
    heard = []

    def broken(_port, _command):
        raise RuntimeError("listener bug")

    manager.on_command_sent(broken)
    manager.on_command_sent(lambda port, command: heard.append((port, command)))
    manager.send_text(conn.port, "scanall", origin=PERSON)
    assert heard == [(conn.port, "scanall")]
    assert conn.wire == ["scanall\n"]

    conn.emit(PROMPT_LINE)
    with pytest.raises(PortGated):
        manager.send_text(conn.port, "stopscan", origin=PERSON)
    assert heard == [(conn.port, "scanall")]


def test_a_removed_listener_hears_nothing(open_port):
    manager, conn = open_port()
    heard = []
    manager.on_command_sent(heard.append)
    manager.remove_command_sent_callback(heard.append)
    manager.send_text(conn.port, "help", origin=PERSON)
    assert heard == []


def test_any_sender_resets_the_scan_state_the_hub_keeps(open_port):
    manager = DeviceManager()
    hub = CrossCommHub(manager)
    manager, conn = open_port(firmware="marauder", manager=manager)
    parser = hub.ingestor.parser_for(conn.port)
    assert isinstance(parser, MarauderProtocol)
    start_scanall(parser)
    conn.emit("-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: HomeNet 31 04")
    assert parser._ap_indices == {"aa:bb:cc:11:22:33": 0}

    manager.send_text(conn.port, "clearlist -a", origin=PERSON)
    assert parser._ap_indices == {}


def test_the_routed_sink_refuses_a_gated_port(open_port):
    manager = DeviceManager()
    hub = CrossCommHub(manager)
    manager, conn = open_port(firmware="marauder", manager=manager)
    conn.emit(PROMPT_LINE)

    assert hub.send_to_port(conn.port, "scanall") is False
    assert conn.wire == []


def test_closing_the_hub_removes_its_listener(open_port):
    manager = DeviceManager()
    hub = CrossCommHub(manager)
    assert manager._on_command_sent
    hub.close()
    assert manager._on_command_sent == []
