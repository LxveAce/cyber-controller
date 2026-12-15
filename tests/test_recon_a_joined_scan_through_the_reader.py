"""Marauder prints the command echo and scan start together (CommandLine.cpp:252-270, 1557-1660 in
v1.20.0). A nearby name can imitate both. If another line arrives before the echo, the parser
marks the start as uncertain but still reads results.

The serial reader, ingestor and parser operate on simulated bytes. No port opens.
"""
from __future__ import annotations

from pathlib import Path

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

    assert board.sent == ["stopscan", "pingscan"]
    assert ran.ended == ("interrupted", radio_net.SWEEP_LEFT.format(seconds="5 s"),
                         [radio_net.UNSURE_START])
    assert radio_net.UNSURE_START == (
        "The start line came after other lines the board printed once the command was sent, and "
        "a name from the air can write such lines. So this app did not send stopscan by itself: "
        "it would end whatever else the board runs. If the board is still scanning, send stopscan "
        "from the Console.")


def test_a_marked_arp_sweep_is_not_told_to_stop_when_the_firmware_s_waits_are_over(monkeypatch):
    board = Board(monkeypatch)
    board.answers["arpscan"] = row(b"A") + quiet(b"arpscan", ARP)

    ran = Job(board, NetScan("arp"))

    assert board.sent == ["stopscan", "arpscan"]
    assert ran.ended == ("interrupted", radio_net.SWEEP_LEFT.format(seconds="1 min 10 s"),
                         [radio_net.UNSURE_START])


def test_every_port_of_a_marked_start_is_not_told_to_stop_after_the_last_ports(monkeypatch):
    board = Board(monkeypatch)
    board.answers["list -i"] = LISTED
    board.answers["portscan -a -t 1"] = written_by_a_name(b"portscan -a -t 1", SELECTED)

    ran = Job(board, NetScan("ports", address="192.168.1.20"), at={2: LAST_LINE})

    assert board.sent == ["stopscan", "list -i", "portscan -a -t 1"]
    assert ran.ended == ("interrupted", radio_net.PORTS_LEFT_AT.format(port="65,000"), [
        radio_net.PORTS_TAIL.format(seconds="1 min 0 s"), radio_net.UNSURE_START])


def test_a_marked_start_on_another_address_fails_and_is_not_told_to_stop(monkeypatch):
    board = Board(monkeypatch)
    board.answers["list -i"] = LISTED
    board.answers["portscan -a -t 1"] = written_by_a_name(
        b"portscan -a -t 1", b"StartingSelected: 192.168.1.99. Stop with stopscan")

    ran = Job(board, NetScan("ports", address="192.168.1.20"))

    assert board.sent == ["stopscan", "list -i", "portscan -a -t 1"]
    assert ran.ended == ("failed", "The board started on 192.168.1.99, not on 192.168.1.20: its "
                         f"list changed in between. {radio_net.STOP_WAS_SENT}",
                         [radio_net.UNSURE_START])


def test_the_person_s_stop_still_stops_a_marked_scan(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = written_by_a_name(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), looks=3)

    assert board.sent == ["stopscan", "pingscan", "stopscan"]
    (warning,) = ran.result.warnings
    assert warning.startswith("The board does not say when a sweep is finished, so this app "
                              "cannot tell whether every address was reached. This sweep was "
                              "stopped after ")


def test_a_quiet_start_through_the_reader_is_stopped_when_its_time_is_up(monkeypatch):
    board = Board(monkeypatch)
    board.answers["pingscan"] = quiet(b"pingscan", PING)

    ran = Job(board, NetScan("ping"), seconds=5)

    assert board.sent == ["stopscan", "pingscan", "stopscan"]
    assert ran.ended == ("done", "", [radio_net.SWEEP_END.format(seconds="5 s")])


STOP_LINE = b"Stopping WiFi tran/recv"                                 # CommandLine.cpp:392
SWEEP, SSH = NetScan("ping"), NetScan("service", service="ssh")
ADDRESS = NetScan("ports", address="192.168.1.20")
# Where a name puts a line: in the text of its row, where the line is only part of the row's
# line, on a line of its own after the name's own text, and on lines of its own after an empty
# name. A line of more than one is written with the name's line end between them.
WRITTEN = ("in the name's text", "inside its row", "whole")
LOOKS = {"first": 1, "middle": 3, "last": 6}


