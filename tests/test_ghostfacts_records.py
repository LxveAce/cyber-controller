"""The record each kind of GhostESP line becomes, and the run of the board's list each numbered
network row belongs to: `select -a 3` means the third row of the newest list only.
"""
from __future__ import annotations

import dataclasses
import logging
import math

import pytest

from src.core.metrics import ReadingKind, event_to_readings
from src.core.observe.bridge import typed
from src.core.observe.feed import AtClose
from src.core.serial_handler import _CappedLine
from src.protocols.events import ApSeen, BleSeen, LineKind, Mac, TextLine
from src.protocols.ghost_esp import (
    BeaconFlood,
    CardSaid,
    CommandEchoed,
    DeauthHeard,
    GhostESPProtocol,
    NamesFromTheAir,
    PortalSaid,
    PositionFix,
)
from tests.test_ghostfacts_old_route import C5_NETWORK, Route, board

HOME_MAC, LAB_MAC = Mac("B4:BF:E9:11:19:AD"), Mac("00:11:22:33:44:55")
# The dicts an event of a listed network held, one for each line that gave the row again.
HOME = {"ssid": "HomeNet", "bssid": "B4:BF:E9:11:19:AD", "rssi": -21, "channel": 6, "index": 3}
BAND = {**HOME, "band": "2.4GHz"}
SECURITY = {**BAND, "encryption": "WPA2/WPA3"}
PMF = {**SECURITY, "pmf": "Required (WPA3)"}


@pytest.fixture
def route():
    route = Route()
    yield route
    route.ingestor.close()


def network(number: int, address: str = HOME_MAC, name: str = "HomeNet") -> list[str]:
    return [f"[{number}] SSID: {name},", f"     BSSID: {address},", "     RSSI: -40,",
            "     Channel: 6,"]


def records(proto, *lines: str) -> list:
    return [made for line in lines if (made := proto.parse_line(line)) is not None]


def place(made) -> tuple:
    return made.address, made.run, made.number


def echo(proto, command: str) -> None:
    proto.note_command(command)
    assert type(proto.parse_line(f"ghost> {command}")) is CommandEchoed


@pytest.mark.parametrize("line, expected", [
    ("Deauth detected from aa:bb:cc:dd:ee:ff",
     DeauthHeard(address=Mac("AA:BB:CC:DD:EE:FF"))),
    ("Beacon flood on channel 6", BeaconFlood()),
    ("Evil Portal Started", PortalSaid(action="started")),
    ("GPS: Lat=37.7749 Lon=-122.4194", PositionFix(lat=37.7749, lon=-122.4194)),
    ("SD: mounted ", CardSaid(text="mounted")),
    ("Error: no card", TextLine(text="no card", kind=LineKind.ERROR)),
    ("[GhostESP] ready", TextLine(text="ready", kind=LineKind.STATUS)),
    ("Name: Forged,", TextLine(text="Name: Forged,", kind=LineKind.INFO)),
    ("ghost> Scan complete", TextLine(text="Scan complete", kind=LineKind.INFO)),
    ("SSIDs (1): Cafe", NamesFromTheAir(text="SSIDs (1): Cafe")),
], ids=["deauth", "beacon flood", "portal", "gps", "card", "error", "status",
        "a row with a name", "any other line", "names from the air"])
def test_a_line_of_its_own_becomes_its_record(line, expected) -> None:
    assert GhostESPProtocol().parse_line(line) == expected


def test_the_echo_of_a_command_is_its_record() -> None:
    proto = GhostESPProtocol()
    proto.note_command("select -a 3")
    assert proto.parse_line("ghost> select -a 3") == CommandEchoed(command="select -a 3")


