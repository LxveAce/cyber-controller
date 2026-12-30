"""What each kind of line a GhostESP board prints gives the readers of event names and dicts:
the name, every key and the row in the target list. One line at least for each kind.
"""
from __future__ import annotations

import re

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

PORT = "COM4"


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


class Conn:
    """A connection that hands the ingestor the lines a test feeds it."""

    port = PORT
    is_connected = True

    def __init__(self) -> None:
        self._readers = []

    def on_line(self, callback) -> None:
        self._readers.append(callback)

    def remove_line_callback(self, callback) -> None:
        if callback in self._readers:
            self._readers.remove(callback)

    def feed(self, *lines: str) -> None:
        for line in lines:
            for reader in list(self._readers):
                reader(line)


class Route:
    """The old route of one port: what its observers were given, and the target list."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict]] = []
        self.pool = TargetPool(EventBus())
        self.ingestor = TargetIngestor(self.pool)
        self.ingestor.add_event_observer(
            lambda event, port: self.seen.append((event.event_type, dict(event.data))))
        self.conn = Conn()
        self.ingestor.attach(self.conn, GhostESPProtocol())

    def rows(self) -> list[dict]:
        return [{"type": row.target_type.value, "mac": row.mac, "ssid": row.ssid,
                 "rssi": row.rssi, "channel": row.channel, "encryption": row.encryption,
                 "extra": dict(row.extra)} for row in self.pool.all()]


@pytest.fixture
def route():
    route = Route()
    yield route
    route.ingestor.close()


C5_NETWORK = """\
[3] SSID: HomeNet,
     BSSID: B4:BF:E9:11:19:AD,
     RSSI: -21,
     Channel: 6,
     Band: 2.4GHz,
     Security: WPA2/WPA3
     PMF: Required (WPA3)
     Vendor: Espressif Inc.
