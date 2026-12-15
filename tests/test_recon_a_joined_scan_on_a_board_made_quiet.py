"""The app waits for the board to stop before starting another scan. Otherwise names printed by a
survey could be mistaken for replies to the new command. The stop message follows
CommandLine.cpp:374-392 in v1.20.0.

Simulated bytes pass through the serial reader, ingestor and Marauder parser without opening a
port.
"""
from __future__ import annotations

import random
from pathlib import Path

import pytest

from src.core.recon import radio_net
from src.core.recon.radio import NOT_CONFIRMED, STOP_WITHIN_S, BoardInfo, RadioRefused
from src.core.recon.radio_net import NetScan
from tests import test_recon_radio_net as fake
from tests.recon_fakes import (
    Clock,
    FakeBoards,
    echo,
    listed,
    net_started,
    port_open,
    port_progress,
)
from tests.test_recon_a_joined_scan_through_the_reader import (
    ADDRESS,
    ENDS,
    LAST_LINE,
    PING,
    SELECTED,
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
    assert ran.ended[:2] == ("failed", radio_net.NOT_LISTED.format(
        address="192.168.1.20") + f" {radio_net.STOP_WAS_SENT}")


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

    assert (ran.result.state, ran.result.message) == ("failed", radio_net.NOT_STOPPED)
    assert boards.sent == [("SIM7", "stopscan")]
    assert radio_net.NOT_STOPPED == (
        "This app sent stopscan and read no line from the board that says it stopped within 2 s, "
        "so the scan was not sent. If the board is busy, send stopscan from the Console and try "
        "again.")


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", ["whole", "inside its row"])
def test_a_stop_line_a_name_writes_before_the_board_stops_marks_the_start(
        monkeypatch, form, screen, end):
    # The name's row comes behind the echo of stopscan, in front of the board's own stop line. The
    # app takes the name's line as the stop, the board prints nothing more for the quiet wait, and
    # the board's late row and stop line come behind the note of the command.
    board = Board(monkeypatch)
    board.answers["stopscan"] = b"#stopscan\r\n" + row(written(form, (STOP_LINE,), end),
                                                       screen=screen)
    board.answers["pingscan"] = (row(b"Late", screen=screen) + STOP_LINE + b"\r\n"
                                 + quiet(b"pingscan", PING))

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["stopscan", "pingscan"]
    assert ran.ended == ("interrupted", radio_net.SWEEP_LEFT.format(seconds="5 s"),
                         [radio_net.UNSURE_START])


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
    assert ran.ended == ("failed", radio_net.NOT_STOPPED, [])


def test_a_start_a_name_wrote_on_a_board_that_joined_no_network_is_not_said_to_be_done(
        monkeypatch):
    # The name's echo and start come behind its first line, after the app's note of pingscan, so
    # the start is marked. The board never started.
    board = Board(monkeypatch)
    board.answers["pingscan"] = row(b"Tracker\n#pingscan\n" + PING + b"\n") + b"#pingscan\r\n"

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["stopscan", "pingscan"], "a stopscan was sent after the command"
    assert ran.ended == ("interrupted", radio_net.SWEEP_LEFT.format(seconds="5 s"),
                         [radio_net.UNSURE_START])
    assert ran.result.message == (
        "The board does not say when a sweep is finished. This app stopped listening after 5 s, "
        "and the board may still be scanning.")


def every_port(board: Board, before_the_echo: bytes = b"") -> None:
    """A joined board with 192.168.1.20 under the number 0 in its list, which prints
    *before_the_echo* in front of its echo of the port scan."""
    board.answers["list -i"] = b"#list -i\r\n[0] 192.168.1.20\r\n"
    board.answers["portscan -a -t 0"] = before_the_echo + quiet(b"portscan -a -t 0", SELECTED)


AT_2000 = b"Checking IP: 192.168.1.20 Port: 2000\r\n"           # WiFiScan.cpp:11785-11788


def test_a_marked_port_scan_whose_length_ran_out_is_not_said_to_be_stopped(monkeypatch):
    board = Board(monkeypatch)
    every_port(board, row(b"Survey row"))

    ran = Job(board, ADDRESS, seconds=5, at={2: AT_2000})

    assert board.sent == ["stopscan", "list -i", "portscan -a -t 0"]
    assert ran.ended == ("interrupted", radio_net.PORTS_LEFT_AT.format(port="2,000"),
                         [radio_net.UNSURE_START])
    assert "Stopped" not in ran.result.message
    assert ran.result.message == ("This app stopped listening at port 2,000 of 65,535, and the "
                                  "board may still be trying ports.")


def test_a_marked_port_scan_that_ran_out_before_the_board_said_how_far_it_was_says_so(
        monkeypatch):
    board = Board(monkeypatch)
    every_port(board, row(b"Survey row"))

    ran = Job(board, ADDRESS, seconds=5)

    assert board.sent == ["stopscan", "list -i", "portscan -a -t 0"]
    assert ran.ended == ("interrupted", radio_net.PORTS_LEFT_EARLY, [radio_net.UNSURE_START])
    assert ran.result.message == ("This app stopped listening before the board said how far it "
                                  "was, and the board may still be trying ports.")


def test_an_unmarked_port_scan_whose_length_ran_out_is_stopped_and_says_so(monkeypatch):
    board = Board(monkeypatch)
    every_port(board)

    ran = Job(board, ADDRESS, seconds=5, at={2: AT_2000})

    assert board.sent == ["stopscan", "list -i", "portscan -a -t 0", "stopscan"]
    assert ran.ended == ("cancelled", "Stopped at port 2,000 of 65,535.", [])


# The words that say a scan was stopped, each as a marker with the fields its text takes.
MARKERS = {"SWEEP_END": "MARK {seconds}", "ARP_END": "MARK {seconds} {addresses} {margin}",
           "PORTS_STOPPED": "MARK {port}", "PORTS_NOT_REACHED": "MARK"}
# Each way the app ends a scan by itself: the command, the start the board prints, the scan, its
# length, and what the board prints while it runs.
TO = {"address": "192.168.1.20"}
ENDED_BY_THE_APP = {
    "a ping sweep at its length": ("pingscan", "ping", {}, NetScan("ping"), 5, []),
    "an ARP sweep at the end of its own length": ("arpscan", "arp", {}, NetScan("arp"), None, []),
    "every port at its length": ("portscan -a -t 1", "ports", TO, ADDRESS, 5,
                                 [port_progress("192.168.1.20", 2000)]),
    "every port at its length before any progress": ("portscan -a -t 1", "ports", TO, ADDRESS, 5,
                                                     []),
    "every port after its last ports": ("portscan -a -t 1", "ports", TO, ADDRESS, None,
                                        [port_progress("192.168.1.20", 65000)]),
}


def refused_after_the_stop_in_front(boards: FakeBoards) -> None:
    """The app's send refuses every stopscan once the first has gone."""
    send = boards.send

    def refusing(port: str, command: str) -> None:
        if command == "stopscan" and boards.sent:
            raise RadioRefused("The port is closed.")
        send(port, command)

    boards.send = refusing


def ended_by_the_app(case: str, stop: str) -> fake.Job:
    command, scan, more, plan, seconds, during = ENDED_BY_THE_APP[case]
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), listed(1,"192.168.1.20")]
    marked = {"after_other_lines": True} if stop == "held" else {}
    boards.answers[command] = net_started(command, scan, **more, **marked)
    if stop == "refused":
        refused_after_the_stop_in_front(boards)
    return fake.Job(boards, plan, seconds, clock=Clock(step=0.25), during=during)