@pytest.mark.parametrize("lines, name, given", [
    (["SSID: Coffee Shop | BSSID: aa:bb:cc:dd:ee:0f | CH: 11 | RSSI: -40"], "ap_found",
     [{"ssid": "Coffee Shop", "bssid": "aa:bb:cc:dd:ee:0f", "channel": 11, "rssi": -40}]),
    (["SSID: " + "n" * 70 + " | BSSID: aa:bb:cc:dd:ee:0f | CH: 0 | RSSI: -400"], "ap_found",
     [{"ssid": "n" * 70, "bssid": "aa:bb:cc:dd:ee:0f", "channel": 0, "rssi": -400}]),
    (board(C5_NETWORK), "ap_found",
     [HOME, BAND, SECURITY, PMF, {**PMF, "vendor": "Espressif Inc."}]),
    (network(0) + ["     Band: " + "b" * 33 + ",", "     Security: " + "s" * 161], "ap_found",
     [{**HOME, "rssi": -40, "index": 0},
      {**HOME, "rssi": -40, "index": 0, "band": "b" * 33},
      {**HOME, "rssi": -40, "index": 0, "band": "b" * 33, "encryption": "s" * 161}]),
    (["BLE Device: aa:bb:cc:dd:ee:f2 Name: Watch RSSI: -48"], "ble_found",
     [{"mac": "aa:bb:cc:dd:ee:f2", "name": "Watch", "rssi": -48}]),
    (["BLE Device: aa:bb:cc:dd:ee:f2 Name: " + "n" * 70 + " RSSI: -480"], "ble_found",
     [{"mac": "aa:bb:cc:dd:ee:f2", "name": "n" * 70, "rssi": -480}]),
    (["[0] White Flipper Found:", "MAC: AA:BB:CC:DD:EE:F0,", "Name: Flipper Zynq,",
      "RSSI: -60 dBm"], "ble_found",
     [{"kind": "flipper", "index": 0, "flipper_type": "White", "mac": "AA:BB:CC:DD:EE:F0",
       "name": "Flipper Zynq", "rssi": -60}]),
    (["[1] AirTag Found (Total: 3)", "MAC: AA:BB:CC:DD:EE:F1,", "RSSI: -55 dBm (Near),"],
     "ble_found",
     [{"kind": "airtag", "index": 1, "total": 3, "mac": "AA:BB:CC:DD:EE:F1", "rssi": -55}]),
], ids=["one line", "one line past the bounds", "listed", "listed past the bounds", "device",
        "device past the bounds", "flipper", "airtag"])
def test_a_sighting_is_what_the_old_dict_read_as_but_for_its_place(lines, name, given) -> None:
    made = records(GhostESPProtocol(), *lines)

    assert [type(one) for one in made] == [ApSeen if name == "ap_found" else BleSeen] * len(given)
    placeless = [dataclasses.replace(one, run=None, number=None) if name == "ap_found" else one
                 for one in made]
    assert placeless == [typed(name, data) for data in given]


def test_a_row_given_again_with_each_later_field_keeps_one_run_and_one_number() -> None:
    made = records(GhostESPProtocol(), *board(C5_NETWORK))

    assert [place(one) for one in made] == [(HOME_MAC, 1, 3)] * 5
    assert [(one.band, one.auth) for one in made] == [
        ("", ""), ("2.4GHz", ""), *[("2.4GHz", "WPA2/WPA3")] * 3]


def test_a_row_the_list_started_again_inside_of_carries_no_number_after() -> None:
    proto = GhostESPProtocol()
    first = records(proto, *network(0))
    proto.reset_scan_index()
    again = records(proto, "     Band: 2.4GHz,")
    after = records(proto, *network(0))

    assert [place(one) for one in first + again + after] == [
        (HOME_MAC, 1, 0), (HOME_MAC, None, None), (HOME_MAC, 2, 0)]


def test_a_restart_the_parser_is_told_of_starts_a_run() -> None:
    proto = GhostESPProtocol()
    before = records(proto, *network(0))
    proto.reset_scan_index()
    after = records(proto, *network(0))

    assert [place(one) for one in before + after] == [(HOME_MAC, 1, 0), (HOME_MAC, 2, 0)]


