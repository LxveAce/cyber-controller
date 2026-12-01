"""The question before a Marauder action by number, with the board's printing cut into lines by the
app's own serial reader, and a name from the air that writes a line of the answer.

The run waits for the echo of its ``info -a <n>`` and the nine lines of the answer, and the last
of them gives the address (tests/marauder_answers.py). While a scan runs, the board prints a row
for each network it hears from another task, so a row can come before the echo, between two
lines of the answer, or after it (WiFiScan.cpp:7580-7678). A row prints the network's name byte
for byte. A name writes a line of the answer in two forms: inside its row, with the rest of the
row after it, or whole, cut out by a line end before and after it.

Before this, the app asked no question, so no such line could do anything to one. Here a name
of 32 bytes or less can only break the answer or make it not count, and the run is refused,
which is more careful. A name longer than a network name may be (if the radio passes one, bench
B1) can write a whole answer that names the chosen network before the board's own, and the run
then goes as the settings say, with words that say the app is not sure. That is held at the
end.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import serial_handler
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.target import Target, TargetType
from tests.marauder_answers import answer
from tests.test_bytes_are_heard import _Reads
from tests.test_marauder_number_asked import no_answer, other_network, said
from tests.test_target_action_run import BSSID, DEAUTH, NEIGHBOUR, NO_CONFIRM, Bench, Board

PORT = "NO-SUCH-PORT-FOR-A-TEST"
CHECK = "info -a 3"


class ThroughTheReader(Board):
    """A board whose printing for the question is *printed*, bytes that the app's own serial
    reader cuts into lines and hands on as this port's lines."""

    def __init__(self, port: str, printed: bytes) -> None:
        super().__init__(port)
        self.printed = printed

    def _put(self, written) -> None:
        if written != CHECK:
            super()._put(written)
            return
        self.wire.append(written)
        reader = SerialConnection(self.port)
        reader.on_line(self.prints)
        reader._serial = _Reads(reader, [self.printed])
        reader._set_state(ConnectionState.CONNECTED)
        reader._reader_loop()


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    return Bench(monkeypatch)


def run(bench, printed: bytes):
    """Deauth AP on the network the app counted as number 3 of the board on PORT, with the
    board printing *printed* for the question, and no question of the settings."""
    board = bench.plug(PORT, board=ThroughTheReader(PORT, printed))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)
    return board, bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                            settings=NO_CONFIRM)


def crlf(*lines: str) -> bytes:
    """What the board prints for *lines*: println ends each with CR LF."""
    return "".join(line + "\r\n" for line in lines).encode()


def row(name: str) -> bytes:
    """A scan row of another network, named *name* byte for byte (WiFiScan.cpp:7580-7678)."""
    return f"-50 Ch: 6 {NEIGHBOUR} ESSID: {name} 31 04 \r\n".encode()


#: The answer's lines as the target's address writes them: the echo first, the address third.
WRITTEN = answer(3, BSSID)
#: Where a row comes: before the echo, after the fifth line of the answer, after its last.
PLACES = {"first": 0, "middle": 5, "last": len(WRITTEN)}


def printed(holds: str, name: str, place: str) -> bytes:
    """The board's echo and answer for the network *holds*, with a row named *name* at
    *place*."""
    lines = answer(3, holds)
    at = PLACES[place]
    return crlf(*lines[:at]) + row(name) + crlf(*lines[at:])


def breaks(line: int, form: str, place: str) -> bool:
    """Whether the name's line keeps the board's answer from counting: any row between two of
    its lines, and an echo of the question that stands whole before or after it."""
    return place == "middle" or (form == "whole" and line == 0)


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("form", ["inside", "whole"])
@pytest.mark.parametrize("line", range(len(WRITTEN)), ids=[text.strip() for text in WRITTEN])
def test_a_name_that_writes_a_line_of_the_answer_can_only_keep_a_board_s_own_match_from_counting(
        bench, line, form, place):
    name = WRITTEN[line] if form == "inside" else "\n" + WRITTEN[line] + "\n"
    assert len(name.encode()) <= 32

    board, ran = run(bench, printed(BSSID, name, place))

    if breaks(line, form, place):
        assert (ran.outcome, ran.reason) == ("not_sure", no_answer(PORT))
        assert board.wire == [CHECK]
    else:
        assert (ran.outcome, ran.reason) == ("sent", said(PORT))
        assert board.wire == [CHECK, *DEAUTH]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("form", ["inside", "whole"])
@pytest.mark.parametrize("line", range(len(WRITTEN)), ids=[text.strip() for text in WRITTEN])
def test_a_name_that_writes_a_line_naming_the_target_never_turns_another_network_into_it(
        bench, line, form, place):
    # The board holds another network at 3 than the app counted, and the name writes a line of
    # an answer that names the target.
    name = WRITTEN[line] if form == "inside" else "\n" + WRITTEN[line] + "\n"

    board, ran = run(bench, printed(NEIGHBOUR, name, place))

    assert (ran.outcome, ran.reason) == ("not_sure", no_answer(PORT) if breaks(line, form, place)
                                         else other_network(NEIGHBOUR.lower(), port=PORT))
    assert board.wire == [CHECK]


def test_a_known_limit_a_name_longer_than_a_network_name_writes_a_whole_answer_first(bench):
    # The name begins its row's line end, the board's echo comes between it and the rest of the
    # name, and the rest writes the whole answer for the target before the board's own for
    # another network. The board's own is then plain output. The match is said not to be sure.
    forged = "".join(text + "\n" for text in WRITTEN[1:])
    assert len(forged.encode()) > 32
    printed_by_both = (f"-50 Ch: 6 {NEIGHBOUR} ESSID: \n".encode() + crlf(WRITTEN[0])
                       + forged.encode() + b" 31 04 \r\n" + crlf(*answer(3, NEIGHBOUR)[1:]))

    board, ran = run(bench, printed_by_both)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT))
    assert board.wire == [CHECK, *DEAUTH]
