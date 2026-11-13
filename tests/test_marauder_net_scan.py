"""The Marauder parser reads what a board prints while it scans the network it has joined, and
only in its place: behind the start line that answers a command the host really sent."""
from __future__ import annotations

import pytest

from src.protocols.marauder import MarauderProtocol

# CommandLine.cpp:252-255 prints "Starting", the scan's name, ". Stop with " and stopscan.
PING_CLI = "StartingPing Scan. Stop with stopscan"                    # :1560
ARP_CLI = "StartingARP Scan. Stop with stopscan"                      # :1566
SERVICE_CLI = "Startingport scan. Stop with stopscan"                 # :1658
PORTS_CLI = "StartingSelected: 192.168.1.20. Stop with stopscan"      # :1630-1631
PING_BANNER = "Starting Ping Scan with..."                            # WiFiScan.cpp:3911
ARP_BANNER = "Starting ARP Scan with..."                              # WiFiScan.cpp:3913
PORT_BANNER = "Starting Port Scan with..."                            # WiFiScan.cpp:3997
SELF = ["IP address: 192.168.1.50", "Gateway: 192.168.1.1", "Netmask: 255.255.255.0",
        "MAC: 02:00:00:11:22:33"]                                      # WiFiScan.cpp:2372-2379
STOP_LINE = "Stopping WiFi tran/recv"                                 # CommandLine.cpp:392
SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"
BEACON_START = "StartingBeacon sniff. Stop with stopscan"             # CommandLine.cpp:252-255
BLUETOOTH_START = "StartingBluetooth scan. Stop with stopscan"        # :252-255, 1391


def answers(parser, command, *printed):
    """The host sends *command* and the board prints *printed*."""
    parser.note_command(command)
    return [parser.parse_line(line) for line in printed]


def seen(events):
    return [(event.event_type, event.data) for event in events if event is not None]


def scanning(command="pingscan", cli=PING_CLI, banner=PING_BANNER) -> MarauderProtocol:
    """A parser that has seen the board start a scan of its network."""
    parser = MarauderProtocol()
    answers(parser, command, "#" + command, cli, banner, *SELF)
    return parser


# -- the start ------------------------------------------------------------------------------------

@pytest.mark.parametrize("command, cli, data", [
    ("pingscan", PING_CLI, {"scan": "ping"}),
    ("arpscan", ARP_CLI, {"scan": "arp"}),
    ("arpscan -f", ARP_CLI, {"scan": "arp"}),
    ("portscan -s ssh", SERVICE_CLI, {"scan": "service", "service": "ssh", "port": 22}),
    ("portscan -s HTTPS", SERVICE_CLI, {"scan": "service", "service": "https", "port": 443}),
    ("portscan -s rdp", SERVICE_CLI, {"scan": "service", "service": "rdp", "port": 3389}),
    ("portscan -a -t 3", PORTS_CLI, {"scan": "ports", "address": "192.168.1.20"}),
])
def test_a_scan_the_board_started_is_said_to_have_started(command, cli, data):
    echo, start = answers(MarauderProtocol(), command, "#" + command, cli)

    assert echo.event_type == "info"
    assert (start.event_type, start.data, start.raw) == ("net_scan_started", data, cli)


def test_every_service_the_firmware_knows_has_its_port():
    # WiFiScan.cpp:11744-11757
    ports = {}
    for service in ("ssh", "telnet", "smtp", "dns", "http", "https", "rdp"):
        _echo, start = answers(MarauderProtocol(), f"portscan -s {service}",
                               f"#portscan -s {service}", SERVICE_CLI)
        ports[service] = start.data["port"]

    assert ports == {"ssh": 22, "telnet": 23, "smtp": 25, "dns": 53, "http": 80, "https": 443,
                     "rdp": 3389}


def test_the_start_line_behind_a_prompt_is_read_the_same():
    _echo, start = answers(MarauderProtocol(), "pingscan", "> #pingscan", "> " + PING_CLI)

    assert start.event_type == "net_scan_started" and start.raw == "> " + PING_CLI


def test_a_board_that_only_echoes_the_command_started_nothing():
    # A board that has joined no network echoes the command and prints nothing more
    # (CommandLine.cpp:1557).
    events = answers(MarauderProtocol(), "pingscan", "#pingscan", "192.168.1.7")

    assert seen(events) == [("info", {"message": "#pingscan"}),
                            ("info", {"message": "192.168.1.7"})]


@pytest.mark.parametrize("lines", [
    [PING_CLI],
    ["#pingscan", PING_CLI],
], ids=["the line alone", "an echo of a command the host did not send"])
def test_the_line_without_a_command_of_the_host_s_in_front_of_it_starts_nothing(lines):
    parser = MarauderProtocol()

    events = [parser.parse_line(line) for line in lines]

    assert "net_scan_started" not in [event.event_type for event in events]
    assert parser.parse_line("192.168.1.7").event_type == "info"


