"""Which board's port the device manager opens with DTR high.

A Flipper's command line listens only while DTR is high, so its port is opened with DTR high. Any
other board keeps DTR low: on an ESP32 with the usual reset wiring DTR pulls GPIO0 and starts the
download mode at the next reset, and a CYD panel drops into it when DTR and RTS are both raised.
RTS is never raised for any board.

``serial.Serial`` is stood in for by a recorder: no port is opened.
"""
from __future__ import annotations

import pytest
from serial.tools.list_ports_common import ListPortInfo

from src.core import serial_handler
from src.core.device_manager import DeviceManager, _guess_board_type
from src.models.device import BoardType, Device
from src.protocols import PROTOCOLS
from tests.test_serial_dtr import RecordingSerial

FIRMWARES = sorted(PROTOCOLS) + ["", "no-such-firmware"]


@pytest.fixture
def ports(monkeypatch):
    """Every ``serial.Serial`` built, by the port it was opened on."""
    built: dict[str, RecordingSerial] = {}

    class Built(RecordingSerial):
        def open(self) -> None:
            built[self.port] = self
            super().open()

    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: Built())
    return built


def _opened(dm: DeviceManager, ports, device: Device) -> dict[str, bool]:
    dm.add_device(device)
    dm.open_connection(device.port)
    try:
        return ports[device.port].at_open
    finally:
        dm.close_connection(device.port)


@pytest.mark.parametrize("board_type", list(BoardType), ids=lambda b: b.name)
def test_only_a_flipper_opens_with_dtr_high_and_none_with_rts_high(ports, board_type):
    dm = DeviceManager()
    wrong = []
    for number, firmware in enumerate(FIRMWARES):
        device = Device(port=f"COM{number + 1}", firmware=firmware, board_type=board_type)
        flipper = firmware == "flipper" or board_type is BoardType.FLIPPER_ZERO
        if _opened(dm, ports, device) != {"dtr": flipper, "rts": False}:
            wrong.append((firmware, ports[device.port].at_open))
    assert wrong == []


def test_a_cyd_opens_with_both_lines_low(ports):
    # A CYD panel's port as a scan lists it: the CH340 bridge on the board.
    info = ListPortInfo("COM5", skip_link_detection=True)
    info.vid, info.pid = 0x1A86, 0x7523
    info.description = "USB-SERIAL CH340 (COM5)"
    dm = DeviceManager()
    for firmware in FIRMWARES:
        if firmware == "flipper":
            continue
        device = Device(port="COM5", firmware=firmware, board_type=_guess_board_type(info))
        assert _opened(dm, ports, device) == {"dtr": False, "rts": False}, firmware