"""
HOME = {"ssid": "HomeNet", "name_incomplete": False, "bssid": "B4:BF:E9:11:19:AD", "rssi": -21,
        "channel": 6, "encryption": "", "band": "", "run": 1, "index": 3}
BAND = {**HOME, "band": "2.4GHz"}
SECURITY = {**BAND, "encryption": "WPA2/WPA3"}
# What a sighting's dict holds of what the board did not give.
NOT_GIVEN = {"type": "", "name_incomplete": False, "label": "", "label_incomplete": False,
             "kind": "", "tracker": False}


def test_a_listed_network_is_given_again_with_each_later_field(route) -> None:
    route.conn.feed(*board(C5_NETWORK))

    assert route.seen == [("ap_found", data) for data in (
        HOME, BAND, SECURITY, SECURITY, SECURITY)]
    assert route.rows() == [{"type": "ap", "mac": "B4:BF:E9:11:19:AD", "ssid": "HomeNet",
                             "rssi": -21, "channel": 6, "encryption": "WPA2/WPA3",
                             "extra": {"index": 3, "run": 1}}]


def test_a_network_on_one_line_has_no_number(route) -> None:
    route.conn.feed("SSID: Coffee Shop | BSSID: aa:bb:cc:dd:ee:0f | CH: 11 | RSSI: -40")

    assert route.seen == [("ap_found", {"ssid": "Coffee Shop", "name_incomplete": False,
                                        "bssid": "AA:BB:CC:DD:EE:0F", "channel": 11,
                                        "rssi": -40, "encryption": "", "band": ""})]
    [row] = route.rows()
    assert (row["mac"].upper(), row["ssid"], row["rssi"], row["channel"], row["encryption"],
            row["extra"]) == ("AA:BB:CC:DD:EE:0F", "Coffee Shop", -40, 11, "", {})


def test_a_station_carries_the_place_of_its_network(route) -> None:
    route.conn.feed(*board(C5_NETWORK), *board(
        "[0] Station MAC: AA:BB:CC:DD:EE:F0,\n     Station Vendor: Apple,\n"
        "     Associated AP: HomeNet,\n     AP BSSID: B4:BF:E9:11:19:AD,\n"
        "     AP Vendor: Espressif\n"))

    assert route.seen[-1] == ("client_found", {
        "client_mac": "AA:BB:CC:DD:EE:F0", "station_index": 0, "vendor": "Apple",
        "ap_ssid": "HomeNet", "ap_mac": "B4:BF:E9:11:19:AD", "ap_vendor": "Espressif",
        "index": 3})
    client = route.rows()[-1]
    assert (client["type"], client["extra"]) == (
        "client", {"index": 3, "ap_mac": "b4:bf:e9:11:19:ad"})


def test_a_handshake_and_a_portals_capture_keep_their_keys(route) -> None:
    route.conn.feed("Handshake found!", "AP=b4:bf:e9:11:19:ad", "Pair=M1/M2",
                    "Captured password: hunter2")

    assert route.seen == [
        ("handshake_captured", {"ap_mac": "b4:bf:e9:11:19:ad", "pair": "M1/M2",
                                "bssid": "b4:bf:e9:11:19:ad"}),
        ("capture", {"type": "password", "value": "hunter2"})]
    assert route.rows() == []


def test_a_bluetooth_device_on_one_line(route) -> None:
    route.conn.feed("BLE Device: aa:bb:cc:dd:ee:f2 Name: Watch RSSI: -48")

    assert route.seen == [
        ("ble_found", {**NOT_GIVEN, "mac": "AA:BB:CC:DD:EE:F2", "name": "Watch",
                       "rssi": -48})]
    [row] = route.rows()
    assert (row["type"], row["mac"].upper(), row["ssid"], row["rssi"], row["extra"]) == (
        "ble", "AA:BB:CC:DD:EE:F2", "Watch", -48, {})


def test_a_flipper_and_an_airtag(route) -> None:
    route.conn.feed("[0] White Flipper Found:", "     MAC: AA:BB:CC:DD:EE:F0,",
                    "     Name: Flipper Zynq,", "     RSSI: -60 dBm",
                    "[1] AirTag Found (Total: 3)", "     MAC: AA:BB:CC:DD:EE:F1,",
                    "     RSSI: -55 dBm (Near),")

    assert route.seen == [
        ("ble_found", {**NOT_GIVEN, "kind": "flipper", "mac": "AA:BB:CC:DD:EE:F0",
                       "name": "Flipper Zynq", "rssi": -60}),
        ("ble_found", {**NOT_GIVEN, "kind": "airtag", "mac": "AA:BB:CC:DD:EE:F1",
                       "rssi": -55})]
    assert [(row["type"], row["mac"].upper(), row["ssid"], row["rssi"], row["extra"])
            for row in route.rows()] == [
        ("ble", "AA:BB:CC:DD:EE:F0", "Flipper Zynq", -60, {}),
        ("ble", "AA:BB:CC:DD:EE:F1", "", -55, {})]


def test_the_echo_of_a_command_the_app_wrote(route) -> None:
    route.ingestor.note_command_writing(PORT, "beaconadd Cafe")
    route.conn.feed("ghost> beaconadd Cafe")

    assert route.seen == [("command_echo", {"command": "beaconadd Cafe"})]


def test_names_from_the_air_are_marked_until_they_have_passed(route) -> None:
    route.conn.feed("SSIDs (1): Cafe", "BSSID: aa:bb:cc:dd:ee:ff,")

    assert route.seen == [
        ("info", {"message": "SSIDs (1): Cafe", "names_from_the_air": True}),
        ("info", {"message": "BSSID: aa:bb:cc:dd:ee:ff,", "names_from_the_air": True})]


@pytest.mark.parametrize("line, name, data", [
    ("Probe from aa:bb:cc:dd:ee:ff for 'Home'", "probe_request",
     {"mac": "aa:bb:cc:dd:ee:ff", "ssid": "Home"}),
    ("Deauth detected from AA:BB:CC:DD:EE:FF", "deauth_detected",
     {"bssid": "AA:BB:CC:DD:EE:FF"}),
    ("Beacon flood on channel 6", "beacon_flood", {}),
    ("Evil Portal Started", "evil_portal", {"action": "started"}),
    ("GPS: Lat=37.7749 Lon=-122.4194", "gps_fix", {"lat": 37.7749, "lon": -122.4194}),
    ("SD: mounted ", "sd_event", {"message": "mounted"}),
    ("Error: no card", "error", {"message": "no card"}),
    ("[GhostESP] ready", "status", {"message": "ready"}),
    ("Name: Forged,", "info", {"message": "Name: Forged,"}),
    ("Scan complete", "info", {"message": "Scan complete"}),
], ids=["probe", "deauth", "beacon flood", "portal", "gps", "card", "error", "status",
        "a row with a name", "any other line"])
def test_a_line_of_its_own_gives_its_name_and_its_keys(route, line, name, data) -> None:
    route.conn.feed(line)

    assert route.seen == [(name, data)]
    assert route.rows() == []
