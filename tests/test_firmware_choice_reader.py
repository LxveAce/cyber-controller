from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import serial_handler
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, PortState
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.device import Device
from tests.test_bytes_are_heard import _Reads
from tests.test_identify_a_name_through_the_reader import (
    HEAD,
    PORT,
    TAIL,
    answer,
    crlf,
    identify,
)


@pytest.mark.parametrize("name", [b"Marauder", b"\rMarauder\r", b"\nMarauder\n"])
def test_forged_banner_through_reader_cannot_replace_choice(monkeypatch, name):
    device = Device(port=PORT, firmware="bruce", firmware_forced=True)
    result, device, pool = identify(monkeypatch, *answer(name, "middle"), device=device)

    assert len(pool) == 0
    assert any("Marauder" in line for line in result.lines)
    assert result.alive and not result.identified
    assert "Marauder" in result.note and "Bruce" in result.note
    assert device.firmware == "bruce" and device.firmware_forced


def test_forged_matching_banner_can_satisfy_todays_identify(monkeypatch):
    device = Device(port=PORT, firmware="marauder", firmware_forced=True)
    forged_row = HEAD + b"\rMarauder\r" + TAIL
    result, device, _ = identify(
        monkeypatch, crlf("#help") + forged_row, crlf("#status"), device=device)

    assert result.identified
    assert device.firmware == "marauder" and device.firmware_forced


def test_forged_route_words_do_not_make_a_persons_choice(monkeypatch):
    printed = crlf("You chose bruce for TEST_PORT. The app has not proved this board runs it.")
    result, device, _ = identify(monkeypatch, crlf("#help") + printed,
                                 crlf("#status"), device=Device(port=PORT))

    assert not result.identified
    assert device.firmware == "" and not device.firmware_forced


def test_live_choice_reconciles_the_ingestor_for_the_next_line(monkeypatch):
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    dm = DeviceManager()
    device = Device(port=PORT)
    dm.add_device(device)
    conn = SerialConnection(PORT)
    conn._serial = _Reads(conn, [])
    conn._set_state(ConnectionState.CONNECTED)
    hub = CrossCommHub(dm, EventBus(), TargetPool(EventBus()))
    try:
        dm.attach_connection(device, conn)
        assert dm.port_state(PORT) is PortState.UNKNOWN
        dm.set_firmware(PORT, "lxveos", forced=True)
        conn._serial = _Reads(conn, [b"LXVEOS/1 status tx=0\r\n"])
        conn._stop_event.clear()
        conn._reader_loop()
        assert device.telemetry["tx"] is False
        assert device.firmware == "lxveos" and device.firmware_forced
        assert dm.port_state(PORT) is PortState.UNKNOWN
    finally:
        hub.close()
