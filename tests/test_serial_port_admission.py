"""Serial admission races with a simulated transport and a flash backend."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from src.core import device_manager
from src.core.device_manager import DeviceManager, Origin, SendRefused
from src.core.flash_engine import FirmwareProfile, FlashEngine
from src.core.port_arbitration import PortBusy
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.device import Device

PORT = "simulated-admission"


class FakeSerial(SerialConnection):
    def connect(self):
        self._serial = object()
        self._state = ConnectionState.CONNECTED
        self.lines = []

    def disconnect(self):
        self._serial = None
        self._state = ConnectionState.DISCONNECTED
        for callback in tuple(self._state_callbacks):
            callback(self._state)

    def write(self, command):
        self.lines.append(command)


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(device_manager, "SerialConnection", FakeSerial)
    dm = DeviceManager()
    dm.add_device(Device(port=PORT))
    yield dm
    dm.close_connection(PORT)


def test_flash_cannot_enter_during_connect_or_before_open_observers(manager, monkeypatch):
    connecting, connected = Event(), Event()
    published, observed = Event(), Event()
    connect = FakeSerial.connect

    def pause_connect(conn):
        connecting.set()
        assert connected.wait(3)
        connect(conn)

    def first_observer(port, conn):
        published.set()
        assert observed.wait(3)

    manager.on_connection_opened(first_observer)
    monkeypatch.setattr(FakeSerial, "connect", pause_connect)
    engine = FlashEngine()
    tool = Mock(return_value=True)
    monkeypatch.setitem(engine._backends, "simulated", tool)
    profile = FirmwareProfile(backend="simulated")
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(manager.open_connection, PORT)
        try:
            assert connecting.wait(3)
            assert manager.get_connection(PORT) is None
            with pytest.raises(SendRefused):
                manager.send_text(PORT, "status", origin=Origin.PERSON)
            assert engine.flash_outcome(PORT, profile).busy
            connected.set()
            assert published.wait(3)
            assert engine.flash_outcome(PORT, profile).busy
            manager.send_text(PORT, "status", origin=Origin.PERSON)
            tool.assert_not_called()
        finally:
            connected.set()
            observed.set()
        conn = opening.result(timeout=3)
    assert conn.lines == ["status"]
    manager.close_connection(PORT)
    assert engine.flash_outcome(PORT, profile).ok
    tool.assert_called_once()


@pytest.mark.parametrize("attach", [False, True])
def test_flash_owner_excludes_serial_before_publication(manager, monkeypatch, attach):
    opened = Mock()
    manager.on_connection_opened(opened)
    device = manager.get_device(PORT)
    candidate = FakeSerial(PORT)
    if attach:
        candidate.connect()
    connect = Mock(side_effect=AssertionError("Busy port was opened"))
    monkeypatch.setattr(FakeSerial, "connect", connect)
    try:
        with FlashEngine()._port_guard(PORT, "flash"):
            with pytest.raises(PortBusy):
                if attach:
                    manager.attach_connection(device, candidate, owner="terminal")
                else:
                    manager.open_connection(PORT, owner="terminal")
            connect.assert_not_called()
            opened.assert_not_called()
            assert manager.get_connection(PORT) is None
            assert manager.bind(PORT) is None
            assert not device.connected
            with pytest.raises(SendRefused):
                manager.send_text(PORT, "status", origin=Origin.PERSON)
    finally:
        if attach:
            candidate.disconnect()


@pytest.mark.parametrize("retained", [False, True])
def test_failed_startup_keeps_only_an_unreleased_handle(manager, monkeypatch, retained):
    opened = Mock()
    manager.on_connection_opened(opened)
    candidates = []

    def fail(conn):
        candidates.append(conn)
        if retained:
            conn._serial = object()
        raise OSError("Simulated startup failure")

    monkeypatch.setattr(FakeSerial, "connect", fail)
    with pytest.raises(OSError, match="Simulated startup failure"):
        manager.open_connection(PORT, owner="terminal")
    opened.assert_not_called()
    assert not manager.get_device(PORT).connected
    assert manager.get_connection(PORT) is None
    if retained:
        with pytest.raises(PortBusy):
            manager.port_arbiter.reserve(PORT)
        candidates[0].disconnect()
    manager.port_arbiter.reserve(PORT).close()


def test_serial_claim_lasts_through_the_last_shared_owner(manager):
    first = manager.open_connection(PORT, owner="terminal")
    assert manager.open_connection(PORT, owner="monitor") is first
    manager.close_connection(PORT, "terminal")
    with pytest.raises(PortBusy):
        manager.port_arbiter.reserve(PORT)
    manager.send_text(PORT, "status", origin=Origin.PERSON)
    assert first.lines == ["status"]
    manager.close_connection(PORT, "monitor")
    manager.port_arbiter.reserve(PORT).close()
