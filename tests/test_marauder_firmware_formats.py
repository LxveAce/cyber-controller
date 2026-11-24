"""The Marauder parser against lines built from the firmware's own print statements.

The table in ``tests/fixtures/marauder/v1_20_0_lines.json`` names, for each line, the firmware
source that prints it. The tests after the table are about what a line means in its place in
the stream: which lines may give an access point a number, and which may take the numbers away.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.protocols.marauder import MarauderProtocol

TABLE = json.loads((Path(__file__).parent / "fixtures" / "marauder" / "v1_20_0_lines.json")
                   .read_text(encoding="utf-8"))["lines"]

SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"
# What the board prints when it takes a command: the echo, then the line the command prints
# as it starts (CommandLine.cpp:270, 252-255, 985-986, 1066).
STARTS = {
    "scanall": ["#scanall", SCANALL_START],
    "sniffbeacon": ["#sniffbeacon", "StartingBeacon sniff. Stop with stopscan"],
    "sniffprobe": ["#sniffprobe", "StartingProbe sniff. Stop with stopscan"],
    "sniffdeauth": ["#sniffdeauth", "StartingDeauth sniff. Stop with stopscan"],
    "sniffpmkid": ["#sniffpmkid", "Starting PMKID sniff on channel 1. Stop with stopscan"],
}
AP_A = "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04"
AP_B = "-50 Ch: 6 02:00:00:aa:bb:0b ESSID: B 31 04"
AP_C = "-60 Ch: 11 02:00:00:aa:bb:0c ESSID: C 11 14"
# A station of A carries A's number while that is known. The board prints a network once a list,
# so a second row of A would say the list had started again.
STATION_A = "1: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01"


def send(parser, command, *printed):
    """The host sends *command* and the board prints *printed* in answer."""
    parser.note_command(command)
    return [parser.parse_line(line) for line in printed]


def started(command="scanall"):
    parser = MarauderProtocol()
    if command:
        send(parser, command, *STARTS[command])
    return parser


def number(parser, line):
    event = parser.parse_line(line)
    assert event.event_type in ("ap_found", "client_found"), event
    return event.data.get("index")


# ── every line in the table ───────────────────────────────────────────

@pytest.mark.parametrize("row", TABLE, ids=[f"{row['id']}: {row['what']}" for row in TABLE])
def test_a_firmware_line_is_read_as_what_it_is(row):
    event = started(row["after"]).parse_line(row["line"])

    assert event is not None and event.event_type == row["event"], event
    for key, value in row.get("data", {}).items():
        assert event.data.get(key) == value, (key, event.data)
    for key in row.get("absent", []):
        assert key not in event.data, (key, event.data)


def test_no_line_in_the_table_makes_an_access_point_out_of_something_else():
    for row in TABLE:
        event = started(row["after"]).parse_line(row["line"])
        assert (event.event_type == "ap_found") == (row["id"] in ("W1", "W3")), row["line"]


def test_an_eapol_frame_is_never_reported_as_a_capture():
    event = started("sniffpmkid").parse_line("Received EAPOL: 02:00:00:aa:bb:01")
    assert event.event_type == "eapol_frame"
    assert "bssid" not in event.data, "the firmware does not say this address is the access point"


def test_the_rows_real_hardware_printed_are_read_the_same_way():
    # Captured from a board, and kept in tests/test_wardrive.py since before this parser.
    parser = started()
    rows = [
        "-71 Ch: 2 0e:73:be:f8:72:74 ESSID: SpectrumSetup-7272 11 15",
        "1: ap: 0e:73:be:f8:72:74 -> sta: 01:00:5e:00:00:07",
        " -71 Ch: 2 f0:7b:65:1a:36:76 ESSID: SpectrumSetup-3670 11 15",
        "-54 Ch: 6 00:04:ea:7b:f7:ee ESSID: DIRECT-50-HP Smart Tank 5100 11 05",
        "3: sta: 9c:f1:d4:48:6e:08 -> ap: 0e:73:be:f8:72:74",
    ]
    events = [parser.parse_line(row) for row in rows]

    assert [event.event_type for event in events] == [
        "ap_found", "info", "ap_found", "ap_found", "client_found"]
    assert [event.data["ssid"] for event in events if event.event_type == "ap_found"] == [
        "SpectrumSetup-7272", "SpectrumSetup-3670", "DIRECT-50-HP Smart Tank 5100"]
    assert events[4].data == {"client_mac": "9c:f1:d4:48:6e:08", "ap_mac": "0e:73:be:f8:72:74",
                              "index": 0}


# ── names from the air ────────────────────────────────────────────────

def test_a_name_longer_than_a_network_name_can_be_is_cut():
    long_name = "N" * 40
    ap = started().parse_line(f"-52 Ch: 6 02:00:00:aa:bb:01 ESSID: {long_name} 11 04")
    probe = started("sniffprobe").parse_line(
        f"-66 Ch: 6 Client: 02:00:00:cc:dd:03 Requesting: {long_name}")

    assert ap.data["ssid"] == "N" * 32 and probe.data["ssid"] == "N" * 32


@pytest.mark.parametrize("name", [
    "Client: 02:00:00:cc:dd:01 AP: 02:00:00:aa:bb:09",
    "Handshake captured 02:00:00:aa:bb:09",
    "BLE: 02:00:00:cc:dd:01 Name: x RSSI: -1",
    "Scan complete",
    "Error: flash failed",
    "-> 02:00:00:cc:dd:01",
])
def test_a_name_cannot_turn_its_row_into_another_kind_of_line(name):
    event = started().parse_line(f"-52 Ch: 6 02:00:00:aa:bb:01 ESSID: {name} 11 04")

    assert event.event_type == "ap_found" and event.data["bssid"] == "02:00:00:aa:bb:01"
    assert event.data["ssid"] == name[:32]


# ── which lines give an access point its number ───────────────────────

def test_no_number_before_the_board_was_seen_to_start_its_list():
    parser = MarauderProtocol()

    assert number(parser, AP_A) is None
    assert number(parser, AP_B) is None
    assert number(parser, "5: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01") is None


def test_numbers_follow_the_order_the_board_listed_them():
    parser = started()

    assert [number(parser, row) for row in (AP_A, AP_B, AP_C)] == [0, 1, 2]
    assert number(parser, STATION_A) == 0


def test_a_row_the_firmware_did_not_keep_takes_no_number_and_none_is_given_after_it():
    # A row without its two bytes can also be the head of a row whose name held a line end.
    parser = started()

    assert number(parser, AP_A) == 0
    assert number(parser, "-75 Ch: 9 02:00:00:aa:bb:05 ESSID: NoRoom") is None
    assert number(parser, AP_B) is None
    assert number(parser, "-75 Ch: 9 02:00:00:aa:bb:05 ESSID: NoRoom 11 04") is None
    assert number(parser, STATION_A) == 0, "a number given before it is still the board's"


def test_the_start_line_restarts_the_numbers_and_says_so():
    parser = started()
    number(parser, AP_A)
    number(parser, AP_B)

    echo, start = send(parser, "scanall", *STARTS["scanall"])

    assert echo.event_type == "info"
    assert start.event_type == "ap_list_restarted"
    assert start.data == {"cause": "scanall"}
    assert number(parser, AP_B) == 0 and number(parser, AP_A) == 1


def test_a_scanall_the_board_ignored_restarts_nothing():
    # While a scan runs the firmware echoes the command and does nothing (CommandLine.cpp:759).
    parser = started()
    number(parser, AP_A)

    events = send(parser, "scanall", "#scanall")

    assert [event.event_type for event in events] == ["info"]
    assert number(parser, STATION_A) == 0 and number(parser, AP_B) == 1


@pytest.mark.parametrize("injected", [
    [SCANALL_START],
    ["#scanall", SCANALL_START],
    ["#clearlist -a"],
    ["#reboot"],
    ["#recon wifi", "active"],
])
def test_lines_the_host_did_not_cause_change_no_numbers(injected):
    # A device name or a network name can put any text on a line of its own.
    parser = started()
    number(parser, AP_A)

    events = [parser.parse_line(line) for line in injected]

    assert all(event.event_type == "info" for event in events), events
    assert number(parser, STATION_A) == 0 and number(parser, AP_B) == 1


def test_a_start_line_without_its_echo_is_not_a_start():
    parser = MarauderProtocol()
    parser.note_command("scanall")

    event = parser.parse_line(SCANALL_START)

    assert event.event_type == "info"
    assert number(parser, AP_A) is None


def test_an_echo_is_used_once():
    parser = MarauderProtocol()
    send(parser, "scanall", *STARTS["scanall"])
    number(parser, AP_A)

    replayed = [parser.parse_line(line) for line in STARTS["scanall"]]

    assert [event.event_type for event in replayed] == ["info", "info"]
    assert number(parser, AP_B) == 1


def test_sniffbeacon_rows_take_no_number_and_leave_the_list_as_it_was():
    parser = started()
    number(parser, AP_A)
    send(parser, "stopscan", "#stopscan", "Stopping WiFi tran/recv")

    send(parser, "sniffbeacon", *STARTS["sniffbeacon"])

    assert number(parser, "-58 Ch: 6 02:00:00:aa:bb:07 ESSID: Lab 10 20") is None
    assert number(parser, "-41 Ch: 1 02:00:00:aa:bb:0a ESSID: A") == 0, "the list did not change"


def test_recon_takes_the_numbers_away_until_the_next_scanall():
    # Recon restarts the list and then drops stale entries with no line to follow.
    parser = started()
    number(parser, AP_A)

    echo, active = send(parser, "recon wifi", "#recon wifi", "active")

    assert active.event_type == "ap_list_restarted"
    assert active.data == {"cause": "recon"}
    assert number(parser, AP_A) is None and number(parser, AP_B) is None
    send(parser, "recon stop", "#recon stop", "stopped")
    assert number(parser, AP_C) is None, "the list is still the pruned one"

    send(parser, "scanall", *STARTS["scanall"])
    assert number(parser, AP_C) == 0


def test_recon_that_did_not_start_changes_nothing():
    parser = started()
    number(parser, AP_A)

    events = send(parser, "recon wifi", "#recon wifi",
                  "Stop the current scan before starting Recon")

    assert [event.event_type for event in events] == ["info", "info"]
    assert number(parser, AP_B) == 1


def test_a_recon_found_running_takes_the_numbers_away():
    parser = started()
    number(parser, AP_A)

    events = send(parser, "recon status", "#recon status", "active")

    assert events[1].event_type == "ap_list_restarted"
    assert events[1].data == {"cause": "recon"}
    assert number(parser, AP_A) is None


@pytest.mark.parametrize("command, cause", [
    ("clearlist -a", "clearlist"), ("clearlist -s -a", "clearlist"), ("reboot", "reboot")])
def test_clearing_the_list_or_rebooting_ends_the_numbers(command, cause):
    parser = started()
    number(parser, AP_A)

    events = send(parser, command, "#" + command)

    assert events[0].event_type == "ap_list_restarted"
    assert events[0].data == {"cause": cause}
    assert number(parser, AP_B) is None
    send(parser, "scanall", *STARTS["scanall"])
    assert number(parser, AP_B) == 0


def test_reset_scan_index_also_ends_the_numbers():
    # The ingestor calls this for every firmware when a list is cleared.
    parser = started()
    number(parser, AP_A)

    parser.reset_scan_index()

    assert number(parser, AP_B) is None


def test_a_station_carries_the_number_of_its_access_point_only_when_that_is_known():
    parser = started()
    number(parser, AP_A)

    assert number(parser, "1: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01") == 0
    assert number(parser, "2: sta: 02:00:00:cc:dd:02 -> ap: 02:00:00:AA:BB:0A") == 0
    assert number(parser, "3: ap: 02:00:00:aa:bb:99 -> sta: 02:00:00:cc:dd:03") is None


# ── the station list ──────────────────────────────────────────────────

def test_list_c_gives_each_station_with_the_access_point_it_is_under():
    parser = started()
    number(parser, AP_A)
    number(parser, AP_B)

    events = send(parser, "list -c", "#list -c", "[0] A -40:", "  [0] 02:00:00:cc:dd:01",
                  "  [2] 02:00:00:cc:dd:02 (selected)", "[1] B -50:", "  [1] 02:00:00:cc:dd:03",
                  "1 selected")

    assert [event.event_type for event in events] == [
        "info", "info", "client_found", "client_found", "info", "client_found", "info"]
    assert events[2].data == {"client_mac": "02:00:00:cc:dd:01", "station_index": 0,
                              "ap_mac": "02:00:00:aa:bb:0a", "index": 0}
    assert events[3].data["station_index"] == 2 and events[3].data["selected"] is True
    assert events[5].data["ap_mac"] == "02:00:00:aa:bb:0b" and events[5].data["index"] == 1


def test_a_station_list_heading_that_does_not_fit_what_was_scanned_names_no_access_point():
    parser = started()
    number(parser, AP_A)

    events = send(parser, "list -c", "#list -c", "[0] Other -40:", "  [0] 02:00:00:cc:dd:01",
                  "[7] A -40:", "  [1] 02:00:00:cc:dd:02")

    for event in (events[2], events[4]):
        assert event.event_type == "client_found"
        assert "ap_mac" not in event.data and "index" not in event.data


def test_rows_shaped_like_a_station_list_mean_nothing_without_the_command():
    parser = started()
    number(parser, AP_A)

    events = [parser.parse_line(line) for line in ("[0] A -40:", "  [0] 02:00:00:cc:dd:01")]

    assert [event.event_type for event in events] == ["info", "info"]


def test_list_s_is_saved_names_and_is_not_read_as_stations():
    parser = started()

    events = send(parser, "list -s", "#list -s", "[0] HomeNet", "[1] 02:00:00:cc:dd:01",
                  "0 selected")

    assert [event.event_type for event in events] == ["info"] * 4


# ── forms older firmware printed keep working ─────────────────────────

def test_the_older_forms_are_still_read():
    parser = started()

    labelled = parser.parse_line("SSID: One BSSID: aa:bb:cc:dd:ee:aa Ch: 1 RSSI: -30")
    client = parser.parse_line("Client: 11:22:33:44:55:66 AP: aa:bb:cc:dd:ee:aa")
    parser.parse_line("ESSID: Two")
    parser.parse_line("BSSID: aa:bb:cc:dd:ee:bb")
    several = parser.parse_line("RSSI: -44")
    bare = parser.parse_line("-70 Ch: 1 11:22:33:44:55:66")

    assert labelled.event_type == "ap_found" and labelled.data["ssid"] == "One"
    # No Marauder prints these forms for a scan, so they give no number.
    assert "index" not in labelled.data and "index" not in several.data
    assert client.event_type == "client_found" and "index" not in client.data
    assert several.event_type == "ap_found" and several.data["ssid"] == "Two"
    assert bare.event_type == "ap_found" and bare.data["ssid"] == ""


# ── the command list ──────────────────────────────────────────────────

def test_the_command_list_says_what_list_s_and_list_c_print():
    commands = {info.name: info.description for info in MarauderProtocol().get_commands()}

    assert "station" not in commands["list -s"].lower()
    assert "saved" in commands["list -s"].lower()
    assert "station" in commands["list -c"].lower()