@pytest.mark.parametrize("command, cli", [
    ("pingscan", ARP_CLI), ("arpscan", PING_CLI), ("pingscan", SERVICE_CLI),
    ("portscan -s ssh", PING_CLI), ("portscan -s ssh", PORTS_CLI),
    ("portscan -a -t 3", SERVICE_CLI), ("scanall", PING_CLI), ("stopscan", PING_CLI),
    ("portscan -s gopher", SERVICE_CLI), ("portscan", SERVICE_CLI),
    ("portscan -a -t 3", "StartingSelected: 999.168.1.20. Stop with stopscan"),
    ("portscan -a -t 3", "StartingSelected: router. Stop with stopscan"),
])
def test_a_start_line_that_does_not_answer_the_command_starts_nothing(command, cli):
    parser = MarauderProtocol()

    events = answers(parser, command, "#" + command, cli, "192.168.1.7")

    assert [kind for kind, _data in seen(events)] == ["info", "info", "info"]


def test_a_line_between_the_echo_and_the_start_line_breaks_the_pair():
    events = answers(MarauderProtocol(), "pingscan", "#pingscan", "192.168.1.9", PING_CLI,
                     "192.168.1.7")

    assert "net_scan_started" not in [kind for kind, _data in seen(events)]
    assert "net_host_up" not in [kind for kind, _data in seen(events)]


# -- the board's own network ----------------------------------------------------------------------

def test_the_board_s_own_address_gateway_mask_and_hardware_address_are_its_own():
    parser = MarauderProtocol()

    events = answers(parser, "pingscan", "#pingscan", PING_CLI, PING_BANNER, *SELF)

    assert seen(events)[2:] == [
        ("info", {"message": PING_BANNER}),
        ("net_self", {"ip": "192.168.1.50"}), ("net_self", {"gateway": "192.168.1.1"}),
        ("net_self", {"netmask": "255.255.255.0"}), ("net_self", {"mac": "02:00:00:11:22:33"})]


@pytest.mark.parametrize("line", ["IP address: 192.168.1.50", "Gateway: 192.168.1.1",
                                  "Netmask: 255.255.255.0", "MAC: 02:00:00:11:22:33"])
def test_such_a_line_outside_a_scan_of_the_network_is_plain_output(line):
    assert MarauderProtocol().parse_line(line).event_type == "info"


@pytest.mark.parametrize("line", ["IP address: 192.168.1", "IP address: 192.168.1.256",
                                  "Gateway: router", "Netmask: 24", "MAC: 02:00:00:11:22",
                                  "MAC: zz:00:00:11:22:33", "IP address:"])
def test_a_line_of_the_board_s_own_that_holds_no_address_is_plain_output(line):
    assert scanning().parse_line(line).event_type == "info"


# -- what answered --------------------------------------------------------------------------------

@pytest.mark.parametrize("command, cli, banner, by", [
    ("pingscan", PING_CLI, PING_BANNER, "ping"),
    ("arpscan", ARP_CLI, ARP_BANNER, "arp"),
    ("portscan -s ssh", SERVICE_CLI, PORT_BANNER, "arp"),
])
def test_a_bare_address_is_a_host_that_answered_and_says_how(command, cli, banner, by):
    parser = scanning(command, cli, banner)

    event = parser.parse_line("192.168.1.7")

    assert (event.event_type, event.data) == ("net_host_up", {"ip": "192.168.1.7", "by": by})


def test_an_address_behind_a_prompt_is_read_the_same():
    event = scanning().parse_line("> 192.168.1.7")

    assert (event.event_type, event.data) == ("net_host_up", {"ip": "192.168.1.7", "by": "ping"})


@pytest.mark.parametrize("line", ["192.168.1", "192.168.1.256", "192.168.1.7.1", "192.168.01.7 x",
                                  "host 192.168.1.7", "192.168.1.7 is up", "fe80::1", "1.2.3.4/24"])
def test_a_line_that_is_not_one_address_is_plain_output(line):
    assert scanning().parse_line(line).event_type == "info"


def test_a_bare_address_outside_a_scan_of_the_network_is_plain_output():
    parser = MarauderProtocol()

    assert parser.parse_line("192.168.1.7").event_type == "info"
    assert parser.parse_line("192.168.1.7: 22").event_type == "info"


def test_an_open_port_is_an_address_a_colon_and_a_port():
    parser = scanning("portscan -s ssh", SERVICE_CLI, PORT_BANNER)

    event = parser.parse_line("192.168.1.7: 22")

    assert (event.event_type, event.data) == ("net_port_open", {"ip": "192.168.1.7", "port": 22})