@pytest.mark.parametrize("stop", ["held", "refused"])
@pytest.mark.parametrize("case", ENDED_BY_THE_APP)
def test_the_words_of_a_stop_are_never_used_for_a_scan_this_app_did_not_stop(
        monkeypatch, case, stop):
    for name, marker in MARKERS.items():
        monkeypatch.setattr(radio_net, name, marker)

    ran = ended_by_the_app(case, stop)

    assert [command for _port, command in ran.boards.sent].count("stopscan") == 1
    assert ran.result.state == "interrupted"
    said = [ran.result.message, *ran.result.warnings]
    assert not any("MARK" in words for words in said), said
    if stop == "held":
        assert ran.result.warnings[-1] == radio_net.UNSURE_START
    else:
        assert "The board could not be told to stop: The port is closed." in ran.result.warnings


def test_every_port_whose_stop_was_refused_after_its_last_ports_says_where_the_app_stopped(
        monkeypatch):
    ran = ended_by_the_app("every port after its last ports", "refused")

    assert (ran.result.state, ran.result.message, ran.result.warnings) == (
        "interrupted", radio_net.PORTS_LEFT_AT.format(port="65,000"),
        ["The board could not be told to stop: The port is closed.",
         radio_net.PORTS_TAIL.format(seconds="1 min 0 s")])


def test_a_board_on_another_address_whose_stop_was_refused_does_not_say_it_was_stopped():
    boards = FakeBoards()
    fake.scanning_ports(boards, address="192.168.1.99")
    refused_after_the_stop_in_front(boards)

    ran = fake.Job(boards, ADDRESS, stop_after=0)

    assert (ran.result.state, ran.result.message, ran.result.warnings) == (
        "failed", radio_net.ON_ANOTHER_ADDRESS.format(
            found="192.168.1.99", address="192.168.1.20") + f" {radio_net.STOP_WAS_SENT}",
        ["The board could not be told to stop: The port is closed."])


def test_a_port_of_another_address_printed_while_the_board_stops_is_not_shown_as_a_host():
    # The board started on another address than the one asked for, and prints a port of it on
    # its way to the stop line. The scan has failed for the address, and the page is told no
    # host of it while the board stops.
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), listed(1, "192.168.1.20")]
    boards.answers["portscan -a -t 1"] = net_started(
        "portscan -a -t 1", "ports", address="192.168.1.33")
    boards.answers["stopscan"] = [echo("stopscan"), port_open("192.168.1.33", 22),
                                  ("scan_stopped", {}, "Stopping WiFi tran/recv")]

    ran = fake.Job(boards, ADDRESS)

    assert ran.result.state == "failed" and ran.result.hosts == []
    assert [command for _port, command in boards.sent][-1] == "stopscan"
    assert ran.told == []
    # Read and shown in the output, after the stop in front and after the scan's own stop.
    assert ran.output.count("192.168.1.33: 22") == 2


def test_a_scan_that_fails_after_the_stop_in_front_says_the_stop_was_sent():
    boards = FakeBoards()
    boards.answers["pingscan"] = [echo("pingscan")]

    ran = fake.Job(boards, fake.PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}")
    # What the app sent and what it read, and no more: what else stopscan ends on a board, and
    # whether the board printed the stop line, is not known here.
    assert radio_net.STOP_WAS_SENT == ("This app sent stopscan before the scan's command, read a "
                                       "line from the board that says it stopped, and then read no "
                                       "byte from it for 1 s.")


