"""Every parser keeps a record of what its connection printed and was asked, and the app's
writes reach it, through the ingestor and through a parser that keeps notes of its own."""
from __future__ import annotations

import time
from dataclasses import replace

import pytest

from src.core.hearing import Hearing, Hears, Standing, Stop, standing_of
from src.core.target_ingest import TargetIngestor
from src.protocols import PROTOCOLS, GenericProtocol, MarauderProtocol, get_protocol

TABLE = Hears(questions={("ask",): "said", ("tell", "me"): "said"},
              stops={("halt",): Stop(frozenset({"the beacon"}), by_writing=True)},
              from_air=frozenset({"the beacon"}), starts={}, at_connect="",
              quiet_s=1.0, wait_s=1.5, air_writes=False)


class _Clock:
    """A clock that stands still where the record was made, long after the connection's
    start, so that the board has been quiet for long."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _record() -> Hearing:
    clock = _Clock()
    hearing = Hearing(TABLE, clock)
    clock.now = 100.0
    return hearing


class _Asks(GenericProtocol):
    """A firmware with a table and no notes of its own."""

    HEARS = TABLE

    def __init__(self) -> None:
        self.hearing = _record()


class _MarauderAsked(MarauderProtocol):
    """ESP32 Marauder, which keeps notes of its own, handed a table."""

    HEARS = TABLE

    def __init__(self) -> None:
        super().__init__()
        self.hearing = _record()


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port

    def on_line(self, _callback) -> None:
        pass


class _Pool:
    def add(self, _target) -> None:
        pass


@pytest.mark.parametrize("name", sorted(PROTOCOLS))
def test_every_parser_has_a_record_of_its_own_with_its_firmware_s_table(name):
    parser = get_protocol(name)
    assert isinstance(parser.hearing, Hearing) and parser.hearing is parser.hearing
    assert parser.hearing.table == type(parser).HEARS
    assert get_protocol(name).hearing is not parser.hearing, "a new connection, a new record"


class _Tabled(GenericProtocol):
    """A firmware with a table, and no record or notes of its own."""

    HEARS = TABLE


def test_a_parser_with_a_table_and_no_record_of_its_own_gets_one_with_its_table():
    assert _Tabled().hearing.table is TABLE


class _OnTheReadersClock(GenericProtocol):
    """A firmware with a table and no clock of its own. No quiet time is asked for, and a line
    may answer for an hour, so that the test does not count on how long anything takes."""

    HEARS = replace(TABLE, quiet_s=0.0, wait_s=3600.0)


@pytest.mark.parametrize("stamp, why", [(3600.0, Standing.PRINTING), (-10.0, Standing.TAKEN)])
def test_a_parser_with_a_table_and_no_clock_of_its_own_reads_the_reader_s_clock(stamp, why):
    """The serial reader stamps its reads on the monotonic clock, and the parser reads its
    lines on it: the record's clock is that one too."""
    parser = _OnTheReadersClock()
    parser.hearing.seed((), lambda: time.monotonic() + stamp)
    parser.note_command("ask")
    assert standing_of(parser.hearing.doubt("said", time.monotonic())) == why


def test_the_app_s_line_is_split_into_words_at_blanks():
    parser = _Asks()
    parser.note_command("tell me  now")
    assert parser.hearing.doubt("said", 100.1) == {"answer": {}}


def test_a_line_the_app_writes_reaches_the_record_through_the_ingestor():
    ingest, parser = TargetIngestor(pool=_Pool()), _Asks()
    ingest.attach(_Conn("COM7"), parser)
    ingest.note_command_writing("COM7", "ask")
    assert parser.hearing.doubt("said", 100.1) == {"answer": {}}
    take_back = ingest.note_command_writing("COM7", "ask")
    take_back()
    assert parser.hearing.doubt("said", 100.1) is None


def test_a_parser_that_keeps_notes_of_its_own_tells_its_record_too():
    parser = _MarauderAsked()
    parser.note_command("ask")
    assert parser.hearing.doubt("said", 100.1) == {"answer": {}}
    parser.note_command("ask")
    parser.forget_command("ask")
    assert parser.hearing.doubt("said", 100.1) is None
    assert parser._sent == [("ask", 0, "ask")], "its own note stays, one for each write"


@pytest.mark.parametrize("name", sorted(name for name, cls in PROTOCOLS.items()
                                        if cls.HEARS is None))
def test_a_firmware_with_no_table_is_asked_nothing_and_its_words_prove_nothing(name):
    parser = get_protocol(name)
    for line in ("arm status", "disarm", "stopscan", "info -a 3", "evilportal stop"):
        parser.note_command(line)
    for kind in ("said", "stopscan", "evilportal stop", "the arm gate"):
        assert parser.hearing.doubt(kind, 0.0) is None
    assert parser.hearing.prints_from_air() is None
