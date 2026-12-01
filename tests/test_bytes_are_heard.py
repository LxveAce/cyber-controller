"""Bytes, not lines, make a board heard.

The serial reader holds text with no line end until one comes, and ESP32 Marauder on a board
with no screen prints its Bluetooth rows with no line end (WiFiScan.cpp:1455-1469 of v1.20.0).
So a board can print for seconds while no line reaches a parser. The reader stamps every read
that brought bytes, and the record of a connection reads that stamp when it judges whether a
question came on a quiet line. The reader runs on the test's own thread here: it stops at the
first read after its bytes, and its clock is handed in.
"""
from __future__ import annotations

from types import SimpleNamespace

from src.core import serial_handler
from src.core.hearing import Hearing, Hears, Stop, doubt_of
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor

#: Part of a Bluetooth row of Marauder with no screen, as the reader gets it: no line end yet
#: (WiFiScan.cpp:1455-1469 of v1.20.0 prints the RSSI, " Device: " and the name, no newline).
NO_LINE_END = b"-61 Device: Headphones"

TABLE = Hears(questions={("ask",): "said"},
              stops={("halt",): Stop(frozenset({"the beacon"}), by_writing=False)},
              from_air=frozenset({"the beacon"}), starts={}, at_connect="",
              quiet_s=1.0, wait_s=1.5, air_writes=False)


class _Reads:
    """A port that gives its reads one at a time, then stops its reader at the next read."""

    def __init__(self, conn: SerialConnection, reads: list[bytes]) -> None:
        self.is_open = True
        self._conn, self._reads = conn, list(reads)

    @property
    def in_waiting(self) -> int:
        return len(self._reads[0]) if self._reads else 0

    def read(self, _size: int) -> bytes:
        if self._reads:
            return self._reads.pop(0)
        self._conn._stop_event.set()
        return b""


def _read(monkeypatch, reads: list[bytes], line_ending: str = "\n"):
    """A connection whose reader read *reads* at the monotonic time 42.0, and the lines it
    handed over."""
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 42.0))
    conn = SerialConnection("COM7", line_ending=line_ending)
    lines: list[str] = []
    conn.on_line(lines.append)
    conn._serial = _Reads(conn, reads)
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    return conn, lines


def test_a_read_with_no_line_end_stamps_the_connection_and_hands_over_no_line(monkeypatch):
    conn, lines = _read(monkeypatch, [NO_LINE_END])
    assert (lines, conn.heard_at) == ([], 42.0)


def test_a_read_with_a_line_end_stamps_it_too(monkeypatch):
    conn, lines = _read(monkeypatch, [NO_LINE_END + b"\n"])
    assert (lines, conn.heard_at) == (["-61 Device: Headphones"], 42.0)


def test_a_raw_read_stamps_it_too(monkeypatch):
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 42.0))
    conn = SerialConnection("COM7", raw=True)
    conn._serial = _Reads(conn, [b"\x94\xc3\x00\x02"])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    assert conn.heard_at == 42.0


def test_a_read_that_brought_nothing_stamps_nothing(monkeypatch):
    conn, _lines = _read(monkeypatch, [b""])
    assert getattr(conn, "heard_at", None) is None


class _Conn:
    """A connection as the ingestor sees it, with the stamp of its last bytes."""

    def __init__(self, port: str) -> None:
        self.port = port

    def on_line(self, _callback) -> None:
        pass


class _Parser:
    """A parser that keeps a record of its connection, and reads no line."""

    protocol_name = "stand-in"

    def __init__(self, hearing: Hearing) -> None:
        self.hearing = hearing

    def parse_line(self, _line: str):
        return None


class _Pool:
    def add(self, _target) -> None:
        pass


def _attached(conn) -> Hearing:
    """The record of a parser the ingestor attached to *conn*, made at the time 0 on a clock
    that then stands at 100."""
    clock = SimpleNamespace(now=0.0)
    hearing = Hearing(TABLE, lambda: clock.now)
    TargetIngestor(pool=_Pool()).attach(conn, _Parser(hearing))
    clock.now = 100.0
    return hearing


def test_the_ingestor_hands_the_record_the_stamp_of_its_connection():
    conn = _Conn("COM7")
    hearing = _attached(conn)
    conn.heard_at = 99.8
    hearing.note("ask", ["ask"])
    assert doubt_of(hearing.doubt("said", 100.1)) == "printing"
    conn.heard_at = 98.9
    hearing.note("ask", ["ask"])
    assert doubt_of(hearing.doubt("said", 100.1)) == ""


class _Fed(_Conn):
    """A connection that gives no stamp, and hands each line to its callbacks."""

    def __init__(self, port: str) -> None:
        super().__init__(port)
        self._callbacks: list = []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        for callback in list(self._callbacks):
            callback(line)


class _Answers(_Parser):
    """A parser with a table that reads its answer line, and marks no line heard itself."""

    def __init__(self, hearing: Hearing, clock) -> None:
        super().__init__(hearing)
        self._clock, self.said = clock, []

    def parse_line(self, line: str):
        if line == "said":
            self.said.append(self.hearing.doubt("said", self._clock.now))
        return None


def test_a_connection_that_gives_no_stamp_counts_every_line_the_ingestor_reads():
    clock = SimpleNamespace(now=0.0)
    conn, parser = _Fed("COM7"), _Answers(Hearing(TABLE, lambda: clock.now), clock)
    TargetIngestor(pool=_Pool()).attach(conn, parser)
    clock.now = 10.0
    conn.feed("a row of a scan")
    clock.now = 10.2
    parser.hearing.note("ask", ["ask"])
    clock.now = 10.3
    conn.feed("said")
    assert doubt_of(parser.said[-1]) == "printing"
