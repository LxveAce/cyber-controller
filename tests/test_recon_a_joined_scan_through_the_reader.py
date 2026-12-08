"""Marauder prints the command echo and scan start together (CommandLine.cpp:252-270, 1557-1660 in
v1.20.0). A nearby name can imitate both. If another line arrives before the echo, the parser
marks the start as uncertain but still reads results.

The serial reader, ingestor and parser operate on simulated bytes. No port opens.
"""
from __future__ import annotations

import pytest

from src.core.recon import radio_net
from src.core.recon.radio import BoardInfo
from src.core.recon.radio_net import NetScan
from tests.recon_fakes import Clock
from tests.test_recon_a_name_through_the_reader import PORT, Board, row

PING = b"StartingPing Scan. Stop with stopscan"                     # CommandLine.cpp:1560
ARP = b"StartingARP Scan. Stop with stopscan"                       # :1566
SERVICE = b"Startingport scan. Stop with stopscan"                  # :1658
SELECTED = b"StartingSelected: 192.168.1.20. Stop with stopscan"    # :1630-1631
# Each command the app sends for a scan of the joined network, its start line, and what the parser
# gives for that line.
STARTS = {
    "pingscan": (PING, {"scan": "ping"}),
    "arpscan": (ARP, {"scan": "arp"}),
    "portscan -s ssh": (SERVICE, {"scan": "service", "service": "ssh", "port": 22}),
    "portscan -a -t 1": (SELECTED, {"scan": "ports", "address": "192.168.1.20"}),
}
# The line ends a name can hold. The reader cuts at every run of them.
ENDS = {"LF": b"\n", "CRLF": b"\r\n", "CR": b"\r"}
# Where a name writes the echo and the start line: on lines of their own after an empty name,
# after a line of the name's own text, and the echo at the end of the row's own line, which the
# parser cuts off a row as the echo of a build with no screen.
FORMS = ("whole", "inside its row", "at the end of the row")
# Where the name's row comes among the rows the board prints before its own echo.
POSITIONS = ("first", "middle", "last")


def forged(form: str, command: bytes, start: bytes, end: bytes) -> bytes:
    """A name that writes the echo of *command* and the line *start*."""
    lines = b"#" + command + end + start + end
    return {"whole": end + lines, "inside its row": b"Tracker" + end + lines,
            "at the end of the row": b"x" + lines}[form]


def before_the_echo(position: str, name: bytes, screen: bool, command: bytes) -> bytes:
    """What the board prints after the app's note of *command*: rows, the name's among them, and
    then its own echo. It has joined no network, so it prints no start line of its own."""
    first, last = row(b"Early", screen=screen), row(b"Late", screen=screen)
    named = row(name, screen=screen)
    rows = {"first": named + last, "middle": first + named + last, "last": first + named}[position]
    return rows + b"#" + command + b"\r\n"


def starts_heard(board: Board) -> list[dict]:
    """The data of every start of a scan of the joined network the board's parser gives."""
    heard: list[dict] = []

    def on_event(event, port):
        if event.event_type == "net_scan_started":
            heard.append(dict(event.data))

    board.ingestor.add_event_observer(on_event)
    return heard


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
@pytest.mark.parametrize("position", POSITIONS)
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("command", STARTS)
def test_a_start_a_name_wrote_after_the_app_s_command_is_marked(
        monkeypatch, command, form, position, screen, end):
    board = Board(monkeypatch)
    heard = starts_heard(board)
    start, data = STARTS[command]
    name = forged(form, command.encode(), start, end)

    board.console(command, answer=before_the_echo(position, name, screen, command.encode()))

    assert heard == [{**data, "after_other_lines": True}]


@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
def test_the_board_s_own_start_behind_rows_it_was_printing_is_marked_too(monkeypatch, screen):
    # The board was printing a survey when the command went. Its own echo and start come behind
    # a row, and nothing tells them from a name's.
    board = Board(monkeypatch)
    heard = starts_heard(board)

    board.console("pingscan", answer=row(b"A", screen=screen) + b"#pingscan\r\n" + PING + b"\r\n")

    assert heard == [{"scan": "ping", "after_other_lines": True}]


@pytest.mark.parametrize("prompt", [b"", b"> "], ids=["no prompt", "the prompt in front"])
@pytest.mark.parametrize("command", STARTS)
def test_a_start_right_behind_the_echo_of_the_app_s_command_is_given_as_before(
        monkeypatch, command, prompt):
    board = Board(monkeypatch)
    heard = starts_heard(board)
    start, data = STARTS[command]

    board.console(command, answer=prompt + b"#" + command.encode() + b"\r\n" + start + b"\r\n")

    assert heard == [data]


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
@pytest.mark.parametrize("form", FORMS)
def test_a_start_a_name_wrote_after_the_board_s_own_echo_starts_nothing(
        monkeypatch, form, screen, end):
    # The board took the command and joined no network: its echo was the app's, and the name's
    # echo after it answers no command the app wrote.
    board = Board(monkeypatch)
    heard = starts_heard(board)

    board.console("pingscan", answer=b"#pingscan\r\n" + row(
        forged(form, b"pingscan", PING, end), screen=screen))

    assert heard == []


def test_a_name_can_still_write_a_start_when_the_command_is_noted_between_two_of_its_lines(
        monkeypatch):
    # A row split across the command boundary can still look like a genuine reply.
    board = Board(monkeypatch)
    heard = starts_heard(board)

    def noted_at_the_name(event, port):
        if event.event_type == "ble_observation" and event.data["label"] == "Tracker":
            board.ingestor.note_command_writing(PORT, "pingscan")

    board.ingestor.add_event_observer(noted_at_the_name)
    board.prints(row(b"Tracker\n#pingscan\n" + PING + b"\n"))

    assert heard == [{"scan": "ping"}]


