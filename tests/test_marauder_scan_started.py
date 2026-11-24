"""The Marauder parser says that a board started a scan only when the board said so, in answer
to a command the host really sent. A survey waits for exactly that."""
from __future__ import annotations

import pytest

from src.protocols.marauder import MarauderProtocol

BLUETOOTH_START = "StartingBluetooth scan. Stop with stopscan"      # CommandLine.cpp:252-255, 1391
SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"  # CommandLine.cpp:985-986
STOP_LINE = "Stopping WiFi tran/recv"                                # CommandLine.cpp:392
AP_ROW = "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04"
# Carries the number of AP_ROW's network while that is known (WiFiScan.cpp:7791-7807).
STATION_OF_AP_ROW = "1: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01"


def answers(parser, command, *printed):
    """The host sends *command* and the board prints *printed*."""
    parser.note_command(command)
    return [parser.parse_line(line) for line in printed]


def kinds(events):
    return [event.event_type if event is not None else None for event in events]


def test_a_bluetooth_scan_the_board_started_is_said_to_have_started():
    echo, start = answers(MarauderProtocol(), "sniffbt", "#sniffbt", BLUETOOTH_START)

    assert echo.event_type == "info"
    assert (start.event_type, start.data, start.raw) == (
        "scan_started", {"scan": "bluetooth"}, BLUETOOTH_START)


def test_the_start_line_behind_a_prompt_is_read_the_same():
    _echo, start = answers(MarauderProtocol(), "sniffbt", "> #sniffbt", "> " + BLUETOOTH_START)

    assert start.event_type == "scan_started" and start.raw == "> " + BLUETOOTH_START


def test_a_board_that_only_echoes_the_command_started_nothing():
    # While another scan runs the firmware echoes the command and does nothing more.
    parser = MarauderProtocol()

    events = answers(parser, "sniffbt", "#sniffbt", "-60 Device: Tracker")

    assert "scan_started" not in kinds(events)


@pytest.mark.parametrize("lines", [
    [BLUETOOTH_START],
    ["#sniffbt", BLUETOOTH_START],
], ids=["the line alone", "an echo of a command the host did not send"])
def test_the_line_without_a_command_of_the_host_s_in_front_of_it_starts_nothing(lines):
    parser = MarauderProtocol()

    assert "scan_started" not in kinds([parser.parse_line(line) for line in lines])


def test_a_line_between_the_echo_and_the_start_line_breaks_the_pair():
    events = answers(MarauderProtocol(), "sniffbt", "#sniffbt", "-60 Device: Tracker",
                     BLUETOOTH_START)

    assert "scan_started" not in kinds(events)


@pytest.mark.parametrize("command", ["sniffbt -t airtag", "sniffbeacon", "scanall", "stopscan"])
def test_another_command_s_echo_does_not_make_the_line_a_bluetooth_start(command):
    events = answers(MarauderProtocol(), command, "#" + command, BLUETOOTH_START)

    assert "scan_started" not in kinds(events)


def test_a_name_from_the_air_cannot_say_that_a_scan_started():
    # A Bluetooth name is printed as it is. One that is the start line arrives after "Device: ".
    parser = MarauderProtocol()
    answers(parser, "sniffbt", "#sniffbt", BLUETOOTH_START)

    row = parser.parse_line("-60 Device: " + BLUETOOTH_START)
    bare = parser.parse_line(BLUETOOTH_START)

    assert row.event_type != "scan_started" and bare.event_type != "scan_started"


def test_a_wifi_scan_s_start_is_still_the_restart_of_the_board_s_list():
    _echo, start = answers(MarauderProtocol(), "scanall", "#scanall", SCANALL_START)

    assert (start.event_type, start.data) == ("ap_list_restarted", {"cause": "scanall"})


def test_a_bluetooth_start_leaves_the_numbers_of_the_wifi_list_alone():
    parser = MarauderProtocol()
    answers(parser, "scanall", "#scanall", SCANALL_START)
    first = parser.parse_line("-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04")
    answers(parser, "stopscan", "#stopscan", "Stopping WiFi tran/recv")

    answers(parser, "sniffbt", "#sniffbt", BLUETOOTH_START)
    again = parser.parse_line(STATION_OF_AP_ROW)

    assert first.data["index"] == 0 and again.data.get("index") == 0