def written(form: str, lines: tuple[bytes, ...], end: bytes) -> bytes:
    if form == "in the name's text":
        return b" ".join(lines) + end
    text = end.join(lines) + end
    return {"inside its row": b"Tracker" + end + text, "whole": end + text}[form]


def scanning(board: Board, plan: NetScan) -> None:
    """A joined board that starts *plan* at once and prints its lease."""
    if plan.kind == "ports":
        board.answers["list -i"] = LISTED
        board.answers["portscan -a -t 1"] = quiet(b"portscan -a -t 1", SELECTED)
    else:
        board.answers[plan.command] = quiet(plan.command.encode(), STARTS[plan.command][0])


def hosts(ran: Job) -> list:
    return [(host.key, [port.port for port in host.ports]) for host in ran.result.hosts]


# Each line the scan reads while it runs: the scan, what of the result shows the line, and what
# that is when the line stands whole and when it is only part of a name's row. The person stops
# the scan at its seventh look.
DURING = {
    "a bare address": ((b"192.168.1.77",), SWEEP, hosts, [("192.168.1.77", [])], []),
    "an address and a port": ((b"192.168.1.77: 22",), SSH, hosts, [("192.168.1.77", [22])], []),
    "the progress line for port 65,000": (
        (b"Checking IP: 192.168.1.20 Port: 65000",), ADDRESS, lambda ran: ran.result.message,
        "Stopped at port 65,000 of 65,535.", "Stopped before the board said how far it was."),
    "the board's netmask": ((b"Netmask: 255.255.0.0",), SWEEP, lambda ran: ran.result.targets,
                            ["192.168.0.0/16"], ["192.168.1.0/24"]),
    "the board's address": ((b"IP address: 10.0.0.5",), SWEEP, lambda ran: ran.result.targets,
                            ["10.0.0.0/24"], ["192.168.1.0/24"]),
    "the board's gateway": ((b"Gateway: 10.0.0.1",), SWEEP, lambda ran: ran.result.targets,
                            ["192.168.1.0/24"], ["192.168.1.0/24"]),
    "the board's hardware address": ((b"MAC: 02:00:00:99:99:99",), SWEEP,
                                     lambda ran: ran.result.targets, ["192.168.1.0/24"],
                                     ["192.168.1.0/24"]),
    "the echo and start of another scan": ((b"#arpscan", ARP), SWEEP, lambda ran: ran.ended[:2],
                                           ("done", ""), ("done", "")),
    "the echo of stopscan and the stop line": ((b"#stopscan", STOP_LINE), SWEEP,
                                               lambda ran: ran.ended[:2], ("done", ""),
                                               ("done", "")),
}


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
@pytest.mark.parametrize("look", LOOKS.values(), ids=LOOKS.keys())
@pytest.mark.parametrize("form", WRITTEN)
@pytest.mark.parametrize("line", DURING)
def test_what_a_name_that_writes_a_line_of_a_running_scan_does(
        monkeypatch, line, form, look, screen, end):
    # Only a line of its own is read as the board's. A host, an open port, the progress and the
    # board's lease are taken from it as they are from the board. An echo answers no command the
    # app wrote, so the start and the stop behind it are no start and no stop.
    lines, plan, shown, as_a_line, as_text = DURING[line]
    board = Board(monkeypatch)
    scanning(board, plan)

    ran = Job(board, plan, at={look: row(written(form, lines, end), screen=screen)}, looks=6)

    assert ran.asked == ran.looks + 1, "the scan ended before the person stopped it"
    assert shown(ran) == (as_text if form == "in the name's text" else as_a_line)
    assert board.sent[-1] == "stopscan" and board.written == board.sent


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
@pytest.mark.parametrize("form", WRITTEN)
def test_a_list_row_a_name_writes_before_the_board_s_own_list_sends_no_scan(
        monkeypatch, form, screen, end):
    # The board has another address under the number 1. A name writes the echo of list -i and a
    # row before the board's own list. The list then names the number 1 twice, which no board
    # prints, and the scan is not sent.
    board = Board(monkeypatch)
    name = written(form, (b"#list -i", b"[1] 192.168.1.20"), end)
    board.answers["list -i"] = row(name, screen=screen) + (
        b"#list -i\r\n[0] 192.168.1.7\r\n[1] 192.168.1.33\r\n")
    board.answers["portscan -a -t 1"] = quiet(
        b"portscan -a -t 1", b"StartingSelected: 192.168.1.33. Stop with stopscan")

    # Each line of the list costs two looks at the clock, and the list is read for 2 s at most.
    ran = Job(board, ADDRESS, looks=6, clock=Clock(step=0.05))

    if form == "in the name's text":
        assert board.sent == ["stopscan", "list -i"]
        assert ran.ended[:2] == ("failed", radio_net.NOT_LISTED.format(
            address="192.168.1.20") + f" {radio_net.STOP_WAS_SENT}")
    else:
        assert board.sent == ["stopscan", "list -i"]
        assert ran.ended[:2] == ("failed", radio_net.LIST_IN_DOUBT.format(
            address="192.168.1.20") + f" {radio_net.STOP_WAS_SENT}")


