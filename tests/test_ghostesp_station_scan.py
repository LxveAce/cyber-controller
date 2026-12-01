"""GhostESP's station rows are the board's whole lines, in the board's order.

GhostESP v2.2.2 prints a station with one call (main/scans/wifi/station_scan.c:267-279). A listed
station (`list -s`, station_scan.c:841) is

    [<n>] Station MAC: <MAC>,
         Station Vendor: <vendor>,
         Associated AP: <ssid>,
         AP BSSID: <MAC>,
         AP Vendor: <vendor>

and a station found while `scansta` runs (station_scan.c:544, the only other caller) is the same
with "New Station:" on a line of its own, then "Station: <MAC>," and "STA Vendor:". The addresses
are in capitals and the name is cleaned to printable characters (station_scan.c:194-210). While
`listenprobes` runs the board prints each probe request with the name a phone sent at the end of
the line (callbacks.c:4268), so a station is taken only from the whole lines.
"""

from __future__ import annotations

import re

import pytest

from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

AP_BSSID = "B4:BF:E9:11:19:AD"


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


def listed_ap(n: int, ssid: str = "HomeNet", bssid: str = AP_BSSID) -> list[str]:
    return board(f"[{n}] SSID: {ssid},\n     BSSID: {bssid},\n     RSSI: -40,\n     Channel: 6,\n")


def listed_station(n: int, mac: str = "AA:BB:CC:DD:EE:F0", vendor: str = "Apple",
                   ssid: str = "HomeNet", bssid: str = AP_BSSID) -> list[str]:
    return board(f"[{n}] Station MAC: {mac},\n"
                 f"     Station Vendor: {vendor},\n"
                 f"     Associated AP: {ssid},\n"
                 f"     AP BSSID: {bssid},\n"
                 f"     AP Vendor: Espressif\n")


def new_station(mac: str = "12:34:56:78:9A:BC", bssid: str = AP_BSSID) -> list[str]:
    return board(f"New Station:\nStation: {mac},\n"
                 f"     STA Vendor: Google,\n"
                 f"     Associated AP: Cafe,\n"
                 f"     AP BSSID: {bssid},\n"
                 f"     AP Vendor: Cisco\n")


def events(lines, proto=None):
    proto = proto or GhostESPProtocol()
    return [ev for line in lines if (ev := proto.parse_line(line)) is not None]


def clients(lines, proto=None):
    return [ev for ev in events(lines, proto) if ev.event_type == "client_found"]


def test_a_listed_station_gives_one_client_with_its_fields() -> None:
    [first, second] = clients(listed_station(0) + listed_station(1, mac="AA:BB:CC:DD:EE:F1"))
    assert first.data == {"client_mac": "AA:BB:CC:DD:EE:F0", "station_index": 0, "vendor": "Apple",
                          "ap_ssid": "HomeNet", "ap_mac": AP_BSSID, "ap_vendor": "Espressif"}
    assert second.data["client_mac"] == "AA:BB:CC:DD:EE:F1"
    assert second.data["station_index"] == 1


def test_a_station_is_given_on_its_last_line_only() -> None:
    proto = GhostESPProtocol()
    *head, last = listed_station(0)
    assert [proto.parse_line(line) for line in head] == [None] * 4
    ev = proto.parse_line(last)
    assert ev is not None and ev.event_type == "client_found"


def test_a_new_station_gives_one_client() -> None:
    proto = GhostESPProtocol()
    lines = new_station()
    assert [proto.parse_line(line) for line in lines[:-1]] == [None] * 5
    ev = proto.parse_line(lines[-1])
    assert ev is not None and ev.event_type == "client_found"
    assert ev.data == {"client_mac": "12:34:56:78:9A:BC", "vendor": "Google", "ap_ssid": "Cafe",
                       "ap_mac": AP_BSSID, "ap_vendor": "Cisco"}


@pytest.mark.parametrize("station", [listed_station(2), new_station()], ids=["listed", "new"])
def test_a_station_carries_the_place_of_its_access_point(station) -> None:
    proto = GhostESPProtocol()
    [client] = clients(listed_ap(0, ssid="Other", bssid="00:11:22:33:44:55") + listed_ap(3)
                       + ["Scan complete"] + station, proto)
    assert client.data["index"] == 3


def test_a_station_of_the_access_point_in_the_first_place_carries_it() -> None:
    proto = GhostESPProtocol()
    [client] = clients(listed_ap(0) + listed_station(5), proto)
    assert client.data["index"] == 0