def test_a_scan_whose_stop_in_front_was_refused_does_not_say_the_stop_was_sent():
    boards = fake.joined()
    boards.refuse["stopscan"] = "The port is closed."

    ran = fake.Job(boards, fake.PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == ("failed", "The port is closed.")


def test_a_scan_that_started_and_ended_does_not_say_the_stop_was_sent():
    ran = fake.Job(fake.joined(), fake.PING, seconds=5, clock=Clock(step=0.25))

    assert ran.result.state == "done"
    assert not any(radio_net.STOP_WAS_SENT in words
                   for words in [ran.result.message, *ran.result.warnings])


def watched(board: Board, plan: NetScan, seconds=None, at=None, looks=None):
    """The scan's result, and each task it handed on with the look at its stop flag it came
    after. *at* and *looks* are as for ``Job``."""
    asked, told = [0], []

    def cancel() -> bool:
        asked[0] += 1
        assert asked[0] < 200_000, "the scan went on and did not end"
        if asked[0] in (at or {}):
            board.prints(at[asked[0]])
        return looks is not None and asked[0] > looks

    result = radio_net.run_net_scan(
        board, BoardInfo(PORT, "v1.20.0"), plan, seconds, on_host=lambda host: None,
        on_output=lambda line: None, on_progress=lambda progress: told.append(
            (asked[0], progress.task)), should_cancel=cancel, clock=Clock(step=0.25), poll_s=0)
    return result, told


def test_a_marked_scan_says_while_it_runs_that_the_stop_is_left_to_the_person(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = row(b"A") + quiet(b"pingscan", PING)

    ran, told = watched(board, NetScan("ping"), looks=3)

    assert told == [(0, radio_net.UNSURE_LIVE)], "said before the first look, and once"
    assert ran.state == "done" and board.sent == ["stopscan", "pingscan", "stopscan"]
    assert radio_net.UNSURE_LIVE == (
        "The start line came after other lines the board printed once the command was sent, and "
        "a name from the air can write such lines. This app will not send stopscan by itself "
        "when the scan ends: stop the scan here, or send stopscan from the Console.")


def test_every_progress_of_a_marked_sweep_with_a_length_carries_the_mark(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = row(b"A") + quiet(b"pingscan", PING)

    _result, told = watched(board, NetScan("ping"), seconds=5)

    tasks = [task for _look, task in told]
    assert tasks[0] == radio_net.UNSURE_LIVE and len(tasks) > 2
    assert set(tasks[1:]) == {f"{radio_net.WAITING} {radio_net.UNSURE_LIVE}"}


def test_every_progress_of_a_marked_port_scan_carries_the_mark(monkeypatch):
    board = Board(monkeypatch)
    every_port(board, row(b"Survey row"))

    _result, told = watched(board, ADDRESS, at={2: AT_2000}, looks=8)

    assert told[0] == (0, radio_net.UNSURE_LIVE)
    assert [task for _look, task in told[1:]] == [
        f"Port 2,000 of 65,535. {radio_net.UNSURE_LIVE}"]


def test_the_progress_of_an_unmarked_start_is_as_it_was(monkeypatch):
    board = Board(monkeypatch)
    every_port(board)
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    _sweep, of_a_sweep = watched(board, NetScan("ping"), seconds=5)
    _ports, of_ports = watched(board, ADDRESS, at={2: AT_2000}, looks=8)

    assert of_a_sweep and {task for _look, task in of_a_sweep} == {radio_net.WAITING}
    assert [task for _look, task in of_ports] == ["Port 2,000 of 65,535"]


# Each line that ends the parser's reading of a joined scan, with the echo of the command it must
# come right behind (marauder.py, _state_line). A joined scan writes none of these commands.
OTHER_SCANS = {
    "reboot": (b"#reboot",),
    "scanall": (b"#scanall", b"Scanning for APs and Stations. Stop with stopscan"),
    "recon": (b"#recon wifi", b"active"),
    "sniffbeacon": (b"#sniffbeacon", b"StartingBeacon sniff. Stop with stopscan"),
    "sniffbt": (b"#sniffbt", b"StartingBluetooth scan. Stop with stopscan"),
}
DURING = {"first": 1, "middle": 6, "last": 12}
HOST = b"192.168.1.7\r\n"


def hosts_of(ran: Job) -> list[str]:
    return [host.key for host in ran.result.hosts]


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", ["whole", "inside its row"])
@pytest.mark.parametrize("look", DURING.values(), ids=DURING.keys())
@pytest.mark.parametrize("other", OTHER_SCANS)
def test_a_name_that_writes_a_line_of_another_scan_while_a_joined_scan_runs_changes_nothing(
        monkeypatch, other, look, form, screen, end):
    board = Board(monkeypatch)
    board.answers["pingscan"] = quiet(b"pingscan", PING)
    name = row(written(form, OTHER_SCANS[other], end), screen=screen)

    ran = Job(board, NetScan("ping"), at={look: name + HOST}, looks=12, clock=Clock(step=0.01))

    assert ran.ended[:2] == ("done", "")
    assert hosts_of(ran) == ["192.168.1.7"]
    assert board.sent == ["stopscan", "pingscan", "stopscan"] and board.written == board.sent


@pytest.mark.parametrize("form", ["whole", "inside its row"])
@pytest.mark.parametrize("other", OTHER_SCANS)
def test_a_name_can_still_end_the_reading_of_a_scan_after_a_console_command_the_board_never_took(
        monkeypatch, other, form):
    # A person sent the command from the Console and the board did not take it. A name then writes
    # its echo and the line behind it. The parser stops reading the joined scan's lines, and the
    # job is not told: the host the board prints after it is no host.
    board = Board(monkeypatch)
    board.answers["pingscan"] = quiet(b"pingscan", PING)
    command = OTHER_SCANS[other][0][1:].decode()
    name = row(written(form, OTHER_SCANS[other], b"\n"))

    ran = Job(board, NetScan("ping"), at={6: lambda: board.console(command, answer=name + HOST)},
              looks=12, clock=Clock(step=0.01))

    assert ran.ended[:2] == ("done", "")
    assert hosts_of(ran) == []
    assert board.sent == ["stopscan", "pingscan", "stopscan"]


class StillPrinting(Board):
    """A board that took the app's stopscan while a survey it runs still had rows on their way.

    It echoes the first stopscan at once and prints *then* behind the echo. Each of *rows* is a
    time on the job's clock and what the board prints once that time has come. Its own stop line
    comes at *stops_at*, or never with None, and the survey prints no row after it. A command
    written before the stop line is noted in the parser when it is written, as the device manager
    notes it, and answered after the stop line, as the board takes one command at a time. The
    job's clock moves by *step* at each look."""

    def __init__(self, monkeypatch, *, then: bytes = b"", rows=(), stops_at=None,
                 step: float = 0.05) -> None:
        super().__init__(monkeypatch)
        self.then, self.rows, self.stops_at = then, sorted(rows), stops_at
        self.ticks = Clock(step=step)
        self.stopped, self.waiting = False, []
        self.wrote: list[tuple[str, float]] = []
        self.last_printed = 0.0     # when the board last printed a row or its stop line

    def clock(self) -> float:
        now = self.ticks()
        due = [raw for at, raw in self.rows if at <= now]
        self.rows = [(at, raw) for at, raw in self.rows if at > now]
        for raw in due:
            if not self.stopped:
                self.prints(raw)
                self.last_printed = now
        self._stop_when_due(now)
        return now

    def _stop_when_due(self, now: float) -> None:
        if self.stopped or self.stops_at is None or now < self.stops_at:
            return
        self.stopped = True
        self.prints(STOP_LINE + b"\r\n")
        self.last_printed = now
        for command in self.waiting:
            self.prints(self.answers[command])
        self.waiting = []

    def send(self, port: str, command: str) -> None:
        self.sent.append(command)
        self.written.append(command)
        self.wrote.append((command, self.ticks.now))
        self.ingestor.note_command_writing(PORT, command)
        if self.sent == ["stopscan"]:
            self.prints(b"#stopscan\r\n" + self.then)
            self._stop_when_due(self.ticks.now)
        elif self.stopped:
            self.prints(self.answers[command])
        else:
            self.waiting.append(command)

    def written_at(self, command: str) -> float:
        times = [at for wrote, at in self.wrote if wrote == command]
        assert times, f"{command} was never written: {self.sent}"
        return times[0]


# A row that was on its way when the board took stopscan, whose name writes the stop line.
FORGED_STOP = row(b"Tracker\n" + STOP_LINE + b"\n")
OTHER_SELECTED = b"StartingSelected: 192.168.1.33. Stop with stopscan"
# Each way the rows that follow a name's stop line were read as the scan's: what the board prints
# behind its echo of stopscan, a row that comes later, and the scan.
SPOOFED = {
    # The reader has read the first line of the late row when the command is noted, so the name's
    # echo is the first line after the note, as the board's own would be.
    "a start the board never made": (FORGED_STOP + b"-60 Device: Late\n",
                                     b"#pingscan\n" + PING + b"\n\r\n", NetScan("ping")),
    "a start and a host": (FORGED_STOP, row(b"Late\n#pingscan\n" + PING + b"\n192.168.1.77\n"),
                           NetScan("ping")),
    "the row of the list": (FORGED_STOP, row(b"Late\n#list -i\n[1] 192.168.1.20\n"), ADDRESS),
}


def spoofed(monkeypatch, case: str, *, stops_at, more=()) -> StillPrinting:
    """The board of *case*: its late row half a second in, then *more*. In the case of the list
    the board has the address asked for under the number 2, and another under the number 1."""
    then, late, _plan = SPOOFED[case]
    board = StillPrinting(monkeypatch, then=then, rows=[(0.5, late), *more], stops_at=stops_at)
    if case == "a start and a host":
        board.answers["pingscan"] = quiet(b"pingscan", PING) + b"192.168.1.20\r\n"
    else:
        board.answers["pingscan"] = b"#pingscan\r\n"            # it has joined no network
    board.answers["list -i"] = b"#list -i\r\n[1] 192.168.1.33\r\n[2] 192.168.1.20\r\n"
    board.answers["portscan -a -t 1"] = quiet(b"portscan -a -t 1", OTHER_SELECTED)
    board.answers["portscan -a -t 2"] = quiet(b"portscan -a -t 2", SELECTED)
    return board


def test_a_start_a_name_wrote_behind_its_stop_line_is_read_before_the_scan_and_stops_nothing(
        monkeypatch):
    board = spoofed(monkeypatch, "a start the board never made", stops_at=1.3,
                    more=[(0.9, row(b"More"))])
    heard = starts_heard(board)

    ran = Job(board, NetScan("ping"), seconds=5, clock=board.clock)

    assert board.written_at("pingscan") - board.last_printed >= radio_net.QUIET_S
    assert heard == [], "the name's start was read before the command was written"
    assert board.sent == ["stopscan", "pingscan"], "no stopscan of the app's own after the start"
    assert ran.ended == ("failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}", [])


def test_a_start_and_a_host_a_name_wrote_behind_its_stop_line_are_no_part_of_the_scan(
        monkeypatch):
    board = spoofed(monkeypatch, "a start and a host", stops_at=1.3)
    heard = starts_heard(board)

    ran = Job(board, NetScan("ping"), seconds=5, clock=board.clock)

    assert board.written_at("pingscan") - board.last_printed >= radio_net.QUIET_S
    assert heard == [{"scan": "ping"}], "the board's own start, right behind the note"
    assert board.sent == ["stopscan", "pingscan", "stopscan"]
    assert ran.ended == ("done", "", [radio_net.SWEEP_END.format(seconds="5 s")])
    assert hosts_of(ran) == ["192.168.1.20"]


def test_a_row_of_the_list_a_name_wrote_behind_its_stop_line_chooses_no_number(monkeypatch):
    board = spoofed(monkeypatch, "the row of the list", stops_at=1.3)

    ran = Job(board, ADDRESS, looks=3, clock=board.clock)

    assert board.written_at("list -i") - board.last_printed >= radio_net.QUIET_S
    assert board.sent == ["stopscan", "list -i", "portscan -a -t 2", "stopscan"]
    assert ran.ended == ("cancelled", radio_net.PORTS_NOT_REACHED, [])


@pytest.mark.parametrize("case", SPOOFED)
def test_a_board_that_goes_on_printing_after_a_stop_line_is_sent_no_scan(monkeypatch, case):
    # The survey goes on: a row every 0.4 s, for longer than the wait.
    board = spoofed(monkeypatch, case, stops_at=None,
                    more=[(0.4 * at, row(b"Row %d" % at)) for at in range(2, 30)])

    ran = Job(board, SPOOFED[case][2], seconds=5, clock=board.clock)

    assert ran.ended == ("failed", radio_net.NOT_QUIET, [])
    assert board.written == ["stopscan"]
    assert radio_net.NOT_QUIET == (
        "This app sent stopscan and read a line from the board that says it stopped, and then "
        "bytes kept coming from it: within 2 s of that line it was never 1 s without one. This app "
        "sends a scan of the joined network only after such a quiet, so the scan was not sent. "
        "If the board is busy, send stopscan from the Console and try again.")


def test_a_stop_line_late_in_its_time_with_a_row_behind_it_still_gets_a_whole_quiet(monkeypatch):
    # The stop line comes near the end of the time the board has for it, and a row that was on
    # its way comes behind it. The quiet after that row is watched whole.
    late = STOP_WITHIN_S - 0.1
    board = StillPrinting(monkeypatch, rows=[(late, FORGED_STOP), (late + 0.4, row(b"Late"))])
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5, clock=board.clock)

    assert board.written_at("pingscan") - board.last_printed >= radio_net.QUIET_S
    assert board.last_printed > STOP_WITHIN_S
    assert ran.ended == ("failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}", [])


# What a board can go on printing that makes no line: a line end on its own, which the reader
# drops, and a piece of a row whose line end has not come.
NO_LINE = {**{f"a blank {name}": end for name, end in ENDS.items()},
           "a piece of a row": b"-61 Device: Head"}


@pytest.mark.parametrize("bytes_", NO_LINE.values(), ids=NO_LINE.keys())
def test_bytes_that_make_no_line_after_the_stop_line_start_the_quiet_again(monkeypatch, bytes_):
    # A name's stop line, then the board prints bytes every 0.2 s up to 0.8 s and no line. The
    # board's own stop line never comes.
    board = StillPrinting(monkeypatch, then=FORGED_STOP,
                          rows=[(0.2 * at, bytes_) for at in range(1, 5)])
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    Job(board, NetScan("ping"), seconds=5, clock=board.clock)

    assert 0.8 <= board.last_printed < 0.9
    assert board.written_at("pingscan") - board.last_printed >= radio_net.QUIET_S


@pytest.mark.parametrize("plan", [NetScan("ping"), ADDRESS], ids=["ping", "every port"])
def test_a_second_of_silence_does_not_prove_who_wrote_the_stop_line(monkeypatch, plan):
    # A second of silence after a misleading stop line can leave the survey running. The board
    # ignores further commands until it stops.
    board = StillPrinting(monkeypatch, then=FORGED_STOP)

    ran = Job(board, plan, seconds=5, clock=board.clock)

    first = "pingscan" if plan.kind == "ping" else "list -i"
    assert board.sent == ["stopscan", first] and not board.stopped
    assert ran.result.state == "failed"


def names_in_the_air(seed: int) -> bytes:
    """A row whose name writes, in an order the seed gives, hosts, a port, a stop, an ARP start
    and a prompt, whole and in pieces."""
    pick = random.Random(seed)
    end = pick.choice([b"\n", b"\r\n", b"\r"])
    whole = [b"192.168.1.77", b"192.168.1.77: 22", STOP_LINE, b"#arpscan",
             b"StartingARP Scan. Stop with stopscan", b"> #stopscan"]
    split = [b"192.168.1.", b"77", b"192.168.1.77:", b" 22", b"Stopping WiFi", b" tran/recv",
             b"StartingPing", b" Scan. Stop with stopscan", b"> ", b"#stopscan"]
    random.Random(seed).shuffle(whole)
    random.Random(seed + 1).shuffle(split)
    return row(b"Tracker" + end + end.join(whole + split) + end, screen=seed % 2 == 0)


ASKED = {"ping": NetScan("ping"), "every port": ADDRESS}
SWEPT = quiet(b"pingscan", PING) + b"192.168.1.20\r\n"
# Each ordinary scan: what it is, what the board answers, what it prints at the second look while
# the scan runs, the seconds asked for, and what came of it before the quiet wait was built.
ORDINARY = {
    "a quiet ping sweep with a host": (
        "ping", {"pingscan": SWEPT}, None, 3,
        ("done", "", [radio_net.SWEEP_END.format(seconds="3 s")], ["192.168.1.20"],
         ["stopscan", "pingscan", "stopscan"])),
    "a board that has joined no network": (
        "ping", {"pingscan": b"#pingscan\r\n"}, None, 3,
        ("failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}", [], [],
         ["stopscan", "pingscan"])),
    "every port of an address": (
        "every port", {"list -i": b"#list -i\r\n[1] 192.168.1.20\r\n",
                       "portscan -a -t 1": quiet(b"portscan -a -t 1", SELECTED)},
        b"192.168.1.20: 22\r\n" + LAST_LINE, None,
        ("done", "", [radio_net.PORTS_TAIL.format(seconds="1 min 0 s")], ["192.168.1.20"],
         ["stopscan", "list -i", "portscan -a -t 1", "stopscan"])),
    **{f"names in the air, seed {seed}": (
        "ping", {"pingscan": SWEPT}, names_in_the_air(seed), 3,
        ("done", "", [NOT_CONFIRMED, radio_net.SWEEP_END.format(seconds="3 s")],
         ["192.168.1.20", "192.168.1.77"], ["stopscan", "pingscan", "stopscan"]))
       for seed in (52, 68)},
}


@pytest.mark.parametrize("case", ORDINARY)
def test_an_ordinary_scan_ends_as_it_did_before_the_quiet_wait(monkeypatch, case):
    kind, answers, during, seconds, before = ORDINARY[case]
    board = Board(monkeypatch)
    board.answers.update(answers)

    ran = Job(board, ASKED[kind], seconds=seconds, at={2: during} if during else None)

    assert (*ran.ended, hosts_of(ran), board.written) == before


def test_a_board_that_stops_at_once_gets_its_scan_after_one_quiet_wait(monkeypatch):
    board = StillPrinting(monkeypatch, stops_at=0.0)
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5, clock=board.clock)

    # The clock moves 0.05 s at each look, and the wait for the stop line looks twice at each
    # of the three lines the board prints.
    assert radio_net.QUIET_S <= board.written_at("pingscan") < radio_net.QUIET_S + 0.35
    assert ran.ended == ("done", "", [radio_net.SWEEP_END.format(seconds="5 s")])


# The line ends the board prints after its stop line, at times on a clock that moves a quarter of
# a second at each look. The stop line is read at 2.0 s, so the quiet is watched until 4.0 s. A
# line end at 2.75 s is heard at the next look, and one at 3.0 s at the look after.
# The times of the last bytes after the stop line, and when the scan's command is written then, or
# None. The wait for the quiet runs out at the look at 4.25 s.
LAST_BYTES = {"its quiet is complete before the wait runs out": ((2.75,), 4.0),
              "its quiet is complete at the look the wait runs out": ((2.25, 2.75), 4.25),
              "its quiet would end after the wait": ((2.75, 3.0), None)}


@pytest.mark.parametrize("last", LAST_BYTES.values(), ids=LAST_BYTES.keys())
def test_the_quiet_is_watched_for_its_own_time_from_the_stop_line(monkeypatch, last):
    times, written_at = last
    board = StillPrinting(monkeypatch, then=FORGED_STOP, rows=[(at, b"\r\n") for at in times],
                          step=0.25)
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5, clock=board.clock)

    if written_at is not None:
        assert board.written_at("pingscan") == written_at
    else:
        assert ran.ended == ("failed", radio_net.NOT_QUIET, [])
        assert board.sent == ["stopscan"]