@pytest.mark.parametrize("form", ["whole", "inside its row"])
def test_a_name_can_still_replace_a_scan_after_a_console_command_the_board_never_took(
        monkeypatch, form):
    # A person sent arpscan from the Console and the board did not take it. A name then writes
    # its echo and start line. Nothing in those lines tells them from the board's. The scan ends
    # and sends no stop of its own: the other scan is somebody else's.
    board = Board(monkeypatch)
    scanning(board, SWEEP)
    name = forged(form, b"arpscan", ARP, b"\n")

    ran = Job(board, SWEEP, at={3: lambda: board.console("arpscan", answer=row(name))})

    assert board.sent == ["stopscan", "pingscan"]
    assert board.written == ["stopscan", "pingscan", "arpscan"]
    assert ran.ended[:2] == ("interrupted", radio_net.REPLACED)


@pytest.mark.parametrize("form", ["whole", "inside its row"])
def test_a_name_can_still_end_a_scan_after_a_console_stopscan_the_board_never_took(
        monkeypatch, form):
    board = Board(monkeypatch)
    scanning(board, SWEEP)
    name = forged(form, b"stopscan", STOP_LINE, b"\n")

    ran = Job(board, SWEEP, at={3: lambda: board.console("stopscan", answer=row(name))})

    assert board.sent == ["stopscan", "pingscan"]
    assert board.written == ["stopscan", "pingscan", "stopscan"]
    assert ran.ended[:2] == ("done", radio_net.STOPPED_OUTSIDE)


def test_a_quiet_start_after_an_echo_cut_off_a_row_is_given_as_before(monkeypatch):
    board = Board(monkeypatch)
    heard = starts_heard(board)
    board.console("pingscan", answer=before_the_echo(
        "first", forged("at the end of the row", b"pingscan", PING, b"\n"), False, b"pingscan"))

    board.console("pingscan", answer=quiet(b"pingscan", PING))

    assert heard == [{"scan": "ping", "after_other_lines": True}, {"scan": "ping"}]


def test_a_board_on_another_address_that_the_app_stopped_says_so():
    assert radio_net.OTHER_ADDRESS.format(found="192.168.1.99", address="192.168.1.20") == (
        "The board started on 192.168.1.99, not on 192.168.1.20: its list changed in between. "
        "The scan was stopped.")


def test_the_guide_says_when_the_app_leaves_the_stop_to_the_person():
    guide = " ".join((Path(__file__).resolve().parents[1] / "docs" / "RECON.md").read_text(
        encoding="utf-8").split())

    assert ("so Cyber Controller stops it by itself, unless the board printed other lines "
            "before its start line.") in guide
    assert ("- **Interrupted, and this app did not send stopscan by itself.** The board printed "
            "other lines between the scan's command and its start line, though it had said that "
            "it stopped, and a nearby device's name can write such lines. The scan's progress "
            "says so while it runs. Stop it there, or send `stopscan` from the Console when you "
            "are done.") in guide
    assert ("| Knowing when a scan is finished | Yes | Yes | No. An ARP sweep is stopped by its "
            "timing, and every port of one address a while after the board's line for port "
            "65,000 |") in guide
