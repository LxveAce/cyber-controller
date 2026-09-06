"""SerialConnection imports pyserial at module load. All writes go to a fake port, including
checks that embedded newlines are rejected before any bytes leave.
"""

from __future__ import annotations

import logging

import pytest

pytest.importorskip("serial")
serial_handler = pytest.importorskip("src.core.serial_handler")

SerialConnection = serial_handler.SerialConnection
ConnectionState = serial_handler.ConnectionState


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
    conn._state = ConnectionState.CONNECTED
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


def test_write_does_not_log_raw_payload(caplog) -> None:
    # Dead Man's Switch passwords pass through write(). Logging command text would expose them
    # in the console and log files.
    conn, fake = _make_conn()
    secret = "hunter2-dms-unlock-secret"
    with caplog.at_level(logging.DEBUG, logger="src.core.serial_handler"):
        conn.write(secret)
    assert fake.written == [(secret + "\n").encode("utf-8")]
    assert secret not in caplog.text
    # The byte count includes the trailing LF.
    tx_records = [r for r in caplog.records if r.getMessage().startswith(f"TX [{conn.port}]")]
    assert tx_records, "write() should still emit a DEBUG TX summary record"
    assert str(len(secret) + 1) in tx_records[-1].getMessage()


def test_write_without_serial_raises_runtime_error() -> None:
    conn = SerialConnection("COM-NONE")
    with pytest.raises(RuntimeError):
        conn.write("scanap")


def test_send_interrupt_writes_raw_ctrl_c() -> None:
    # A blocking Flipper command needs a single interrupt byte without a line ending.
    conn, fake = _make_conn()
    conn.send_interrupt()
    assert fake.written == [b"\x03"]
    assert fake.flushed == 1


def test_send_interrupt_without_serial_raises_runtime_error() -> None:
    conn = SerialConnection("COM-NONE")
    with pytest.raises(RuntimeError):
        conn.send_interrupt()


def test_write_bytes_sends_payload_verbatim() -> None:
    # Protobuf frames contain control bytes and must pass through unchanged.
    conn, fake = _make_conn()
    frame = b"\x94\xc3\x00\x03abc"
    conn.write_bytes(frame)
    assert fake.written == [frame]
    assert fake.flushed == 1


def test_write_bytes_without_serial_raises_runtime_error() -> None:
    conn = SerialConnection("COM-NONE")
    with pytest.raises(RuntimeError):
        conn.write_bytes(b"\x00\x01")


import threading  # noqa: E402
import time  # noqa: E402

ConnectionState = serial_handler.ConnectionState


class _ScriptedSerial:
    """Scripted reads can return chunks or raise. Idle reads pause to keep the reader from
    spinning.
    """

    def __init__(self, chunks, raise_exc=None) -> None:
        self.is_open = True
        self._chunks = list(chunks)
        self._raise_exc = raise_exc
        self.closed = False

    def open(self) -> None:
        # Match pyserial's separate open so the connection can set DTR and RTS first.
        self.is_open = True

    @property
    def in_waiting(self) -> int:
        return len(self._chunks[0]) if self._chunks else 0

    def read(self, _n):
        if self._chunks:
            return self._chunks.pop(0)
        if self._raise_exc is not None:
            exc, self._raise_exc = self._raise_exc, None
            raise exc
        time.sleep(0.005)
        return b""

    def write(self, payload: bytes) -> int:
        return len(payload)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True
        self.is_open = False


def _run_reader(conn) -> threading.Thread:
    conn._set_state(ConnectionState.CONNECTED)
    th = threading.Thread(target=conn._reader_loop, daemon=True)
    th.start()
    return th


def test_release_serial_closes_and_nulls() -> None:
    conn = SerialConnection("X")
    fake = _ScriptedSerial([])
    conn._serial = fake
    conn._release_serial()
    assert fake.closed and conn._serial is None


def test_reader_loop_reconstructs_split_utf8() -> None:
    # Decoding each read separately would turn a split UTF-8 character into replacement
    # characters.
    conn = SerialConnection("X")
    got: list[str] = []
    done = threading.Event()
    conn.on_line(lambda ln: (got.append(ln), done.set()))
    conn._serial = _ScriptedSerial([b"\xe2\x9c", b"\x93 ok\n"])
    th = _run_reader(conn)
    assert done.wait(2.0), "no line emitted"
    conn._stop_event.set()
    th.join(timeout=2.0)
    assert got == ["✓ ok"]


def test_reader_loop_frames_cr_only_lines() -> None:
    # Flipper lines end in CR. Waiting for LF would let the buffer grow indefinitely.
    conn = SerialConnection("X", line_ending="\r")
    got: list[str] = []
    done = threading.Event()

    def cb(ln):
        got.append(ln)
        if len(got) >= 2:
            done.set()

    conn.on_line(cb)
    conn._serial = _ScriptedSerial([b"one\rtwo\rthr"])
    th = _run_reader(conn)
    assert done.wait(2.0), f"CR-only lines not framed: {got}"
    conn._stop_event.set()
    th.join(timeout=2.0)
    assert got[:2] == ["one", "two"]
    assert "thr" not in got


