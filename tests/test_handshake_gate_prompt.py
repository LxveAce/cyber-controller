"""A board waiting at its Dead Man's Switch prompt is never probed.

Identify writes `help` and `status`. At an unlock prompt those lines can count as wrong passwords,
and the firmware wipes the board after too many. The device manager watches every serial port it
opens for the prompt and gives it a moment to appear before a probe writes.
"""
from __future__ import annotations

import threading

import pytest

from src.core import device_manager as dm_module
from src.core.deadman_auth import REFUSED, UNLOCKED
from src.core.device_manager import DeviceManager, Origin, PortGated
from src.models.device import Device

PROMPT_LINE = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."
MARAUDER_HELP = ["ESP32 Marauder v1.9.1", "  scanall", "  sniffpmkid"]


class FakeSerial:
    """Stands in for SerialConnection: the manager builds it, listens to it, then opens it."""

    def __init__(self, port="COM7", baud=115200, line_ending="\n", *, on_open=(), reply=()):
        self.port = port
        self.is_connected = False
        self.writes: list[str] = []
        self._cbs: list = []
        self._on_open = list(on_open)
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
        for line in self._on_open:
            self.emit(line)

    def disconnect(self):
        self.is_connected = False

    def emit(self, line):
        for cb in list(self._cbs):
            cb(line)

    def write(self, text):
        self.writes.append(text)
        for line in self._reply:
            self.emit(line)

    def set_dtr(self, value):
        self.dtr = value


@pytest.fixture
def open_port(monkeypatch):
    """Open a fake serial port through the manager, the way a real one is opened."""
    def open_(**behaviour):
        conn = FakeSerial(**behaviour)
        monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: conn)
        manager = DeviceManager()
        manager.add_device(Device(port=conn.port))
        manager.open_connection(conn.port)
        return manager, conn
    return open_


def test_probe_writes_nothing_to_a_port_that_showed_the_prompt(open_port):
    manager, conn = open_port(on_open=["rst:0x1 (POWERON_RESET),boot:0x13", PROMPT_LINE])

    with pytest.raises(PortGated):
        manager.identify(conn.port, origin=Origin.PERSON, settle=0.05)
    assert conn.writes == []
    assert manager.gate(conn.port).prompt == PROMPT_LINE


def test_probe_waits_for_a_prompt_that_shows_just_after_open(open_port):
    manager, conn = open_port()
    threading.Timer(0.1, conn.emit, args=(PROMPT_LINE,)).start()

    with pytest.raises(PortGated):
        manager.identify(conn.port, origin=Origin.PERSON, settle=2.0)
    assert conn.writes == []


def test_probe_runs_once_the_settle_time_passes_without_a_prompt(open_port):
    manager, conn = open_port(reply=MARAUDER_HELP)

    result = manager.identify(conn.port, origin=Origin.PERSON, settle=0.05)
    assert result is not None and result.health == "alive"
    assert conn.writes == ["help", "status"]
    assert manager.gate(conn.port) is None


def test_a_prompt_that_shows_later_still_gates_the_port(open_port):
    manager, conn = open_port(reply=MARAUDER_HELP)
    manager.identify(conn.port, origin=Origin.PERSON, settle=0.05)
    conn.emit(PROMPT_LINE)

    assert manager.gate(conn.port) is not None
    conn.writes.clear()
    with pytest.raises(PortGated):
        manager.identify(conn.port, origin=Origin.PERSON, settle=0.05)
    assert conn.writes == []


def test_the_gate_is_forgotten_when_the_connection_closes(open_port):
    manager, conn = open_port(on_open=[PROMPT_LINE])
    assert manager.gate(conn.port) is not None

    manager.close_connection(conn.port)
    assert manager.gate(conn.port) is None


def test_a_dropped_connection_is_not_reported_as_gated(open_port):
    manager, conn = open_port(on_open=[PROMPT_LINE])
    conn.is_connected = False

    assert manager.gate(conn.port) is None
    with pytest.raises(dm_module.SendRefused):
        manager.unlock_gate(conn.port, "hunter2", timeout=0.05)
    assert conn.writes == []


def test_unlock_writes_exactly_one_line_and_lifts_the_gate(open_port):
    manager, conn = open_port(on_open=[PROMPT_LINE], reply=["ESP32 Marauder v1.9.1"])

    assert manager.unlock_gate(conn.port, "hunter2", timeout=1, settle=0.05) == UNLOCKED
    assert conn.writes == ["unlock hunter2"]
    assert manager.gate(conn.port) is None


def test_the_probe_gives_a_freshly_unlocked_board_time_to_show_its_prompt_again(open_port):
    manager, conn = open_port(on_open=[PROMPT_LINE], reply=["rst:0x1 (POWERON_RESET)"])
    assert manager.unlock_gate(conn.port, "nope", timeout=1, settle=0.0) == UNLOCKED
    conn.writes.clear()
    conn._reply = []
    threading.Timer(0.1, conn.emit, args=(PROMPT_LINE,)).start()

    with pytest.raises(PortGated):
        manager.identify(conn.port, origin=Origin.PERSON, settle=2.0)
    assert conn.writes == []


def test_a_refused_unlock_keeps_the_gate_and_the_attempt_count(open_port):
    manager, conn = open_port(
        on_open=[PROMPT_LINE], reply=["suicide-gate: wrong. attempts left: 1", PROMPT_LINE])

    assert manager.unlock_gate(conn.port, "nope", timeout=1) == REFUSED
    assert conn.writes == ["unlock nope"]
    assert manager.gate(conn.port).attempts_left == 1


def test_unlock_refuses_a_port_that_is_not_gated(open_port):
    manager, conn = open_port()
    with pytest.raises(dm_module.SendRefused):
        manager.unlock_gate(conn.port, "hunter2", timeout=0.05)
    assert conn.writes == []