def test_a_number_that_comes_with_a_second_address_starts_a_run() -> None:
    proto = GhostESPProtocol()
    made = records(proto, *network(0), *network(1, "02:00:00:00:00:01"),
                   *network(0, LAB_MAC), *network(1))

    assert [place(one) for one in made] == [
        (HOME_MAC, 1, 0), (Mac("02:00:00:00:00:01"), 1, 1), (LAB_MAC, 2, 0), (HOME_MAC, 2, 1)]


def test_the_same_list_printed_twice_is_one_run() -> None:
    made = records(GhostESPProtocol(), *(network(0) + network(1, LAB_MAC)) * 2)
    assert [(one.run, one.number) for one in made] == [(1, 0), (1, 1)] * 2


@pytest.mark.parametrize("command", ["scanap", "scanap 20", "scanap -live", "SCANAP", "scanall",
                                     "sweep -w 5", "stopscan", "reboot"])
def test_the_echo_of_a_command_that_empties_the_boards_list_starts_a_run(command) -> None:
    proto = GhostESPProtocol()
    records(proto, *network(0))
    echo(proto, command)
    assert [place(one) for one in records(proto, *network(0))] == [(HOME_MAC, 2, 0)]


@pytest.mark.parametrize("command", ["list -a", "list -s", "scansta", "select -a 0", "attack -d",
                                     "beaconadd scanap"])
def test_the_echo_of_any_other_command_starts_none(command) -> None:
    proto = GhostESPProtocol()
    records(proto, *network(0))
    echo(proto, command)
    assert [place(one) for one in records(proto, *network(0))] == [(HOME_MAC, 1, 0)]


def test_a_line_that_only_looks_like_an_echo_starts_no_run() -> None:
    proto = GhostESPProtocol()
    records(proto, *network(0), "ghost> scanap")
    assert [place(one) for one in records(proto, *network(0))] == [(HOME_MAC, 1, 0)]


def test_a_number_no_record_holds_leaves_the_row_with_no_place() -> None:
    [made] = records(GhostESPProtocol(), *network(1_000_000_000))
    assert place(made) == (HOME_MAC, None, None)


def test_a_station_still_carries_its_networks_number_and_not_its_own() -> None:
    client = records(GhostESPProtocol(), *network(3), "[0] Station MAC: AA:BB:CC:DD:EE:F0,",
                     "Station Vendor: Apple,", "Associated AP: HomeNet,",
                     f"AP BSSID: {HOME_MAC},", "AP Vendor: Espressif")[-1]
    assert (client.event_type, client.data["index"], client.data["station_index"]) == (
        "client_found", 3, 0)
    assert "run" not in client.data


@pytest.mark.parametrize("lines", [
    ["SSID: Cafe | BSSID: ::::::::::::::::: | CH: 1 | RSSI: -40"],
    ["BLE Device: ::::::::::::::::: Name: Watch RSSI: -48"],
    ["[1] AirTag Found (Total: 3)", "MAC: :::::::::::::::::,", "RSSI: -55 dBm (Near),"],
], ids=["network", "device", "airtag"])
def test_an_address_that_does_not_read_costs_its_row_and_nothing_else(lines) -> None:
    proto = GhostESPProtocol()
    assert records(proto, *lines) == []
    assert proto.parse_line("Scan complete") == TextLine(text="Scan complete", kind=LineKind.INFO)


def test_a_deauth_frame_whose_address_does_not_read_is_still_an_alert() -> None:
    made = GhostESPProtocol().parse_line("Deauth detected from :::::::::::::::::")
    assert made == DeauthHeard(address=None)
    [reading] = event_to_readings(made, "COM4")
    assert (reading.kind, reading.label) == (ReadingKind.ALERT, "deauth seen")


@pytest.mark.parametrize("header, kind", [("[1] AirTag Found (Total: 3)", "airtag"),
                                          ("[0] Black Flipper Found:", "flipper")])