# The lines a name writes in the rows after its stop line: hosts, ports, the echo and start of a
# scan, the echo and rows of the list, a stop, a prompt. The board's own hosts are 192.168.1.20.
AIR = (b"192.168.1.77", b"192.168.1.78: 22", b"192.168.1.20: 22", b"#pingscan", PING,
       b"> #pingscan", b"#list -i", b"[0] 192.168.1.20", b"[2] 192.168.1.20", b"#stopscan",
       STOP_LINE, b"Tracker")


def a_survey(monkeypatch, seed: int, end: bytes, stops: bool) -> StillPrinting:
    """Rows a survey prints, a row every 0.05 to 0.5 s. Plain names come first, then the name's
    stop line within the parser's eight lines of the echo and its first second, then names that
    write lines of *AIR*. When the board *stops*, its own stop line comes up to half a second
    after the name's, well within the time a board is given to say that it stopped. Otherwise the
    rows go on past the wait."""
    pick = random.Random(seed)
    at, rows = 0.0, []
    forged_at = pick.randint(0, 2)
    for number in range(30):
        at += pick.uniform(0.05, 0.3 if number <= forged_at else 0.5)
        if number < forged_at:
            name = b"Phone"
        elif number == forged_at:
            name = end + STOP_LINE + end
        else:
            name = end.join(pick.sample(AIR, pick.randint(1, 4))) + end
        rows.append((at, row(name)))
    stops_at = rows[forged_at][0] + pick.uniform(0.05, 0.5) if stops else None
    assert stops_at is None or stops_at < STOP_WITHIN_S - 0.5
    return StillPrinting(monkeypatch, rows=rows, stops_at=stops_at)


