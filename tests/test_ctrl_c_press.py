"""Ctrl+C pressed on a board: the byte 0x03, written alone, admitted as a line is.

Every text path refuses a byte below 0x20, because it could carry a command of its own into a
board. A press is the one exception, made in one place. The port here is a real
``SerialConnection`` whose pyserial port is a stand-in, so what the serial layer hands to the
port is seen byte for byte and no port is opened.
"""
from __future__ import annotations

import pytest

from src.core.device_manager import CTRL_C, DeviceManager, presses_in
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.device import Device
from tests.ports import PERSON, identified


class Port:
    """Stands in for ``serial.Serial``: keeps each write it is handed as one item."""

    def __init__(self) -> None:
        self.is_open = True
        self.written: list[bytes] = []

    def write(self, payload: bytes) -> int:
        self.written.append(payload)
        return len(payload)

    def flush(self) -> None:
        pass


def real_connection(port: str = "COM-TEST") -> SerialConnection:
    """A connected ``SerialConnection`` on a stand-in port. Nothing is opened."""
    conn = SerialConnection(port)
    conn._serial = Port()
    conn._state = ConnectionState.CONNECTED
    return conn


def managed(conn, firmware: str = "flipper", *, known: bool = True) -> DeviceManager:
    """A device manager with *conn* as the live connection of a board running *firmware*,
    identified unless *known* is false."""
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port=conn.port, firmware=firmware), conn)
    if known:
        identified(dm, conn.port)
    return dm


# -- one name for the key ----------------------------------------------------------------------

def test_the_key_is_the_one_byte_0x03():
    assert CTRL_C == "\x03"


@pytest.mark.parametrize("line, presses", [
    (CTRL_C, 1), (CTRL_C * 3, 3), (CTRL_C * 4, 4), ("", 0), ("stopscan", 0),
    (CTRL_C + "stopscan", 0), ("stopscan" + CTRL_C, 0), (CTRL_C + "\r", 0), (" " + CTRL_C, 0),
    (CTRL_C + "\x04", 0)])
def test_a_line_made_only_of_the_key_is_that_many_presses(line, presses):
    assert presses_in(line) == presses


@pytest.mark.parametrize("line", [CTRL_C, CTRL_C * 3, f"subghz rx{CTRL_C}"],
                         ids=["one press", "three presses", "after a command"])
def test_every_text_path_still_refuses_the_key_and_writes_nothing(line):
    conn = real_connection()
    dm = managed(conn)

    with pytest.raises(ValueError, match="possible command injection"):
        dm.send_text(conn.port, line, origin=PERSON)
    with pytest.raises(ValueError, match="possible command injection"):
        conn.write(line)
    with pytest.raises(ValueError, match="possible command injection"):
        conn.write_receipt(line)
    assert conn._serial.written == []


CONTROL = [chr(code) for code in (*range(0x20), 0x7F)]


@pytest.mark.parametrize("byte", CONTROL, ids=[f"0x{ord(c):02x}" for c in CONTROL])
def test_no_line_carries_any_control_byte_to_a_board(byte):
    conn = real_connection()
    dm = managed(conn)

    with pytest.raises(ValueError, match="possible command injection"):
        dm.send_text(conn.port, f"stop{byte}scan", origin=PERSON)
    assert conn._serial.written == []