def test_a_bluetooth_row_between_the_echo_and_the_start_line_keeps_the_wifi_numbers_too():
    # The firmware ignores scanall while a Bluetooth scan runs, and echoes it. A Bluetooth name
    # with a line break in it then puts any text on a line of its own.
    parser = MarauderProtocol()
    answers(parser, "scanall", "#scanall", SCANALL_START)
    parser.parse_line(AP_ROW)

    events = answers(parser, "scanall", "#scanall", "-60 Device: x", SCANALL_START)

    assert "ap_list_restarted" not in kinds(events), "a name from the air restarted the numbers"
    assert parser.parse_line(STATION_OF_AP_ROW).data["index"] == 0


# -- the board says that it stopped -------------------------------------------------------------

def test_a_stop_the_board_confirms_is_said_to_have_stopped_the_scan():
    _echo, stop = answers(MarauderProtocol(), "stopscan", "#stopscan", STOP_LINE)

    assert (stop.event_type, stop.data, stop.raw) == ("scan_stopped", {}, STOP_LINE)


def test_a_board_with_a_screen_prints_a_number_first_and_is_still_heard_to_stop():
    # WiFiScan.cpp:3352 prints the size of the display buffer before the command line's line.
    events = answers(MarauderProtocol(), "stopscan -f", "#stopscan -f", "0", "> " + STOP_LINE)

    assert kinds(events)[-1] == "scan_stopped"


def test_rows_that_were_on_the_way_do_not_hide_the_stop():
    rows = ["-60 Device: Tracker", AP_ROW, "3: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01"]
    parser = MarauderProtocol()
    answers(parser, "scanall", "#scanall", SCANALL_START)

    events = answers(parser, "stopscan", "#stopscan", *rows, "0", STOP_LINE)

    assert kinds(events) == ["info", "ble_observation", "ap_found", "client_found", "info",
                             "scan_stopped"]


def test_the_stop_line_is_the_board_s_only_for_a_few_lines_after_the_echo():
    parser = MarauderProtocol()

    events = answers(parser, "stopscan", "#stopscan", *["-60 Device: x"] * 8, STOP_LINE)

    assert "scan_stopped" not in kinds(events)
    assert kinds(answers(parser, "stopscan", "#stopscan", *["-60 Device: x"] * 7, STOP_LINE))[-1] \
        == "scan_stopped"


@pytest.mark.parametrize("lines", [
    [STOP_LINE],
    ["#stopscan", STOP_LINE],
    ["-60 Device: " + STOP_LINE],
], ids=["the line alone", "an echo of a command the host did not send", "a name that is the line"])
def test_the_stop_line_without_a_stopscan_of_the_host_s_stops_nothing(lines):
    parser = MarauderProtocol()

    assert "scan_stopped" not in kinds([parser.parse_line(line) for line in lines])


def test_another_command_after_the_stopscan_ends_the_wait_for_its_line():
    parser = MarauderProtocol()
    answers(parser, "stopscan", "#stopscan")

    events = answers(parser, "list -a", "#list -a", STOP_LINE)

    assert "scan_stopped" not in kinds(events)


def test_a_stop_is_heard_once():
    parser = MarauderProtocol()

    events = answers(parser, "stopscan", "#stopscan", STOP_LINE, STOP_LINE)

    assert kinds(events) == ["info", "scan_stopped", "info"]


# -- Bluetooth rows of a build with no screen ---------------------------------------------------

def test_a_line_that_is_one_record_is_one_frame():
    parser = MarauderProtocol()

    for line in ("-60 Device: Tracker", "> -60 Device: Tracker", AP_ROW, "#stopscan", STOP_LINE,
                 "[0][RSSI:-60] Tracker", "", "   "):
        assert parser.frames(line) == [line]