def test_a_tracker_row_reads_as_a_tracker(header, kind) -> None:
    [made] = records(GhostESPProtocol(), header, "MAC: AA:BB:CC:DD:EE:F1,", "RSSI: -55 dBm")

    assert type(made) is BleSeen and made.seen_as == kind
    readings = event_to_readings(made, "COM4")
    assert (readings[0].extra["tracker"], readings[0].extra["tracker_kind"]) == (True, kind)
    assert [one.value for one in readings if one.kind is ReadingKind.RSSI] == [-55]


def test_a_fix_reads_as_a_position() -> None:
    made = GhostESPProtocol().parse_line("GPS: Lat=1 Lon=-2.5")
    assert type(made) is PositionFix and math.isclose(made.lon, -2.5)
    [reading] = event_to_readings(made, "COM4")
    assert (reading.kind, reading.value) == (ReadingKind.GPS_FIX, "1.0,-2.5")


def heard(route) -> list:
    """What a reader of the feed is given, each with the line it was read from."""
    got = []
    route.ingestor.feed.on(lambda event, _heard, raw: got.append((event, raw)),
                           name="a test's mailbox", queue=64, at_close=AtClose.DROP, raw=True)
    return got


def test_a_line_past_what_a_record_holds_gives_nothing_and_the_next_is_read(
        route, caplog) -> None:
    got = heard(route)
    with caplog.at_level(logging.ERROR):
        route.conn.feed(_CappedLine("x" * 65_537), _CappedLine("y" * 80))
    assert route.ingestor.feed.idle(5)

    assert route.seen == [("info", {"message": "y" * 80})]
    assert [event for event, _raw in got] == [TextLine(text="y" * 80, kind=LineKind.INFO)]
    assert type(got[0][0].text) is str
    assert not any("x" * 80 in entry.getMessage() for entry in caplog.records)


def test_each_row_is_published_once(route) -> None:
    got = heard(route)
    lines = [*network(3), "BLE Device: aa:bb:cc:dd:ee:f2 Name: Watch RSSI: -48", "Scan complete"]
    route.conn.feed(*lines)
    assert route.ingestor.feed.idle(5)

    assert [(type(event), raw) for event, raw in got] == [
        (ApSeen, lines[3]), (BleSeen, lines[4]), (TextLine, lines[5])]
    assert place(got[0][0]) == (HOME_MAC, 1, 3)
    assert route.rows()[0]["extra"] == {"index": 3, "run": 1}


STATION = ["[0] Station MAC: AA:BB:CC:DD:EE:F0,", "Station Vendor: Apple,",
           "Associated AP: HomeNet,", f"AP BSSID: {HOME_MAC},", "AP Vendor: Espressif"]


@pytest.mark.parametrize("command", ["scanap", "stopscan"])
def test_a_station_after_the_boards_list_emptied_carries_no_number_until_it_is_listed_again(
        command) -> None:
    proto = GhostESPProtocol()
    records(proto, *network(3))
    echo(proto, command)
    [before] = records(proto, *STATION)
    records(proto, *network(5))
    [after] = records(proto, *STATION)

    assert "index" not in before.data
    assert after.data["index"] == 5


def test_a_station_read_before_the_echo_of_such_a_command_carries_no_number() -> None:
    proto = GhostESPProtocol()
    records(proto, *network(3))
    proto.note_command("scanap")
    [client] = records(proto, *STATION)
    assert "index" not in client.data


def test_a_station_of_a_network_only_the_list_before_held_carries_no_number() -> None:
    proto = GhostESPProtocol()
    records(proto, *network(0), *network(0, LAB_MAC))
    [client] = records(proto, *STATION)
    assert "index" not in client.data


def numbers(route) -> dict:
    return {row["mac"].upper(): row["extra"].get("index") for row in route.rows()}


