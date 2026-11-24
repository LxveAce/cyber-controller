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
        self._lines = {"dtr": True, "rts": True}
        self.at_open: dict[str, bool] = {}
        self.changes: list[tuple[str, bool]] = []
        self._closed = threading.Event()

    def _set(self, line: str, value: bool) -> None:
        self._lines[line] = value
        if self.is_open:
            self.changes.append((line, value))

    dtr = property(lambda self: self._lines["dtr"], lambda self, value: self._set("dtr", value))
    rts = property(lambda self: self._lines["rts"], lambda self, value: self._set("rts", value))

    def open(self) -> None:
        self.at_open = dict(self._lines)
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


def test_dtr_set_on_an_open_port_moves_the_line_once_and_never_rts(ports):
    conn = SerialConnection("COM7")
    conn.connect()
    try:
        conn.set_dtr(True)
        conn.set_dtr(True)
        conn.set_dtr(False)
        conn.set_dtr(False)
        assert ports[-1].changes == [("dtr", True), ("dtr", False)]
    finally:
        conn.disconnect()


def test_dtr_set_before_the_port_opens_is_what_it_opens_with(ports):
    conn = SerialConnection("COM7")
    conn.set_dtr(True)
    assert ports == []
    conn.connect()
    try:
        assert ports[-1].at_open == {"dtr": True, "rts": False}
        assert ports[-1].changes == []
    finally:
        conn.disconnect()


class RefusingSerial(RecordingSerial):
    """A port that was lost: setting a line on it fails, as an ioctl on a gone device does. Like
    pyserial, it keeps the value before it tells the port."""

    def refusal(self) -> Exception:
        return OSError(5, "Input/output error")

    def _set(self, line: str, value: bool) -> None:
        if self.is_open:
            self._lines[line] = value
            raise self.refusal()
        super()._set(line, value)


class RefusingWithSerialError(RefusingSerial):
    """A port whose refusal comes as pyserial's own error."""

    def refusal(self) -> Exception:
        return serial_handler.serial.SerialException("EscapeCommFunction failed")


class RefusingOnce(RefusingSerial):
    """A port that refuses the first line set on it once it is open, and takes the next."""

    def __init__(self) -> None:
        super().__init__()
        self.refused = False

    def _set(self, line: str, value: bool) -> None:
        if self.refused or not self.is_open:
            RecordingSerial._set(self, line, value)
            return
        self.refused = True
        super()._set(line, value)


def test_a_port_that_refuses_the_line_is_said_in_the_log_by_its_name(monkeypatch, caplog):
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: RefusingSerial())
    conn = SerialConnection("COM7")
    conn.connect()
    try:
        with caplog.at_level("WARNING", logger="src.core.serial_handler"):
            conn.set_dtr(True)
        assert [r.getMessage() for r in caplog.records] == [
            "Could not set DTR on COM7: [Errno 5] Input/output error"]
        assert conn.dtr is True
    finally:
        conn.disconnect()


def test_a_refusal_as_pyserials_own_error_is_said_in_the_log_too(monkeypatch, caplog):
    monkeypatch.setattr(serial_handler.serial, "Serial",
                        lambda *a, **k: RefusingWithSerialError())
    conn = SerialConnection("COM7")
    conn.connect()
    try:
        with caplog.at_level("WARNING", logger="src.core.serial_handler"):
            conn.set_dtr(True)
        assert [r.getMessage() for r in caplog.records] == [
            "Could not set DTR on COM7: EscapeCommFunction failed"]
    finally:
        conn.disconnect()


def test_a_line_the_port_refused_is_tried_again_the_next_time(monkeypatch):
    port = RefusingOnce()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    conn = SerialConnection("COM7")
    conn.connect()
    try:
        conn.set_dtr(True)
        assert port.changes == []
        conn.set_dtr(True)
        assert port.changes == [("dtr", True)]
    finally:
        conn.disconnect()


class LockWatching(RecordingSerial):
    """Notes, for each line set on the open port, whether the connection's I/O lock, the lock
    every write is made under, was held by the thread that set it."""

    def __init__(self) -> None:
        super().__init__()
        self.conn = None
        self.held: list[bool] = []

    def _set(self, line: str, value: bool) -> None:
        if self.is_open:
            self.held.append(self.conn._io_lock._is_owned())
        super()._set(line, value)


def test_the_line_is_set_under_the_lock_every_write_is_made_under(monkeypatch):
    port = LockWatching()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    conn = port.conn = SerialConnection("COM7")
    conn.connect()
    try:
        conn.set_dtr(True)
        assert port.held == [True]
    finally:
        conn.disconnect()


class SlowToOpen(RecordingSerial):
    """A port whose open waits until the test lets it go."""

    def __init__(self) -> None:
        super().__init__()
        self.opening = threading.Event()
        self.release = threading.Event()

    def open(self) -> None:
        self.opening.set()
        self.release.wait()
        super().open()


def test_a_line_set_while_the_port_opens_is_the_one_it_ends_with(monkeypatch):
    port = SlowToOpen()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    conn = SerialConnection("COM7")
    opener = threading.Thread(target=conn.connect, daemon=True)
    opener.start()
    try:
        assert port.opening.wait(60)
        conn.set_dtr(True)
    finally:
        port.release.set()
        opener.join(60)
    try:
        assert port.at_open == {"dtr": False, "rts": False}
        assert port.changes == [("dtr", True)]
    finally:
        conn.disconnect()
