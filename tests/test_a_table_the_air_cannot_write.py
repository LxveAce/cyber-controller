"""A firmware whose answer the air cannot write gets the strict record, and what it holds.

The firmware here is made up, and it prints nothing from the air on its console as it came: a
name it hears is printed in hex, so no name holds a line end and none can write a line of the
board's. A firmware that prints names as they came on the console it answers on is not this
one: its table says `air_writes`, and nothing here holds for it.

`info -a <n>` and `list -a` ask for an access point's row, which an `AP:` line answers. `sniff`
starts a sniffer that prints such a row for each access point it hears, at moments the air
chooses; `halt` stops it for every halt it reads, and the board says `Sniffer stopped` once it
has. Its parser uses the record as the author of such a table would: an answer line asks the
record what it knows of it, a start line tells it what started. The connection stamps each
read, as the serial reader does, and every time is handed in.

For each strict rule: a row the sniffer prints is not taken, and the board's own answer on a
quiet line is. And the limit, held: with the sniffer running and not known to the record, the
first row inside a question's wait is taken, whoever printed it.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from src.core.hearing import Hearing, Hears, Stop, doubt_of
from src.core.target_ingest import TargetIngestor
from src.protocols import GenericProtocol
from src.protocols.base import ParsedEvent

SNIFFER = "the sniffer"
TABLE = Hears(questions={("info", "-a"): "ap", ("list", "-a"): "ap"},
              stops={("halt",): Stop(frozenset({SNIFFER}), by_writing=True)},
              from_air=frozenset({SNIFFER}), starts={("sniff",): SNIFFER}, at_connect="",
              quiet_s=1.0, wait_s=1.5, air_writes=False)
HOME, NAME = "AP: " + "Home".encode().hex(), "AP: " + "Free WiFi".encode().hex()
STOPPED = "Sniffer stopped"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Board(GenericProtocol):
    """The made-up firmware's parser."""

    HEARS = TABLE

    def __init__(self, clock: _Clock) -> None:
        self._clock = clock
        self.hearing = Hearing(TABLE, clock)

    def parse_line(self, line: str) -> ParsedEvent | None:
        if line == "Sniffing":
            self.hearing.started(SNIFFER)
            return ParsedEvent("info", {"message": line}, line)
        if line.startswith("AP: "):
            ev, kind = ParsedEvent("ap", {"name": line[4:]}, line), "ap"
        elif line == STOPPED:
            ev, kind = ParsedEvent("stopped", {}, line), "halt"
        else:
            return super().parse_line(line)
        fields = self.hearing.doubt(kind, self._clock())
        if fields is not None:
            ev.data.update(fields)
        return ev


class _Conn:
    """A connection that stamps each line it brings, as the serial reader stamps each read."""

    def __init__(self, clock: _Clock) -> None:
        self.port, self.is_connected, self.heard_at = "COM8", True, None
        self._clock, self._callbacks = clock, []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        self.heard_at = self._clock()
        for callback in list(self._callbacks):
            callback(line)


class _Pool:
    def add(self, _target) -> None:
        pass


class Session:
    """The made-up board on a connection that opened at 0 and has been quiet since."""

    def __init__(self) -> None:
        self.clock = _Clock()
        self.conn, self.parser = _Conn(self.clock), _Board(self.clock)
        self.ingest = TargetIngestor(pool=_Pool())
        self.ingest.attach(self.conn, self.parser)
        self.said: list[dict] = []
        self.ingest.add_event_observer(
            lambda ev, _port: self.said.append(ev.data) if ev.event_type != "info" else None)

    def at(self, now: float) -> Session:
        self.clock.now = now
        return self

    def ask(self, line: str) -> Session:
        self.ingest.note_command_writing(self.conn.port, line)
        return self

    def line(self, line: str):
        """Why the app would not take the word of *line*: None for no answer, "" when taken."""
        self.conn.feed(line)
        return doubt_of(self.said[-1])


# -- no run of questions ----------------------------------------------------------------------

def test_a_row_after_the_board_printed_between_two_questions_is_not_taken():
    board = Session().at(100.0).ask("info -a 0")
    assert board.at(100.1).line(HOME) == ""
    board.at(100.5).ask("list -a")
    assert board.at(100.6).line(NAME) == "printing"


def test_the_board_s_answer_to_a_question_on_a_quiet_line_is_taken():
    board = Session().at(100.0).ask("info -a 0")
    assert board.at(100.1).line(HOME) == ""
    board.at(102.0).ask("list -a")
    assert board.at(102.1).line(HOME) == ""


# -- a kind is out once -----------------------------------------------------------------------

def test_a_row_after_the_board_s_answer_to_two_questions_of_one_kind_is_not_taken():
    board = Session().at(100.0).ask("info -a 0").at(100.2).ask("list -a")
    assert board.at(100.3).line(HOME) is None
    assert board.at(100.4).line(NAME) is None


def test_the_board_s_answer_to_one_question_of_its_kind_on_a_quiet_line_is_taken():
    board = Session().at(100.0).ask("list -a")
    assert board.at(100.3).line(HOME) == ""
    assert board.at(100.4).line(NAME) is None


# -- a stop of what prints from the air ends it by being written -------------------------------

def test_a_table_whose_stop_ends_the_sniffer_by_its_answer_is_refused():
    """The sniffer could print `Sniffer stopped` itself, inside the stop's wait."""
    with pytest.raises(ValueError, match="could print that answer itself"):
        replace(TABLE, stops={("halt",): Stop(frozenset({SNIFFER}), by_writing=False)})


def test_the_stop_ends_the_sniffer_as_it_is_written_and_its_answer_ends_nothing_more():
    board = Session().at(10.0).ask("sniff")
    board.conn.feed("Sniffing")
    board.at(100.0).ask("halt")
    assert board.ingest.prints_from_air("COM8") == ()
    board.at(102.0).ask("info -a 0")
    assert board.at(102.1).line(HOME) == ""
    assert board.at(102.2).line(STOPPED) is None, "late, and no question is out"


# -- what the port call names ------------------------------------------------------------------

def test_a_start_the_board_refused_is_not_named_and_still_doubts():
    board = Session().at(10.0).ask("sniff")
    board.conn.feed("Unknown command")
    assert board.ingest.prints_from_air("COM8") is None
    board.at(100.0).ask("info -a 0")
    assert board.at(100.1).line(HOME) == "air"
    board.conn.feed("Sniffing")
    assert board.ingest.prints_from_air("COM8") == (SNIFFER,), "the board's own line"


# -- the limit: what the record does not know of ----------------------------------------------

def test_with_the_sniffer_running_unknown_the_first_row_in_the_wait_is_taken_whoever_printed_it():
    """The app started again while the board's sniffer ran, so nothing is known to run. Its row
    lands first inside the question's wait and is taken as the answer, and the board's own
    answer after it answers nothing. No rule of quiet and waiting can tell the two apart."""
    board = Session().at(100.0).ask("info -a 0")
    assert board.at(100.05).line(NAME) == ""
    assert board.at(100.1).line(HOME) is None