def test_a_command_that_empties_the_boards_list_takes_the_numbers_off_the_targets(route) -> None:
    station = "AA:BB:CC:DD:EE:F0"
    route.conn.feed(*network(3), *STATION)
    assert numbers(route) == {HOME_MAC: 3, station: 3}

    route.ingestor.note_command_writing(route.conn.port, "list -a")
    assert numbers(route) == {HOME_MAC: 3, station: 3}
    route.ingestor.note_command_writing(route.conn.port, "scanap")
    assert numbers(route) == {HOME_MAC: None, station: None}

    route.conn.feed("ghost> scanap", *network(5), *STATION)
    assert numbers(route) == {HOME_MAC: 5, station: 5}


def test_a_row_between_such_a_command_and_its_echo_puts_no_number_on_a_target(route) -> None:
    station = "AA:BB:CC:DD:EE:F0"
    route.ingestor.note_command_writing(route.conn.port, "scanap")
    route.conn.feed(*network(3), *STATION)
    assert numbers(route) == {HOME_MAC: None, station: None}

    route.conn.feed("ghost> scanap")
    assert numbers(route) == {HOME_MAC: None, station: None}
    route.conn.feed(*network(5), *STATION)
    assert numbers(route) == {HOME_MAC: 5, station: 5}


def test_a_row_open_when_the_list_is_cleared_puts_no_number_back_on_its_target(route) -> None:
    route.conn.feed(*network(3))
    route.ingestor.note_command_sent(route.conn.port, "clearlist -a")
    route.conn.feed("     Band: 2.4GHz,")
    assert numbers(route) == {HOME_MAC: None}


def test_a_command_that_was_not_written_holds_no_number_back() -> None:
    proto = GhostESPProtocol()
    proto.note_command("scanap")
    proto.forget_command("scanap")
    assert [place(one) for one in records(proto, *network(3))] == [(HOME_MAC, 1, 3)]


def test_the_echo_of_a_later_command_stands_for_an_echo_that_was_lost() -> None:
    proto = GhostESPProtocol()
    proto.note_command("scanap")
    echo(proto, "list -a")
    assert [place(one) for one in records(proto, *network(3))] == [(HOME_MAC, 2, 3)]


def test_the_echo_of_an_earlier_command_ends_no_wait() -> None:
    proto = GhostESPProtocol()
    proto.note_command("list -a")
    proto.note_command("scanap")
    proto.parse_line("ghost> list -a")
    assert [place(one) for one in records(proto, *network(3))] == [(HOME_MAC, None, None)]


def test_the_wait_is_for_the_newest_of_two_such_commands_and_outlives_older_notes() -> None:
    proto = GhostESPProtocol()
    for n in range(7):
        proto.note_command(f"select -a {n}")
    proto.parse_line("ghost> select -a 6")
    for _ in range(2):
        proto.note_command("scanap")
    proto.parse_line("ghost> scanap")
    [between] = records(proto, *network(3))
    proto.parse_line("ghost> scanap")
    [after] = records(proto, *network(3))
    assert [place(between), place(after)] == [(HOME_MAC, None, None), (HOME_MAC, 3, 3)]


def test_a_command_that_was_not_written_leaves_the_stations_their_numbers(route) -> None:
    station = "AA:BB:CC:DD:EE:F0"
    route.conn.feed(*network(3), *STATION)
    take_back = route.ingestor.note_command_writing(route.conn.port, "scanap")
    route.conn.feed(*STATION)
    assert numbers(route)[station] is None

    take_back()
    route.conn.feed(*STATION)
    assert numbers(route)[station] == 3
    route.conn.feed(*network(3))
    assert numbers(route) == {HOME_MAC: 3, station: 3}


def test_the_echo_of_a_command_whose_write_failed_after_it_went_starts_a_run() -> None:
    proto = GhostESPProtocol()
    records(proto, *network(3))
    proto.note_command("scanap")
    proto.forget_command("scanap")
    assert type(proto.parse_line("ghost> scanap")) is not CommandEchoed
    [client] = records(proto, *STATION)
    [again] = records(proto, *network(3))
    assert "index" not in client.data
    assert place(again) == (HOME_MAC, 2, 3)