def test_reader_loop_frames_crlf_without_empty_lines() -> None:
    conn = SerialConnection("X")
    got: list[str] = []
    done = threading.Event()

    def cb(ln):
        got.append(ln)
        if len(got) >= 2:
            done.set()

    conn.on_line(cb)
    conn._serial = _ScriptedSerial([b"a\r\nb\r\n"])
    th = _run_reader(conn)
    assert done.wait(2.0), got
    conn._stop_event.set()
    th.join(timeout=2.0)
    assert got == ["a", "b"]


def test_reader_loop_generic_exception_sets_error_and_releases() -> None:
    # Even unexpected exceptions must clear the connected state and release the port for reuse.
    conn = SerialConnection("X")
    fake = _ScriptedSerial([b"hello\n"], raise_exc=ValueError("boom"))
    done = threading.Event()
    conn.on_error(lambda _e: done.set())
    conn._serial = fake
    th = _run_reader(conn)
    assert done.wait(2.0), "error callback never fired"
    th.join(timeout=2.0)
    assert conn.state == ConnectionState.ERROR
    assert conn._serial is None and fake.closed


def test_connect_releases_stale_handle_before_reopen(monkeypatch) -> None:
    # Windows opens COM ports exclusively. A stale handle prevents reconnecting.
    conn = SerialConnection("X")
    stale = _ScriptedSerial([])
    conn._serial = stale
    conn._state = ConnectionState.ERROR
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda **_kw: _ScriptedSerial([]))
    conn.connect()
    try:
        assert stale.closed, "stale handle not released before reopen"
        assert conn.state == ConnectionState.CONNECTED
    finally:
        conn.disconnect()


def test_connect_opens_without_pulsing_dtr_rts(monkeypatch) -> None:
    # Set both lines low before open or the CH340K can pull the CYD into ROM download mode.
    captured = {}

    class _RecordingSerial:
        def __init__(self):
            self.is_open = False
            self.dtr = True
            self.rts = True
            self.closed = False
        def open(self):
            captured["dtr_at_open"] = self.dtr
            captured["rts_at_open"] = self.rts
            self.is_open = True
        @property
        def in_waiting(self):
            return 0
        def read(self, _n):
            time.sleep(0.005)
            return b""
        def write(self, payload):
            return len(payload)
        def flush(self):
            pass
        def close(self):
            self.closed = True
            self.is_open = False

    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: _RecordingSerial())
    conn = SerialConnection("COMX")
    conn.connect()
    try:
        assert captured.get("dtr_at_open") is False, "DTR must be deasserted before open()"
        assert captured.get("rts_at_open") is False, "RTS must be deasserted before open()"
    finally:
        conn.disconnect()


def test_emit_line_snapshot_allows_detach_during_emit() -> None:
    conn = SerialConnection("X")
    seen: list[tuple[str, str]] = []

    def cb_b(ln: str) -> None:
        seen.append(("b", ln))

    def cb_a(ln: str) -> None:
        seen.append(("a", ln))
        conn.remove_line_callback(cb_b)

    conn.on_line(cb_a)
    conn.on_line(cb_b)
    conn._emit_line("x")
    assert ("a", "x") in seen and ("b", "x") in seen
    seen.clear()
    conn._emit_line("y")
    assert seen == [("a", "y")]


def test_reader_loop_raw_mode_emits_raw_bytes_not_lines() -> None:
    # Binary frames can contain line endings and invalid UTF-8. Decoding would invent lines or
    # corrupt the payload.
    conn = SerialConnection("X", raw=True)
    got = bytearray()
    lines: list[str] = []
    done = threading.Event()
    chunks = [b"\x94\xc3\x00\x02\x08\x01", b"\nplain\r\ntext\n\xff\xfe"]
    total = sum(len(c) for c in chunks)

    def on_b(b: bytes) -> None:
        got.extend(b)
        if len(got) >= total:
            done.set()

    conn.on_bytes(on_b)
    conn.on_line(lines.append)
    conn._serial = _ScriptedSerial(list(chunks))
    th = _run_reader(conn)
    assert done.wait(2.0), "raw bytes not emitted"
    conn._stop_event.set()
    th.join(timeout=2.0)
    assert bytes(got) == b"".join(chunks)
    assert lines == []


def test_on_bytes_register_and_remove_is_idempotent() -> None:
    conn = SerialConnection("X")

    def cb(_b: bytes) -> None:
        pass

    conn.on_bytes(cb)
    conn.remove_byte_callback(cb)
    conn.remove_byte_callback(cb)
    assert conn._byte_callbacks == []
