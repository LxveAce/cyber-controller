"""The question before a Marauder action by number, with the board's printing cut into lines by the
app's own serial reader, and a name from the air that writes a line of the answer.

The run waits for the echo of its ``info -a <n>`` and the nine lines of the answer, and the last
of them gives the address (tests/marauder_answers.py). While a scan runs, the board prints a row
for each network it hears from another task, so a row can come before the echo, between two
lines of the answer, or after it (WiFiScan.cpp:7580-7678). A row prints the network's name byte
for byte. A name writes a line of the answer in two forms: inside its row, with the rest of the
row after it, or whole, cut out by a line end before and after it.

A whole line in a name leaves a scan-row prefix with no kept tail. That row raises doubt for
a matching answer, which the person may acknowledge. A name longer than 32 bytes can write
the whole answer before the board's own different-address answer; the action still stops.
Whether a radio passes such a long name remains for bench B1.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import action_resolver, serial_handler
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.target import Target, TargetType
from tests.marauder_answers import answer
from tests.test_bytes_are_heard import _Reads
from tests.test_marauder_number_asked import no_answer, other_network, said
from tests.test_target_action_run import (
    BSSID,
    DEAUTH,
    DEFAULTS,
    NEIGHBOUR,
    NO_CONFIRM,
    Bench,
    Board,
)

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
        feed(self, self.printed)


def feed(board: Board, printed: bytes) -> None:
    reader = SerialConnection(board.port)
    reader.on_line(board.prints)
    reader._serial = _Reads(reader, [printed])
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
    """A whole-line name leaves row doubt; an inside row breaks a middle answer."""
    return place == "middle" or form == "whole"


def row_question() -> str:
    return (f"A scan row on {PORT} was incomplete. The app cannot be sure which network "
            f"number 3 stands for. You chose {BSSID.lower()}. It sent only the question "
            f"{CHECK}. Send the action anyway?")


def row_sent() -> str:
    return (f"The app sent network number 3 on {PORT} while it could not be sure which "
            "network that number stands for.")


def reader_not_sure() -> str:
    return (f"The scan reader for {PORT} changed or was unavailable while the app checked "
            f"{CHECK}. The app cannot tell which network that number stands for. It sent only "
            "the question. Stop the scan and scan again before running the action.")


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("form,ending", [("inside", ""), ("whole", "\n"),
                                         ("whole", "\r"), ("whole", "\r\n")],
                         ids=["inside", "whole-LF", "whole-CR", "whole-CRLF"])
@pytest.mark.parametrize("line", range(len(WRITTEN)), ids=[text.strip() for text in WRITTEN])
def test_a_name_that_writes_a_line_of_the_answer_can_only_keep_a_board_s_own_match_from_counting(
        bench, line, form, ending, place):
    name = WRITTEN[line] if form == "inside" else ending + WRITTEN[line] + ending
    assert len(name.encode()) <= 32

    board, ran = run(bench, printed(BSSID, name, place))

    if form == "whole":
        if ran.outcome == "sent":
            assert ran.reason == said(PORT) + " " + row_sent()
            assert board.wire == [CHECK, *DEAUTH]
        else:
            assert (ran.outcome, ran.reason) == ("not_sure", no_answer(PORT))
            assert board.wire == [CHECK]
    elif breaks(line, form, place):
        assert (ran.outcome, ran.reason) == ("not_sure", no_answer(PORT))
        assert board.wire == [CHECK]
    else:
        assert (ran.outcome, ran.reason) == ("sent", said(PORT))
        assert board.wire == [CHECK, *DEAUTH]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("form,ending", [("inside", ""), ("whole", "\n"),
                                         ("whole", "\r"), ("whole", "\r\n")],
                         ids=["inside", "whole-LF", "whole-CR", "whole-CRLF"])
@pytest.mark.parametrize("line", range(len(WRITTEN)), ids=[text.strip() for text in WRITTEN])
def test_a_name_that_writes_a_line_naming_the_target_never_turns_another_network_into_it(
        bench, line, form, ending, place):
    # The board holds another network at 3 than the app counted, and the name writes a line of
    # an answer that names the target.
    name = WRITTEN[line] if form == "inside" else ending + WRITTEN[line] + ending

    board, ran = run(bench, printed(NEIGHBOUR, name, place))

    assert ran.outcome == "not_sure"
    assert ran.reason in (no_answer(PORT), other_network(NEIGHBOUR.lower(), port=PORT))
    assert board.wire == [CHECK]


@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"], ids=["LF", "CR", "CRLF"])
def test_a_split_row_cannot_write_the_answer_for_another_network(bench, ending):
    # The name begins its row's line end, the board's echo comes between it and the rest of the
    # name, and the rest writes the whole answer for the target before the board's own for
    # another network. The board's own is then plain output. The split prefix vetoes the match.
    forged = "".join(text + ending for text in WRITTEN[1:])
    assert len(forged.encode()) > 32
    printed_by_both = (f"-50 Ch: 6 {NEIGHBOUR} ESSID: \n".encode() + crlf(WRITTEN[0])
                       + forged.encode() + b" 31 04 \r\n" + crlf(*answer(3, NEIGHBOUR)[1:]))

    board, ran = run(bench, printed_by_both)

    assert ran.outcome == "not_sure"
    assert ran.reason in (no_answer(PORT), other_network(NEIGHBOUR.lower(), port=PORT))
    assert board.wire == [CHECK]
    neighbour = bench.pool.get("ap:" + NEIGHBOUR.lower())
    assert neighbour is not None
    assert (neighbour.mac, neighbour.rssi, neighbour.channel) == (NEIGHBOUR.lower(), -50, 6)
    assert neighbour.extra.get("index") is None


def test_the_genuine_sighting_keeps_its_address_but_not_a_cut_name(bench):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*WRITTEN)))
    feed(board, row("Partial\nmore"))

    neighbour = bench.pool.get("ap:" + NEIGHBOUR.lower())

    assert neighbour is not None
    assert (neighbour.mac, neighbour.ssid, neighbour.rssi, neighbour.channel) == (
        NEIGHBOUR.lower(), "", -50, 6)
    assert neighbour.extra.get("index") is None


def test_a_split_row_seen_before_the_question_is_said_on_a_send_with_questions_off(bench):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*answer(3, BSSID))))
    feed(board, row("\ncut"))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)

    ran = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                    settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT) + " " + row_sent())
    assert board.wire == [CHECK, *DEAUTH]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"], ids=["LF", "CR", "CRLF"])
def test_a_cut_name_around_the_answer_asks_only_if_the_answer_is_whole(
        bench, place, ending):
    board = bench.plug(PORT, board=ThroughTheReader(
        PORT, printed(BSSID, ending + "cut", place)))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)
    target = bench.pool.get(target.key)

    asked = bench.run(port=PORT, target=target, confirmed=True, settings=DEFAULTS)

    if place == "middle":
        assert (asked.outcome, asked.reason) == ("not_sure", no_answer(PORT))
        assert board.wire == [CHECK]
        return
    assert (asked.outcome, asked.reason, asked.doubt_question) == (
        "needs_confirm", row_question(), True)
    assert board.wire == [CHECK]
    board.printed = crlf(*WRITTEN)
    sent = action_resolver.run_target_action(
        bench.dm, target, PORT, "Deauth AP", lines=DEAUTH, origin=Origin.PERSON,
        confirmed=False, acknowledged_doubt=True, settings=DEFAULTS,
        asked=bench.asked, bus=bench.bus, hear=bench.ingestor)
    assert (sent.outcome, sent.reason) == ("sent", said(PORT) + " " + row_sent())
    assert board.wire == [CHECK, CHECK, *DEAUTH]


def test_a_scan_reset_during_the_answer_does_not_clear_a_split_row(bench):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, row("\ncut") + crlf(*WRITTEN)))
    bench.ingestor.note_command_writing(PORT, "scanall")
    board.printed = (row("\ncut")
                     + crlf("> #scanall", "Scanning for APs and Stations. Stop with stopscan")
                     + crlf(*WRITTEN))

    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)
    ran = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                    settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT) + " " + row_sent())
    assert board.wire == [CHECK, *DEAUTH]
    assert bench.ingestor.parser_for(PORT).number_check_doubt()[0] is False


def test_a_parser_replacement_during_the_answer_vetoes_an_old_match(bench, monkeypatch):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*WRITTEN)))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)
    old = bench.ingestor.parser_for(PORT)

    def replace(_seconds):
        bench.ingestor.attach(board, type(old)())

    monkeypatch.setattr(action_resolver.time, "sleep", replace)
    ran = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                    settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("not_sure", reader_not_sure())
    assert board.wire == [CHECK]
    monkeypatch.setattr(action_resolver.time, "sleep", lambda _seconds: None)
    bench.pool.add(Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                          device_source=PORT, extra={"index": 3}))
    retried = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                        settings=NO_CONFIRM)
    assert (retried.outcome, retried.reason) == ("sent", said(PORT))
    assert board.wire == [CHECK, CHECK, *DEAUTH]


def test_a_split_row_arriving_after_the_answer_is_said_with_questions_off(bench, monkeypatch):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*WRITTEN)))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)
    monkeypatch.setattr(action_resolver.time, "sleep", lambda _seconds: feed(board, row("\ncut")))

    ran = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                    settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT) + " " + row_sent())
    assert board.wire == [CHECK, *DEAUTH]


def test_a_clean_new_scan_restores_a_numbered_action(bench):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*WRITTEN)))
    feed(board, row("\ncut"))
    bench.dm.send_text(PORT, "scanall", origin=Origin.PERSON)
    rows = [f"-50 Ch: 6 02:00:00:00:00:0{n} ESSID: N{n} 31 04 " for n in (1, 2, 3)]
    rows.append(f"-50 Ch: 6 {BSSID} ESSID: Lab 31 04 ")
    feed(board, crlf("> #scanall", "Scanning for APs and Stations. Stop with stopscan", *rows))
    target = bench.pool.get("ap:" + BSSID.lower())
    assert target.extra["index"] == 3

    ran = bench.run(port=PORT, target=target, confirmed=False, settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT))
    assert board.wire == ["scanall", CHECK, *DEAUTH]


def test_a_split_sniffbeacon_row_is_said_on_a_send_with_questions_off(bench):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*WRITTEN)))
    bench.ingestor.note_command_writing(PORT, "sniffbeacon")
    feed(board, crlf("> #sniffbeacon", "StartingBeacon sniff. Stop with stopscan"))
    feed(board, row("\ncut"))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)

    ran = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                    settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT) + " " + row_sent())
    assert board.wire == [CHECK, *DEAUTH]


@pytest.mark.parametrize("name,lines,target_type", [
    ("Deauth AP", ("select -a 3", "attack -t deauth"), TargetType.AP),
    ("Probe Flood", ("select -a 3", "attack -t probe"), TargetType.AP),
    ("Evil Portal", ("evilportal -c setap 3", "evilportal -c start"), TargetType.AP),
    ("Deauth Client's AP", ("select -a 3", "attack -t deauth"), TargetType.CLIENT),
])
def test_a_split_row_is_said_on_every_numbered_action_with_questions_off(
        bench, name, lines, target_type):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, row("\ncut") + crlf(*WRITTEN)))
    target = Target(mac=BSSID if target_type is TargetType.AP else "AA:BB:CC:DD:EE:10",
                    target_type=target_type, ssid="Lab", channel=6, device_source=PORT,
                    extra={"index": 3, "ap_mac": BSSID} if target_type is TargetType.CLIENT
                    else {"index": 3})
    bench.pool.add(target)

    ran = bench.run(name, lines, port=PORT, target=bench.pool.get(target.key),
                    confirmed=False, settings=NO_CONFIRM)

    assert (ran.outcome, ran.reason) == ("sent", said(PORT) + " " + row_sent())
    assert board.wire == [CHECK, *lines]


def test_stop_all_can_write_during_the_question_and_cancels_the_action(bench, monkeypatch):
    board = bench.plug(PORT, board=ThroughTheReader(PORT, crlf(*WRITTEN)))
    target = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source=PORT, extra={"index": 3})
    bench.pool.add(target)
    engine = BroadcastEngine(bench.dm, bench.bus)

    def during_wait(_seconds):
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), confirmed=False,
                        origin=Origin.PERSON)

    monkeypatch.setattr(action_resolver.time, "sleep", during_wait)
    ran = bench.run(port=PORT, target=bench.pool.get(target.key), confirmed=False,
                    settings=NO_CONFIRM)

    assert ran.outcome == "not_sure"
    assert "Something else was written" in ran.reason
    assert board.wire == [CHECK, "stopscan"]