@pytest.mark.parametrize("line", ["192.168.1.7: 0", "192.168.1.7: 65536", "192.168.1.7: ssh",
                                  "192.168.1.7:22", "192.168.1.7: 22 open", "192.168.1.256: 22"])
def test_a_port_line_that_is_not_an_address_and_a_port_is_plain_output(line):
    parser = scanning("portscan -s ssh", SERVICE_CLI, PORT_BANNER)

    assert parser.parse_line(line).event_type == "info"


def test_progress_through_every_port_of_one_address_is_progress_and_no_result():
    parser = scanning("portscan -a -t 3", PORTS_CLI, PORT_BANNER)

    events = [parser.parse_line(line) for line in (
        "Checking IP: 192.168.1.20 Port: 1000", "192.168.1.20: 1022",
        "Checking IP: 192.168.1.20 Port: 65000")]

    assert seen(events) == [
        ("net_progress", {"ip": "192.168.1.20", "port": 1000}),
        ("net_port_open", {"ip": "192.168.1.20", "port": 1022}),
        ("net_progress", {"ip": "192.168.1.20", "port": 65000})]


def test_a_progress_line_outside_such_a_scan_is_plain_output():
    assert MarauderProtocol().parse_line(
        "Checking IP: 192.168.1.20 Port: 1000").event_type == "info"


@pytest.mark.parametrize("line", ["Checking IP: 192.168.1.20 Port: 0",
                                  "Checking IP: 192.168.1.20 Port: 65536",
                                  "Checking IP: 192.168.1.20 Port: 70000"])
def test_progress_at_a_port_that_is_none_is_plain_output(line):
    parser = scanning("portscan -a -t 3", PORTS_CLI, PORT_BANNER)

    assert parser.parse_line(line).event_type == "info"


# Each scan prints its own kind of line. One that belongs to another scan than the one the board
# runs did not come from that scan, whatever it looks like.
@pytest.mark.parametrize("command, cli, banner, line", [
    ("portscan -a -t 3", PORTS_CLI, PORT_BANNER, "192.168.1.7"),
    ("pingscan", PING_CLI, PING_BANNER, "192.168.1.7: 22"),
    ("arpscan", ARP_CLI, ARP_BANNER, "192.168.1.7: 22"),
    ("pingscan", PING_CLI, PING_BANNER, "Checking IP: 192.168.1.7 Port: 1000"),
    ("arpscan", ARP_CLI, ARP_BANNER, "Checking IP: 192.168.1.7 Port: 1000"),
    ("portscan -s ssh", SERVICE_CLI, PORT_BANNER, "Checking IP: 192.168.1.7 Port: 1000"),
])
def test_a_line_of_another_scan_than_the_one_that_runs_is_plain_output(command, cli, banner, line):
    assert scanning(command, cli, banner).parse_line(line).event_type == "info"


# -- the end --------------------------------------------------------------------------------------

def test_after_the_board_said_it_stopped_an_address_is_plain_output_again():
    parser = scanning()
    assert parser.parse_line("192.168.1.7").event_type == "net_host_up"

    stopped = answers(parser, "stopscan", "#stopscan", STOP_LINE)

    assert stopped[1].event_type == "scan_stopped"
    assert parser.parse_line("192.168.1.8").event_type == "info"


def test_a_stop_line_nobody_asked_for_does_not_end_the_scan():
    parser = scanning()

    assert parser.parse_line(STOP_LINE).event_type == "info"
    assert parser.parse_line("192.168.1.7").event_type == "net_host_up"


def test_a_command_that_is_no_stop_leaves_the_scan_running():
    # The firmware goes on scanning while it answers another command.
    parser = scanning()

    answers(parser, "list -i", "#list -i", "[0] 192.168.1.7")

    assert parser.parse_line("192.168.1.8").event_type == "net_host_up"


def test_a_list_row_is_not_a_host_that_answered():
    parser = scanning()

    _echo, row = answers(parser, "list -i", "#list -i", "[0] 192.168.1.7")

    assert row.event_type != "net_host_up"


# A sweep ends on the board with no line. The board takes another scan only when none runs, so
# the start of any other scan says that the sweep is over.
@pytest.mark.parametrize("command, printed", [
    ("reboot", ["#reboot"]),
    ("scanall", ["#scanall", SCANALL_START]),
    ("sniffbeacon", ["#sniffbeacon", BEACON_START]),
    ("sniffbt", ["#sniffbt", BLUETOOTH_START]),
    ("recon", ["#recon", "active"]),
])
def test_a_reboot_or_another_scan_ends_the_scan_of_the_network(command, printed):
    parser = scanning()

    answers(parser, command, *printed)

    assert parser.parse_line("192.168.1.7").event_type == "info"