@pytest.mark.parametrize("stops", [True, False], ids=["the board stops", "it never stops"])
@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("seed", [5, 17, 29])
@pytest.mark.parametrize("plan", [NetScan("ping"), ADDRESS], ids=["ping", "every port"])
def test_no_line_a_survey_printed_before_the_board_was_quiet_is_read_as_the_scan_s(
        monkeypatch, plan, seed, end, stops):
    board = a_survey(monkeypatch, seed, end, stops)
    board.answers["pingscan"] = quiet(b"pingscan", PING) + b"192.168.1.20\r\n"
    board.answers["list -i"] = b"#list -i\r\n[0] 192.168.1.33\r\n[1] 192.168.1.20\r\n"
    board.answers["portscan -a -t 1"] = quiet(b"portscan -a -t 1", SELECTED)
    heard = starts_heard(board)

    ran = Job(board, plan, seconds=5, looks=None if plan.kind == "ping" else 3,
              clock=board.clock)

    if not stops:
        assert ran.ended == ("failed", radio_net.NOT_QUIET, [])
        assert board.written == ["stopscan"]
        return
    first = "pingscan" if plan.kind == "ping" else "list -i"
    assert board.written_at(first) - board.last_printed >= radio_net.QUIET_S
    assert heard == [{"scan": "ping"} if plan.kind == "ping"
                     else {"scan": "ports", "address": "192.168.1.20"}], "the board's own echo"
    if plan.kind == "ping":
        assert board.sent == ["stopscan", "pingscan", "stopscan"]
        assert ran.ended[:2] == ("done", "") and hosts_of(ran) == ["192.168.1.20"]
    else:
        assert board.sent == ["stopscan", "list -i", "portscan -a -t 1", "stopscan"]
        assert ran.ended[:2] == ("cancelled", radio_net.PORTS_NOT_REACHED)
        assert hosts_of(ran) == []


