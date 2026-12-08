"""The app waits for the board to stop before starting another scan. Otherwise names printed by a
survey could be mistaken for replies to the new command. The stop message follows
CommandLine.cpp:374-392 in v1.20.0.

Simulated bytes pass through the serial reader, ingestor and Marauder parser without opening a
port.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core.recon import radio_net
from src.core.recon.radio import BoardInfo, RadioRefused
from src.core.recon.radio_net import NetScan
from tests import test_recon_radio_net as fake
from tests.recon_fakes import Clock, FakeBoards, echo, listed, net_started, port_progress
from tests.test_recon_a_joined_scan_through_the_reader import (
    ADDRESS,
    ENDS,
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
    assert ran.ended == ("failed", radio_net.NOT_QUIET, [])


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


def test_a_scan_that_fails_after_the_stop_in_front_says_the_stop_was_sent():
    boards = FakeBoards()
    boards.answers["pingscan"] = [echo("pingscan")]

    ran = fake.Job(boards, fake.PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}")
    assert radio_net.STOP_WAS_SENT == ("This app sent stopscan before the scan, so anything else "
                                       "the board was running has ended.")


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


def test_the_guide_says_a_scan_of_the_joined_network_begins_with_stopscan():
    guide = " ".join((Path(__file__).resolve().parents[1] / "docs" / "RECON.md").read_text(
        encoding="utf-8").split())

    assert ("Each of these scans begins with `stopscan`, and its own command goes only once the "
            "board has said that it stopped. That ends whatever else the board was doing, such as "
            "a survey started from the Console, also when the board has joined no network and the "
            "scan then does not start.") in guide
    assert ("- **\"The board did not say that it stopped.\"** The board may be busy. Send "
            "`stopscan` from the Console and try again. The Console also sends the scan's own "
            "command.") in guide