def test_the_wait_holds_when_older_notes_the_board_is_past_fall_out() -> None:
    proto = GhostESPProtocol()
    for n in range(8):
        proto.note_command(f"select -a {n}")
    proto.parse_line("ghost> select -a 7")
    proto.note_command("scanap")
    proto.note_command("list -s")
    assert [place(one) for one in records(proto, *network(3))] == [(HOME_MAC, None, None)]


def test_the_wait_holds_when_a_note_the_board_is_past_was_taken_back() -> None:
    proto = GhostESPProtocol()
    proto.note_command("list -a")
    proto.note_command("list -s")
    proto.parse_line("ghost> list -s")
    proto.forget_command("list -a")
    proto.note_command("scanap")
    assert [place(one) for one in records(proto, *network(3))] == [(HOME_MAC, None, None)]


@pytest.mark.parametrize("more", [7, 8, 30])
def test_no_number_of_commands_after_it_ends_the_wait_for_such_a_command(more) -> None:
    proto = GhostESPProtocol()
    records(proto, *network(0), *network(1, LAB_MAC))
    proto.note_command("scanap")
    for n in range(more):
        proto.note_command(f"select -a {n}")
    before = records(proto, *network(0), *network(1, LAB_MAC), *STATION)
    assert type(proto.parse_line("ghost> scanap")) is CommandEchoed
    after = records(proto, *network(1))

    assert [place(one) for one in before[:2] + after] == [
        (HOME_MAC, None, None), (LAB_MAC, None, None), (HOME_MAC, 2, 1)]
    assert "index" not in before[2].data


def test_a_second_such_command_that_was_not_written_leaves_the_wait_for_the_first() -> None:
    proto = GhostESPProtocol()
    proto.note_command("scanap")
    for n in range(7):
        proto.note_command(f"select -a {n}")
    proto.note_command("stopscan")
    proto.forget_command("stopscan")
    assert [place(one) for one in records(proto, *network(3))] == [(HOME_MAC, None, None)]


def fails(route, command: str) -> None:
    route.ingestor.note_command_writing(route.conn.port, command)()


@pytest.mark.parametrize("failed", [
    ["scanap", "stopscan"], ["stopscan", "scanap"], ["scanap", "sweep", "reboot", "scanall"]])
@pytest.mark.parametrize("prompt", ["ghost> ", ""])
def test_the_late_echo_of_any_failed_write_takes_the_numbers_off_again(
        route, failed, prompt) -> None:
    station = "AA:BB:CC:DD:EE:F0"
    route.conn.feed(*network(3), *STATION)
    for command in failed:
        fails(route, command)
    route.conn.feed(*STATION)
    assert numbers(route) == {HOME_MAC: None, station: 3}

    route.conn.feed(prompt + "scanap")
    assert numbers(route) == {HOME_MAC: None, station: None}
    route.conn.feed(*STATION)
    assert numbers(route) == {HOME_MAC: None, station: None}
    route.conn.feed(*network(5), *STATION)
    assert numbers(route) == {HOME_MAC: 5, station: 5}


def test_each_late_echo_of_one_command_that_failed_twice_takes_the_numbers_off(route) -> None:
    station = "AA:BB:CC:DD:EE:F0"
    fails(route, "scanap")
    fails(route, "scanap")
    for number in (3, 4):
        route.conn.feed("ghost> scanap", *STATION)
        assert numbers(route)[station] is None
        route.conn.feed(*network(number), *STATION)
        assert numbers(route) == {HOME_MAC: number, station: number}


def test_the_echo_of_a_command_written_again_after_it_failed_takes_the_numbers_off(route) -> None:
    fails(route, "scanap")
    route.ingestor.note_command_writing(route.conn.port, "scanap")
    route.conn.feed("ghost> scanap", *network(3))
    assert numbers(route) == {HOME_MAC: 3}
    route.conn.feed("ghost> scanap")
    assert numbers(route) == {HOME_MAC: None}