CHOSEN, BOARD_HAS = "192.168.1.20", [listed(0, "192.168.1.7"), listed(1, "192.168.1.20")]
BOARD_HAS_NOT = [listed(0, "192.168.1.7"), listed(1, "192.168.1.33")]
# Each row a device in range can make the board print: the board's list it is printed with, the
# row, and the number the scan is sent with then, or None when the list is not acted on.
FORGED_ROWS = {
    "the board's number for another address": (BOARD_HAS, listed(1, "192.168.1.33"), None),
    "a number the board does not have, for another address": (BOARD_HAS,
                                                              listed(9, "192.168.1.99"), 1),
    "the chosen address under a number the board does not have": (BOARD_HAS,
                                                                  listed(9, CHOSEN), None),
    "the chosen address under the board's own number for it": (BOARD_HAS, listed(1, CHOSEN), None),
    "the chosen address, which the board does not have, under its number for another address": (
        BOARD_HAS_NOT, listed(1, CHOSEN), None),
    # With no matching board row the forged row stands alone. The board ignores an unknown
    # number (CommandLine.cpp:1627-1637).
    "the chosen address, which the board does not have, under a number it does not have": (
        BOARD_HAS_NOT, listed(9, CHOSEN), 9),
}
WHERE = {"before the board's rows": 0, "among them": 1, "after them": 2}