def test_three_probe_requests_make_no_station() -> None:
    proto = GhostESPProtocol()
    lines = listed_ap(3) + board(
        "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for Station:aa:bb:cc:dd:ee:ff\n"
        f"Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for AP BSSID:{AP_BSSID}\n"
        "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for AP Vendor:x\n")
    assert clients(lines, proto) == []


def test_station_lines_inside_probe_names_make_no_station() -> None:
    probe = "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for "
    lines = listed_ap(3) + [probe + line.strip() for line in listed_station(0)]
    assert clients(lines) == []


@pytest.mark.parametrize("gap", range(1, 5))
def test_any_line_between_ends_the_station(gap: int) -> None:
    lines = listed_station(0)
    lines.insert(gap, "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for x")
    assert clients(lines) == []


@pytest.mark.parametrize("swap", range(1, 4))
def test_the_lines_out_of_their_order_make_no_station(swap: int) -> None:
    lines = listed_station(0)
    lines[swap], lines[swap + 1] = lines[swap + 1], lines[swap]
    assert clients(lines) == []


@pytest.mark.parametrize("drop", range(1, 5))
def test_a_listed_station_missing_a_line_makes_no_station(drop: int) -> None:
    lines = listed_station(0)
    del lines[drop]
    assert clients(lines) == []


@pytest.mark.parametrize("drop", range(1, 6))
def test_a_new_station_missing_a_line_makes_no_station(drop: int) -> None:
    lines = new_station()
    del lines[drop]
    assert clients(lines) == []


def test_a_station_line_without_new_station_before_it_makes_no_station() -> None:
    assert clients(new_station()[1:]) == []


def test_new_station_inside_a_probe_name_begins_no_station() -> None:
    lines = new_station()
    lines[0] = "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for New Station:"
    assert clients(lines) == []


@pytest.mark.parametrize("line", ["Station: 12:34:56:78:9A:BC", "Station: 12:34:56:78:9A:BC, x"])
def test_a_new_station_address_line_more_or_less_than_the_board_prints_is_not_taken(
        line: str) -> None:
    lines = new_station()
    lines[1] = line
    assert clients(lines) == []


def test_a_line_between_new_station_and_its_station_line_ends_it() -> None:
    lines = new_station()
    lines.insert(1, "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for x")
    assert clients(lines) == []


@pytest.mark.parametrize("at, line", [
    (0, "[0] Station MAC: AA:BB:CC:DD:EE:F0, x"),
    (0, "[0] Station MAC: AA:BB:CC:DD:EE:F0"),
    (0, "x [0] Station MAC: AA:BB:CC:DD:EE:F0,"),
    (1, "Station Vendor: Apple"),
    (2, "Associated AP: HomeNet"),
    (3, f"AP BSSID: {AP_BSSID}, x"),
    (3, f"AP BSSID: {AP_BSSID}:00,"),
    (3, f"AP BSSID: {AP_BSSID}"),
    (4, "x AP Vendor: Espressif"),
])
def test_a_line_that_is_more_or_less_than_the_board_prints_is_not_taken(at: int, line: str) -> None:
    lines = listed_station(0)
    lines[at] = line
    assert clients(lines) == []


@pytest.mark.parametrize("at, line", [
    (2, "     STA Vendor: Google"),
    (4, f"     AP BSSID: {AP_BSSID}"),
])
def test_a_new_station_line_without_its_comma_is_not_taken(at: int, line: str) -> None:
    lines = new_station()
    lines[at] = line
    assert clients(lines) == []


def test_a_name_with_a_comma_in_it_is_kept_whole() -> None:
    [client] = clients(listed_station(0, ssid="Home, upstairs", vendor="Apple, Inc."))
    assert client.data["ap_ssid"] == "Home, upstairs"
    assert client.data["vendor"] == "Apple, Inc."


def test_a_station_and_an_access_point_in_a_row_each_give_their_own() -> None:
    kinds = [ev.event_type for ev in events(listed_ap(0) + listed_station(0))]
    assert kinds == ["ap_found", "client_found"]


def test_station_resolves_end_to_end_to_a_client_target() -> None:
    [client] = clients(listed_station(0))
    t = TargetIngestor._event_to_target(client, "COM4")
    assert t is not None
    assert t.mac == "AA:BB:CC:DD:EE:F0"
    assert "index" not in t.extra  # no AP position known, so no `select -a` action is offered
