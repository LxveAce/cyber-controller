"""The Flipper Zero CLI submits a command only on CR. Most other firmware expects LF."""

from __future__ import annotations


class _FakeSerial:
    is_open = True

    def __init__(self):
        self.buf = b""

    def write(self, b):
        self.buf += b
        return len(b)

    def flush(self):
        pass


def test_serial_write_uses_line_ending():
    from src.core.serial_handler import ConnectionState, SerialConnection
    cr = SerialConnection("COMX", line_ending="\r")
    cr._serial = _FakeSerial()
    cr._state = ConnectionState.CONNECTED
    cr.write("device_info")
    assert cr._serial.buf == b"device_info\r"

    lf = SerialConnection("COMY")
    lf._serial = _FakeSerial()
    lf._state = ConnectionState.CONNECTED
    lf.write("scanap")
    assert lf._serial.buf == b"scanap\n"


def test_protocol_line_endings():
    from src.protocols import get_protocol
    assert get_protocol("flipper").line_ending == "\r"
    assert get_protocol("marauder").line_ending == "\n"