@pytest.mark.parametrize("where", WHERE.values(), ids=WHERE.keys())
@pytest.mark.parametrize("case", FORGED_ROWS)
def test_a_list_with_a_row_from_the_air_is_acted_on_only_when_a_board_can_have_printed_it(
        case, where):
    own, forged, number = FORGED_ROWS[case]
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), *own[:where], forged, *own[where:]]
    boards.answers[f"portscan -a -t {number}"] = net_started(
        f"portscan -a -t {number}", "ports", address=CHOSEN)

    ran = fake.Job(boards, ADDRESS, stop_after=0)

    sent = [command for _port, command in boards.sent]
    if number is None:
        assert sent == ["stopscan", "list -i"]
        assert (ran.result.state, ran.result.message) == (
            "failed", f"{radio_net.LIST_IN_DOUBT.format(address=CHOSEN)} {radio_net.STOP_WAS_SENT}")
    else:
        assert sent[:3] == ["stopscan", "list -i", f"portscan -a -t {number}"]


# How the parser gives a row of the board's list once a name's echo of list -i came first: a
# plain line, and one behind the board's prompt.
PLAIN_ROWS = {"a plain line": ("info", "[1] 192.168.1.33"),
              "behind the prompt": ("status", "> [1] 192.168.1.33")}


@pytest.mark.parametrize("plain", PLAIN_ROWS.values(), ids=PLAIN_ROWS.keys())
def test_the_board_s_own_rows_behind_a_name_s_echo_of_the_list_are_rows_all_the_same(plain):
    kind, line = plain
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), listed(1, CHOSEN), echo("list -i"),
                                 (kind, {"message": "[1] 192.168.1.33"}, line)]

    ran = fake.Job(boards, ADDRESS, stop_after=0)

    assert [command for _port, command in boards.sent] == ["stopscan", "list -i"]
    assert ran.result.message.startswith(radio_net.LIST_IN_DOUBT.format(address=CHOSEN))


# A name the board prints as it hears it can hold the form of a row inside other text. The board
# has no 192.168.1.20 and no number 3.
HOLDS_A_ROW = {"a plain line": ("info", "Probe [3] 192.168.1.20"),
               "behind the prompt": ("status", "[3] 192.168.1.20 Probe")}


@pytest.mark.parametrize("line", HOLDS_A_ROW.values(), ids=HOLDS_A_ROW.keys())
def test_a_line_that_holds_the_form_of_a_row_among_other_text_is_no_row(line):
    kind, message = line
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), listed(0, "192.168.1.7"),
                                 (kind, {"message": message}, message)]
    boards.answers["portscan -a -t 3"] = net_started("portscan -a -t 3", "ports", address=CHOSEN)

    ran = fake.Job(boards, ADDRESS, stop_after=0)

    assert [command for _port, command in boards.sent] == ["stopscan", "list -i"]
    assert ran.result.message.startswith(radio_net.NOT_LISTED.format(address=CHOSEN))


def test_the_board_s_own_list_is_acted_on_once_its_port_has_been_quiet_after_its_rows():
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), *BOARD_HAS]
    boards.answers["portscan -a -t 1"] = net_started("portscan -a -t 1", "ports", address=CHOSEN)
    clock = Clock(step=0.01)
    written_at = []
    send = boards.send

    def timed(port: str, command: str) -> None:
        written_at.append((command, clock.now))
        send(port, command)

    boards.send = timed

    fake.Job(boards, ADDRESS, stop_after=0, clock=clock)

    (listed_at, sent_at) = [at for command, at in written_at if command != "stopscan"]
    # The clock moves 0.01 s at each look, and each of the three lines costs two looks. The board
    # prints its list in one loop, so half a second of quiet is the end of it, well within the
    # list's time.
    assert 0.5 <= sent_at - listed_at < 0.6
    assert radio_net.LIST_IN_DOUBT == (
        "The board's list of addresses named {address} or its number twice. A board lists each "
        "address once, under a number of its own, and a device in range can make the board print "
        "a line that reads as a row of the list. So the scan was not sent. Send list -i from the "
        "Console to see the list.")


