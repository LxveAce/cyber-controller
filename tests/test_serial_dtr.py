"""The DTR line a serial connection opens with, and RTS, which it never raises.

``serial.Serial`` is stood in for by a recorder: no port is opened.
"""
from __future__ import annotations

import threading

import pytest

serial_handler = pytest.importorskip("src.core.serial_handler")
SerialConnection = serial_handler.SerialConnection


class RecordingSerial:
    """Stands in for ``serial.Serial``. Its lines start high, as pyserial's do, and every change
    of a line on the open port is noted in ``changes``."""

    def __init__(self) -> None:
        self.is_open = False
        self._dtr = True
        self.rts = True
        self.at_open: dict[str, bool] = {}
        self.changes: list[tuple[str, bool]] = []
        self._closed = threading.Event()

    @property
    def dtr(self) -> bool:
        return self._dtr

    @dtr.setter
    def dtr(self, value: bool) -> None:
        self._dtr = value
        if self.is_open:
            self.changes.append(("dtr", value))

    def open(self) -> None:
        self.at_open = {"dtr": self._dtr, "rts": self.rts}
        self.is_open = True

    @property
    def in_waiting(self) -> int:
        return 0

    def read(self, _size: int) -> bytes:
        self._closed.wait(0.01)
        return b""

    def write(self, payload: bytes) -> int:
        return len(payload)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False
        self._closed.set()


@pytest.fixture
def ports(monkeypatch):
    """Every ``serial.Serial`` the connection builds, in order."""
    built: list[RecordingSerial] = []

    def build(*_args, **_kwargs):
        built.append(RecordingSerial())
        return built[-1]

    monkeypatch.setattr(serial_handler.serial, "Serial", build)
    return built


def test_a_connection_given_dtr_opens_with_dtr_high_and_rts_low(ports):
    conn = SerialConnection("COM7", dtr=True)
    conn.connect()
    try:
        assert ports[-1].at_open == {"dtr": True, "rts": False}
    finally:
        conn.disconnect()


def test_a_connection_made_without_it_opens_with_both_low(ports):
    conn = SerialConnection("COM7")
    conn.connect()
    try:
        assert ports[-1].at_open == {"dtr": False, "rts": False}
    finally:
        conn.disconnect()
