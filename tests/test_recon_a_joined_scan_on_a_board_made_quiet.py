"""The app waits for the board to stop before starting another scan. Otherwise names printed by a
survey could be mistaken for replies to the new command. The stop message follows
CommandLine.cpp:374-392 in v1.20.0.

Simulated bytes pass through the serial reader, ingestor and Marauder parser without opening a
port.
"""
from __future__ import annotations

import pytest

from src.core.recon import radio_net
from src.core.recon.radio import BoardInfo
from src.core.recon.radio_net import NetScan
from tests import test_recon_radio_net as fake
from tests.recon_fakes import Clock, echo
from tests.test_recon_a_joined_scan_through_the_reader import (
    ADDRESS,
    ENDS,
    PING,
    Job,
    quiet,
    starts_heard,
    written,
)
from tests.test_recon_a_name_through_the_reader import PORT, STOP_LINE, Board, row

SCREENS = {"a screen": True, "no screen": False}


class Surveying(Board):
    """A joined board running a survey a person started from the Console. While it surveys it
    prints *rows* in front of whatever it answers. ``stopscan`` prints them, then its echo and
    the stop line, and ends the survey."""

    def __init__(self, monkeypatch, rows: bytes) -> None:
        super().__init__(monkeypatch)
        self.rows, self.surveying = rows, True

    def console(self, command: str, answer: bytes | None = None) -> None:
        rows = self.rows if self.surveying else b""
        self.surveying = self.surveying and command != "stopscan"
        super().console(command, rows + (self.answers[command] if answer is None else answer))


# -- the stop in front of the scan ------------------------------------------------------------------

def test_a_name_written_in_the_moment_of_the_command_meets_a_board_this_app_already_stopped(
        monkeypatch):
    # The board was running sniffbt and has joined no network. The app's note of pingscan falls
    # between the first line of a name's row and the rest of it, so the name's echo and start are
    # the first lines after the note.
    board = Board(monkeypatch)
    board.answers["stopscan"] = row(b"Early") + b"#stopscan\r\n" + STOP_LINE + b"\r\n"
    heard, happened = starts_heard(board), []

    def on_event(event, port):
        if event.event_type == "scan_stopped":
            happened.append("the board said it stopped")
        if event.event_type == "ble_observation" and event.data["label"] == "Tracker":
            board.ingestor.note_command_writing(PORT, "pingscan")

    board.ingestor.add_event_observer(on_event)
    send = board.send

    def wrapped(port: str, command: str) -> None:
        happened.append(f"wrote {command}")
        if command != "pingscan":
            send(port, command)
            return
        board.sent.append(command)
        board.written.append(command)
        board.prints(row(b"Tracker\n#pingscan\n" + PING + b"\n") + b"#pingscan\r\n")

    board.send = wrapped

    Job(board, NetScan("ping"), seconds=5)

    assert happened[:3] == ["wrote stopscan", "the board said it stopped", "wrote pingscan"]
    assert board.sent == ["stopscan", "pingscan", "stopscan"]
    # A start in the name can still look genuine. The final stop reaches a board the app already
    # stopped.
    assert heard == [{"scan": "ping"}]


def test_a_sweep_on_a_quiet_board_is_the_same_on_the_wire_but_for_one_stopscan_in_front(
        monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = quiet(b"pingscan", PING)
    output: list[str] = []

    ran = radio_net.run_net_scan(
        board, BoardInfo(PORT, "v1.20.0"), NetScan("ping"), 5,
        on_host=lambda host: None, on_output=output.append, on_progress=lambda told: None,
        should_cancel=lambda: False, clock=Clock(step=0.25), poll_s=0)

    assert board.sent == ["stopscan", "pingscan", "stopscan"] and board.written == board.sent
    assert (ran.state, ran.message, ran.warnings) == (
        "done", "", [radio_net.SWEEP_END.format(seconds="5 s")])
    assert output[:4] == ["#stopscan", STOP_LINE.decode(), "#pingscan", PING.decode()]


@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
def test_a_sweep_on_a_board_left_surveying_is_started_after_the_survey_stops_and_stopped_by_the_app(
        monkeypatch, screen):
    board = Surveying(monkeypatch, row(b"A\n192.168.1.77\n", screen=screen))
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["stopscan", "pingscan", "stopscan"]
    assert ran.ended == ("done", "", [radio_net.SWEEP_END.format(seconds="5 s")])
    assert ran.result.hosts == [], "an address in a name the survey printed is no host"


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", ["whole", "inside its row"])
def test_a_list_row_a_name_wrote_during_a_survey_is_read_before_the_list_is_asked_for(
        monkeypatch, form, screen, end):
    # The board has another address under the number 1, and portscan -a -t 1 would start on it.
    name = written(form, (b"#list -i", b"[1] 192.168.1.20"), end)
    board = Surveying(monkeypatch, row(name, screen=screen))
    board.answers["list -i"] = b"#list -i\r\n[1] 192.168.1.33\r\n"
    board.answers["portscan -a -t 1"] = quiet(
        b"portscan -a -t 1", b"StartingSelected: 192.168.1.33. Stop with stopscan")

    # A look at the clock for each line, and five lines come before the stop line.
    ran = Job(board, ADDRESS, looks=6, clock=Clock(step=0.01))

    assert board.sent == ["stopscan", "list -i"]
    assert ran.ended[:2] == ("failed", radio_net.NOT_LISTED.format(address="192.168.1.20"))


def test_a_stop_in_front_that_the_app_s_send_refuses_fails_the_scan_and_sends_nothing():
    boards = fake.joined()
    boards.refuse["stopscan"] = "The board on SIM7 is at its Dead Man's Switch prompt."

    ran = fake.Job(boards, fake.PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", "The board on SIM7 is at its Dead Man's Switch prompt.")
    assert boards.sent == []


def test_a_board_that_does_not_say_it_stopped_is_sent_nothing_more_and_the_console_is_named():
    boards = fake.joined()
    boards.answers["stopscan"] = [echo("stopscan")]

    ran = fake.Job(boards, fake.PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == ("failed", radio_net.NOT_QUIET)
    assert boards.sent == [("SIM7", "stopscan")]
    assert radio_net.NOT_QUIET == (
        "This app sends stopscan before a scan of the joined network, and the board did not say "
        "that it stopped. So the scan was not sent. If the board is busy, send stopscan from the "
        "Console and try again.")


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", ["whole", "inside its row"])
def test_a_stop_line_a_name_writes_before_the_board_stops_marks_the_start(
        monkeypatch, form, screen, end):
    # The name's row comes behind the echo of stopscan, in front of the board's own stop line. The
    # app takes the name's line as the stop and sends its command, and the board's late row and
    # stop line come behind the note of it.
    board = Board(monkeypatch)
    board.answers["stopscan"] = b"#stopscan\r\n" + row(written(form, (STOP_LINE,), end),
                                                       screen=screen)
    board.answers["pingscan"] = (row(b"Late", screen=screen) + STOP_LINE + b"\r\n"
                                 + quiet(b"pingscan", PING))

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["stopscan", "pingscan"]
    assert ran.result.warnings[-1] == radio_net.UNSURE_START, "the start was not marked"


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", ["whole", "inside its row"])
def test_a_stop_line_a_name_writes_before_the_board_s_echo_of_stopscan_is_no_stop(
        monkeypatch, form, screen, end):
    board = Board(monkeypatch)
    board.answers["stopscan"] = row(written(form, (STOP_LINE,), end), screen=screen) + (
        b"#stopscan\r\n")

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["stopscan"]
    assert ran.ended == ("failed", radio_net.NOT_QUIET, [])