class PrintingAfterTheList(Clock):
    """A clock at each look of which, once ``list -i`` was written, the board's port reads a byte
    that makes no line, and *row_after* seconds after it the board prints *row*."""

    def __init__(self, boards: FakeBoards, row_after: float, row: tuple) -> None:
        super().__init__(step=0.05)
        self.boards, self.row_after, self.row = boards, row_after, row
        self.listed_at: float | None = None

    def __call__(self) -> float:
        now = super().__call__()
        if self.listed_at is None and ("SIM7", "list -i") in self.boards.sent:
            self.listed_at = now
        if self.listed_at is not None:
            self.boards.reads["SIM7"] += 1
            if self.row is not None and now - self.listed_at >= self.row_after:
                row, self.row = self.row, None
                self.boards.hear("SIM7", *row)
        return now


@pytest.mark.parametrize("row_after", [1.0, 3.0], ids=["within the list's time", "after it"])
def test_a_list_whose_port_never_went_quiet_is_read_until_its_time_is_up(row_after):
    # The board's rows come at once behind the list's echo, and its port then reads bytes that
    # make no line for as long as the test runs. A row from the air that reads as the list's comes
    # while the list is read, or after the scan's command went.
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), *BOARD_HAS]
    boards.answers["portscan -a -t 1"] = net_started("portscan -a -t 1", "ports", address=CHOSEN)
    clock = PrintingAfterTheList(boards, row_after, listed(9, CHOSEN))

    ran = fake.Job(boards, ADDRESS, stop_after=0, clock=clock)

    sent = [command for _port, command in boards.sent]
    if row_after < radio_net.LIST_WITHIN_S:
        assert sent == ["stopscan", "list -i"]
        assert ran.result.message.startswith(radio_net.LIST_IN_DOUBT.format(address=CHOSEN))
    else:
        assert sent[:3] == ["stopscan", "list -i", "portscan -a -t 1"]


def test_the_guide_says_a_scan_of_the_joined_network_begins_with_stopscan():
    guide = " ".join((Path(__file__).resolve().parents[1] / "docs" / "RECON.md").read_text(
        encoding="utf-8").split())

    assert ("Each of these scans begins with `stopscan`, and its own command goes only once Cyber "
            "Controller has read a line from the board that says it stopped and then no byte from "
            "the board for a second. That ends a survey the board is running, such as one started "
            "from the Console, also when the board has joined no network and the scan then does "
            "not start. What else `stopscan` ends on a board has not been checked on "
            "hardware.") in guide
    assert ("- **\"This app sent stopscan and read no line from the board that says it "
            "stopped.\"** The board may be busy. Send `stopscan` from the Console and try again. "
            "The Console also sends the scan's own command.") in guide
    assert ("- **\"This app sent stopscan and read a line from the board that says it stopped, and "
            "then bytes kept coming from it.\"** The board went on printing after that line, for "
            "two seconds with no pause of one. Send `stopscan` from the Console, wait until the "
            "board is quiet and try again.") in guide
    assert ("- **\"The board's list of addresses named 192.168.1.20 or its number twice.\"** No "
            "board lists an address twice, and a device in range can make the board print a line "
            "that reads as a row of its list. Send `list -i` from the Console to see the list, and "
            "start the scan again.") in guide
    # The guide quotes the start of what the scan says.
    assert radio_net.NOT_STOPPED.startswith(
        "This app sent stopscan and read no line from the board that says it stopped")
    assert radio_net.NOT_QUIET.startswith(
        "This app sent stopscan and read a line from the board that says it stopped, and then "
        "bytes kept coming from it")
    assert radio_net.LIST_IN_DOUBT.format(address="192.168.1.20").startswith(
        "The board's list of addresses named 192.168.1.20 or its number twice.")


def test_the_guide_says_once_where_a_joined_scan_s_rows_come_from_and_what_the_app_can_do():
    text = (Path(__file__).resolve().parents[1] / "docs" / "RECON.md").read_text(encoding="utf-8")
    guide = " ".join(text.split())
    limit = ("- **The rows of a scan of the joined network are what the board's port printed.** "
             "This firmware prints the names it hears from the air as they are, so a device in "
             "range can print a line that reads as a row. Cyber Controller reads a scan's rows "
             "only once it has read a line that says the board stopped and then no byte from the "
             "board for a second. For every port of one address it reads the board's whole list "
             "first, and it sends nothing when the list names the address or its number twice. "
             "A second of silence does not prove who wrote the stop line: a device in range whose "
             "name holds that line, heard by a board that then prints nothing for a second, gets "
             "Cyber Controller to send the scan's command while the board still runs what it was "
             "running. Only the firmware could mark the lines it prints itself, and that is "
             "outside this app.")

    assert guide.count(limit) == 1
    assert guide.index(limit) < guide.index("## Results"), "said where a board's result is read"


def test_the_guide_names_every_way_a_scan_ends_interrupted():
    guide = " ".join((Path(__file__).resolve().parents[1] / "docs" / "RECON.md").read_text(
        encoding="utf-8").split())

    assert ("A scan ends as **Done**, **Cancelled**, **Failed** with the reason, or "
            "**Interrupted** when Cyber Controller was closed or the board was unplugged while it "
            "ran, when Nmap's output ended early, when another scan was started on the board from "
            "outside this one, or when this app did not send the `stopscan` that ends a scan of "
            "the joined network: it held it back because the start line came after other lines, "
            "or the app could not send it. An interrupted scan keeps what it had found.") in guide
