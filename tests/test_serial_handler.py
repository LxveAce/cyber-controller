"""SerialConnection imports pyserial at module load. All writes go to a fake port, including
checks that embedded newlines are rejected before any bytes leave.
"""

from __future__ import annotations

import pytest

pytest.importorskip("serial")
serial_handler = pytest.importorskip("src.core.serial_handler")

SerialConnection = serial_handler.SerialConnection


class _FakeSerial:
    def __init__(self) -> None:
        self.is_open = True
        self.written: list[bytes] = []
        self.flushed = 0

    def write(self, payload: bytes) -> int:
        self.written.append(payload)
        return len(payload)

    def flush(self) -> None:
        self.flushed += 1


def _make_conn() -> tuple[SerialConnection, _FakeSerial]:
    conn = SerialConnection("COM-TEST", baud=115200)
    fake = _FakeSerial()
    conn._serial = fake
    return conn, fake


def test_write_clean_command_accepted() -> None:
    conn, fake = _make_conn()
    conn.write("scanap")
    assert fake.written == [b"scanap\n"]
    assert fake.flushed == 1


def test_write_strips_trailing_newline_only() -> None:
    conn, fake = _make_conn()
    # A single trailing newline is normal line termination, not injection.
    conn.write("reboot\n")
    assert fake.written == [b"reboot\n"]


def test_write_rejects_embedded_newline() -> None:
    conn, fake = _make_conn()
    with pytest.raises(ValueError):
        conn.write("a\nreboot")
    assert fake.written == []


@pytest.mark.parametrize("payload", ["a\rreboot", "scan\x00ap", "led\x07"])
def test_write_rejects_other_control_chars(payload: str) -> None:
    conn, fake = _make_conn()
    with pytest.raises(ValueError):
        conn.write(payload)
    assert fake.written == []


def test_write_without_serial_raises_runtime_error() -> None:
    conn = SerialConnection("COM-NONE")
    with pytest.raises(RuntimeError):
        conn.write("scanap")