def test_a_second_scan_of_the_network_starts_from_nothing():
    parser = scanning()

    _echo, start = answers(parser, "arpscan", "#arpscan", ARP_CLI)
    event = parser.parse_line("192.168.1.7")

    assert start.data == {"scan": "arp"} and event.data == {"ip": "192.168.1.7", "by": "arp"}


# -- the flags of portscan ------------------------------------------------------------------------

@pytest.mark.parametrize("command, cli, data", [
    # -t with -a is every port of one address, whatever else is there (CommandLine.cpp:1622-1633).
    ("portscan -a -t 3 -s ssh", PORTS_CLI, {"scan": "ports", "address": "192.168.1.20"}),
    ("portscan -t 3 -a", PORTS_CLI, {"scan": "ports", "address": "192.168.1.20"}),
    # Without -t, the first -s is read, wherever it stands (:1640-1660, argSearch at :130-140).
    ("portscan -s ssh -a", SERVICE_CLI, {"scan": "service", "service": "ssh", "port": 22}),
    ("portscan -a -s dns", SERVICE_CLI, {"scan": "service", "service": "dns", "port": 53}),
    ("portscan -s ssh -s http", SERVICE_CLI, {"scan": "service", "service": "ssh", "port": 22}),
    ("pingscan now", PING_CLI, {"scan": "ping"}),
])
def test_the_flags_of_portscan_are_read_as_the_firmware_reads_them(command, cli, data):
    _echo, start = answers(MarauderProtocol(), command, "#" + command, cli)

    assert (start.event_type, start.data) == ("net_scan_started", data)


@pytest.mark.parametrize("command, cli", [
    ("portscan -t 3", PORTS_CLI),              # no -a: the firmware starts nothing
    ("portscan -t 3 -s ssh", SERVICE_CLI),     # -t is there, so -s is not read
    ("portscan -s", SERVICE_CLI),              # no service behind the flag
    ("portscan ssh -s", SERVICE_CLI),
    ("portscan -a", PORTS_CLI),
])
def test_a_portscan_the_firmware_would_not_start_is_not_taken_for_started(command, cli):
    events = answers(MarauderProtocol(), command, "#" + command, cli, "192.168.1.7")

    assert [kind for kind, _data in seen(events)] == ["info", "info", "info"]


# -- the board's list of addresses ----------------------------------------------------------------

def test_the_rows_of_the_address_list_carry_the_number_the_board_gives_each():
    # CommandLine.cpp:1715-1718
    parser = MarauderProtocol()

    events = answers(parser, "list -i", "#list -i", "[0] 192.168.1.7", "[1] 192.168.1.20",
                     "> ")

    assert seen(events)[1:3] == [("net_list_row", {"index": 0, "ip": "192.168.1.7"}),
                                 ("net_list_row", {"index": 1, "ip": "192.168.1.20"})]


def test_a_row_behind_a_prompt_is_read_the_same():
    _echo, row = answers(MarauderProtocol(), "list -i", "> #list -i", "> [0] 192.168.1.7")

    assert (row.event_type, row.data) == ("net_list_row", {"index": 0, "ip": "192.168.1.7"})


@pytest.mark.parametrize("command", ["list -a", "list -c", "list -a -i", "list", "info -a 0"])
def test_such_a_row_behind_another_command_is_plain_output(command):
    _echo, row = answers(MarauderProtocol(), command, "#" + command, "[0] 192.168.1.7")

    assert row.event_type != "net_list_row"


def test_such_a_row_with_no_command_of_the_host_s_in_front_of_it_is_plain_output():
    parser = MarauderProtocol()

    assert parser.parse_line("[0] 192.168.1.7").event_type == "info"
    assert [parser.parse_line(line).event_type for line in ("#list -i", "[0] 192.168.1.7")] == [
        "info", "info"]


def test_the_list_is_over_at_the_first_line_that_is_no_row():
    parser = MarauderProtocol()

    events = answers(parser, "list -i", "#list -i", "[0] 192.168.1.7", "something else",
                     "[1] 192.168.1.20")

    assert [kind for kind, _data in seen(events)] == ["info", "net_list_row", "info", "info"]


@pytest.mark.parametrize("row", ["[0] 192.168.1.256", "[x] 192.168.1.7", "[0]192.168.1.7",
                                 "[0] 192.168.1.7 up", "[123456] 192.168.1.7"])
def test_a_row_that_is_not_a_number_and_an_address_is_no_row(row):
    _echo, event = answers(MarauderProtocol(), "list -i", "#list -i", row)

    assert event.event_type != "net_list_row"
