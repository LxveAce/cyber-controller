"""A Flipper is known by its port record before it has answered anything, on every system.

What the Flipper's firmware puts into its USB descriptors: VID 0x0483, PID 0x5740, manufacturer
"Flipper Devices Inc.", product "Flipper <name>" (on Momentum and RogueMaster just "<name>"), and
the serial number "flip_<name>". The records below are built as pyserial 3.5 builds them on each
system. On Windows the description and the manufacturer are the driver's words, not the device's,
and the serial number is the one string of the device's own that reaches the app.
"""
from __future__ import annotations

import pytest
from serial.tools.list_ports_common import ListPortInfo

from src.core import serial_handler
from src.core.device_manager import DeviceManager, _guess_board_type
from src.models.device import BoardType
from tests.test_serial_dtr import RecordingSerial

ST_VID, VCP_PID = 0x0483, 0x5740


def windows(port: str, serial_number: str) -> ListPortInfo:
    info = ListPortInfo(port, skip_link_detection=True)
    info.vid, info.pid, info.serial_number = ST_VID, VCP_PID, serial_number
    info.location = "1-3:x.0"
    info.hwid = info.usb_info()
    info.description = f"USB Serial Device ({port})"
    info.manufacturer = "Microsoft"
    return info


def linux_or_macos(port: str, serial_number: str, manufacturer: str, product: str):
    info = ListPortInfo(port, skip_link_detection=True)
    info.vid, info.pid, info.serial_number = ST_VID, VCP_PID, serial_number
    info.location = "1-1:1.0"
    info.manufacturer, info.product = manufacturer, product
    info.apply_usb_info()
    return info


FLIPPERS = {
    "windows": windows("COM7", "flip_Uhrem"),
    "windows, in capitals": windows("COM7", "FLIP_UHREM"),
    "linux": linux_or_macos("/dev/ttyACM0", "flip_Uhrem", "Flipper Devices Inc.",
                            "Flipper Uhrem"),
    "linux, a fork that leaves out the word": linux_or_macos(
        "/dev/ttyACM0", "flip_Uhrem", "Flipper Devices Inc.", "Uhrem"),
    "macos": linux_or_macos("/dev/cu.usbmodemflip_Uhrem1", "flip_Uhrem",
                            "Flipper Devices Inc.", "Flipper Uhrem"),
    "macos, a fork that leaves out the word": linux_or_macos(
        "/dev/cu.usbmodemflip_Uhrem1", "flip_Uhrem", "Flipper Devices Inc.", "Uhrem"),
}

OTHER_ST_DEVICES = {
    "windows": windows("COM9", "206A3592524B"),
    "windows, no serial number": windows("COM9", ""),
    "linux": linux_or_macos("/dev/ttyACM1", "206A3592524B", "STMicroelectronics",
                            "STM32 Virtual ComPort"),
    "a name that has the letters in it": linux_or_macos(
        "/dev/ttyACM1", "0flip_206A", "STMicroelectronics", "STM32 Virtual ComPort"),
    "a name that begins with the word and no underscore": linux_or_macos(
        "/dev/ttyACM1", "FLIPDOT0042", "STMicroelectronics", "STM32 Virtual ComPort"),
}


@pytest.mark.parametrize("info", FLIPPERS.values(), ids=FLIPPERS.keys())
def test_a_flipper_is_known_by_its_port_record(info):
    assert _guess_board_type(info) is BoardType.FLIPPER_ZERO


@pytest.mark.parametrize("info", OTHER_ST_DEVICES.values(), ids=OTHER_ST_DEVICES.keys())
def test_another_st_device_with_the_same_ids_is_not_a_flipper(info):
    assert _guess_board_type(info) is BoardType.UNKNOWN


@pytest.mark.parametrize("vid", [ST_VID, 0x2E8A, None], ids=["ST", "another vendor", "none"])
def test_a_port_with_no_serial_number_at_all_keeps_its_board_type(vid):
    # As pyserial gives a built-in port on Linux, and many adapters.
    info = ListPortInfo("/dev/ttyS0", skip_link_detection=True)
    info.vid = vid
    assert info.serial_number is None
    assert _guess_board_type(info) is BoardType.UNKNOWN


def test_another_vendors_port_with_such_a_serial_number_is_not_a_flipper():
    info = linux_or_macos("/dev/ttyACM2", "flip_Uhrem", "Raspberry Pi", "Pico")
    info.vid, info.pid = 0x2E8A, 0x000A
    assert _guess_board_type(info) is BoardType.UNKNOWN


def test_a_flipper_found_by_a_scan_on_windows_opens_with_dtr_low(monkeypatch):
    # Its USB-UART bridge has the same record, so the record alone raises no line.
    built: list[RecordingSerial] = []
    monkeypatch.setattr(serial_handler.serial, "Serial",
                        lambda *a, **k: built.append(RecordingSerial()) or built[-1])
    monkeypatch.setattr("serial.tools.list_ports.comports",
                        lambda *a, **k: [FLIPPERS["windows"], OTHER_ST_DEVICES["windows"]])
    dm = DeviceManager()
    found = dm.scan_ports()
    for device in found:
        dm.add_device(device)
        dm.open_connection(device.port)
        dm.close_connection(device.port)
    assert [device.board_type for device in found] == [BoardType.FLIPPER_ZERO,
                                                       BoardType.UNKNOWN]
    assert [port.at_open for port in built] == [{"dtr": False, "rts": False},
                                                {"dtr": False, "rts": False}]