# The board's own lease, printed behind its start line (WiFiScan.cpp:2372-2379).
LEASE = (b"IP address: 192.168.1.50\r\nGateway: 192.168.1.1\r\nNetmask: 255.255.255.0\r\n"
         b"MAC: 02:00:00:11:22:33\r\n")
# The board's list of addresses, as list -i prints it (CommandLine.cpp:1715-1718).
LISTED = b"#list -i\r\n[0] 192.168.1.7\r\n[1] 192.168.1.20\r\n"
LAST_LINE = b"Checking IP: 192.168.1.20 Port: 65000\r\n"          # WiFiScan.cpp:11785-11788


def quiet(command: bytes, start: bytes) -> bytes:
    """A joined board that was printing nothing when the command came."""
    return b"#" + command + b"\r\n" + start + b"\r\n" + LEASE


def written_by_a_name(command: bytes, start: bytes) -> bytes:
    """A board that has joined no network, printing names: one writes the echo and the start
    before the board's own echo."""
    return before_the_echo("first", forged("whole", command, start, b"\n"), True, command)


class Job:
    """One scan of the joined network through the reader. *at* maps a look the scan makes at its
    stop flag to what the board prints then (bytes) or does (a function). The person stops the
    scan at look *looks*, and with none nobody does."""

    def __init__(self, board: Board, plan: NetScan, seconds=None, at=None, looks=None,
                 clock=None) -> None:
        self.board, self.at, self.looks, self.asked = board, at or {}, looks, 0
        self.result = radio_net.run_net_scan(
            board, BoardInfo(PORT, "v1.20.0"), plan, seconds, on_host=lambda host: None,
            on_output=lambda line: None, on_progress=lambda told: None,
            should_cancel=self._cancel, clock=clock or Clock(step=0.25), poll_s=0)

    def _cancel(self) -> bool:
        self.asked += 1
        assert self.asked < 200_000, "the scan went on and did not end"
        what = self.at.get(self.asked)
        if callable(what):
            what()
        elif what is not None:
            self.board.prints(what)
        return self.looks is not None and self.asked > self.looks

    @property
    def ended(self) -> tuple:
        return self.result.state, self.result.message, self.result.warnings


def test_a_marked_sweep_whose_time_is_up_is_not_told_to_stop_by_the_app(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = written_by_a_name(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["pingscan"]
    assert ran.ended == ("done", "", [
        "The board does not say when a sweep is finished, so this app cannot tell whether every "
        "address was reached. This sweep ended after 5 s.", radio_net.UNSURE_START])
    assert radio_net.UNSURE_START == (
        "The start line came after other lines the board printed once the command was sent, and "
        "a name from the air can write such lines. So this app did not send stopscan by itself: "
        "it would end whatever else the board runs. If the board is still scanning, send stopscan "
        "from the Console.")


def test_a_marked_arp_sweep_is_not_told_to_stop_when_the_firmware_s_waits_are_over(monkeypatch):
    board = Board(monkeypatch)
    board.answers["arpscan"] = row(b"A") + quiet(b"arpscan", ARP)

    ran = Job(board, NetScan("arp"))

    assert board.sent == ["arpscan"]
    assert ran.ended == ("done", "", [
        "The board does not say when a sweep is finished. This one ended after 1 min 10 s: twice "
        "as long as the firmware's own waits take for 253 addresses, and 5 s more.",
        radio_net.UNSURE_START])


def test_every_port_of_a_marked_start_is_not_told_to_stop_after_the_last_ports(monkeypatch):
    board = Board(monkeypatch)
    board.answers["list -i"] = LISTED
    board.answers["portscan -a -t 1"] = written_by_a_name(b"portscan -a -t 1", SELECTED)

    ran = Job(board, NetScan("ports", address="192.168.1.20"), at={2: LAST_LINE})

    assert board.sent == ["list -i", "portscan -a -t 1"]
    assert ran.ended == ("done", "The board reported no open port of 192.168.1.20.", [
        radio_net.PORTS_TAIL.format(seconds="1 min 0 s"), radio_net.UNSURE_START])


def test_a_marked_start_on_another_address_fails_and_is_not_told_to_stop(monkeypatch):
    board = Board(monkeypatch)
    board.answers["list -i"] = LISTED
    board.answers["portscan -a -t 1"] = written_by_a_name(
        b"portscan -a -t 1", b"StartingSelected: 192.168.1.99. Stop with stopscan")

    ran = Job(board, NetScan("ports", address="192.168.1.20"))

    assert board.sent == ["list -i", "portscan -a -t 1"]
    assert ran.ended == ("failed", "The board started on 192.168.1.99, not on 192.168.1.20: its "
                         "list changed in between.", [radio_net.UNSURE_START])


def test_the_person_s_stop_still_stops_a_marked_scan(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = written_by_a_name(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), looks=3)

    assert board.sent == ["pingscan", "stopscan"]
    (warning,) = ran.result.warnings
    assert warning.startswith("The board does not say when a sweep is finished, so this app "
                              "cannot tell whether every address was reached. This sweep was "
                              "stopped after ")


def test_a_quiet_start_through_the_reader_is_stopped_when_its_time_is_up(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["pingscan", "stopscan"]
    assert ran.ended == ("done", "", [radio_net.SWEEP_END.format(seconds="5 s")])