def test_rows_run_together_are_told_apart_where_a_signal_and_device_begin():
    # WiFiScan.cpp:1455-1469: a build with no screen ends no Bluetooth row.
    parser = MarauderProtocol()

    frames = parser.frames("-60 Device: Tracker-72 Device: 02:00:00:ee:ff:02-100 Device: A B")

    assert frames == ["-60 Device: Tracker", "-72 Device: 02:00:00:ee:ff:02", "-100 Device: A B"]
    assert [parser.parse_line(frame).data["label"] for frame in frames] == [
        "Tracker", "02:00:00:ee:ff:02", "A B"]


def test_the_prompt_in_front_of_the_first_row_stays_with_it():
    parser = MarauderProtocol()

    frames = parser.frames("> -60 Device: Tracker-72 Device: Phone")

    assert frames == ["> -60 Device: Tracker", "-72 Device: Phone"]
    assert [parser.parse_line(frame).event_type for frame in frames] == ["ble_observation"] * 2


def test_the_echo_of_a_command_the_host_sent_ends_the_rows_it_arrived_behind():
    parser = MarauderProtocol()
    answers(parser, "sniffbt", "#sniffbt", BLUETOOTH_START)
    parser.note_command("stopscan")

    frames = parser.frames("> -60 Device: Tracker-72 Device: Phone#stopscan")
    events = [parser.parse_line(frame) for frame in [*frames, STOP_LINE]]

    assert frames == ["> -60 Device: Tracker", "-72 Device: Phone", "#stopscan"]
    assert kinds(events) == ["ble_observation", "ble_observation", "info", "scan_stopped"]
    assert events[1].data["label"] == "Phone"


def test_the_echo_is_taken_however_many_rows_stood_in_front_of_it():
    # The rows of a whole scan arrive with the echo of the stop, far more than the few lines
    # an echo otherwise comes within.
    parser = MarauderProtocol()
    answers(parser, "sniffbt", "#sniffbt", BLUETOOTH_START)
    parser.note_command("stopscan")
    rows = "".join(f"-{40 + n % 50} Device: device {n}" for n in range(500))

    frames = parser.frames("> " + rows + "#stopscan")
    events = [parser.parse_line(frame) for frame in [*frames, STOP_LINE]]

    assert len(frames) == 501 and kinds(events)[-2:] == ["info", "scan_stopped"]


def test_text_behind_a_hash_that_is_no_command_of_the_host_s_stays_in_the_name():
    parser = MarauderProtocol()
    parser.note_command("stopscan")

    assert parser.frames("-60 Device: Room #4") == ["-60 Device: Room #4"]
    assert parser.frames("-60 Device: x#list -a") == ["-60 Device: x#list -a"]
    assert parser.frames("-60 Device: x#stopscan#stopscan") == [
        "-60 Device: x#stopscan", "#stopscan"]


def test_an_echo_at_the_end_is_no_echo_when_the_host_sent_no_such_command():
    parser = MarauderProtocol()

    frames = parser.frames("-60 Device: Tracker#stopscan")

    assert frames == ["-60 Device: Tracker#stopscan"]
    assert kinds([parser.parse_line(frame) for frame in [*frames, STOP_LINE]]) == [
        "ble_observation", "info"]


def test_a_line_that_does_not_begin_as_a_bluetooth_row_is_left_whole():
    parser = MarauderProtocol()
    name_with_rows = "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: x-60 Device: y-61 Device: z 11 04"

    assert parser.frames(name_with_rows) == [name_with_rows]
    assert parser.frames("ice: x-61 Device: y") == ["ice: x-61 Device: y"]
    assert parser.frames("[0][RSSI:-60] a-61 Device: b") == ["[0][RSSI:-60] a-61 Device: b"]


def test_a_row_with_a_signal_that_is_not_below_nought_is_not_cut_off_the_one_before():
    # The firmware prints the number as it is. Without a minus sign, digits at the end of a
    # name and a signal cannot be told apart, so nothing is cut there.
    parser = MarauderProtocol()

    assert parser.frames("0 Device: Phone5-61 Device: x7 Device: y") == [
        "0 Device: Phone5", "-61 Device: x7 Device: y"]
