"""What a nearby network or device calls itself changes only the name in its row. It gives the
row no other kind, address or signal, and it does not pass for a line of the board's own.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol

AP, OTHER, BLE = "AA:BB:CC:DD:EE:FF", "11:22:33:44:55:66", "DE:AD:BE:EF:00:01"
STATION, STATION_AP = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"
BANNER = "ESP32-DIV serial/1 fork=1.0.0 base=v3.2 caps=0x7"
#: A name that reads as a whole network row. The board's own fields follow it.
ROW_NAME = f"AP: SSID=x BSSID={OTHER} CH=1 RSSI=-1"


def read(firmware: str, line: str) -> tuple[str, dict]:
    event = get_protocol(firmware).parse_line(line)
    return event.event_type, event.data


def has(line: str, kind: str, firmware: str = "esp32-div", **said) -> None:
    """*line* reads as *kind* and says all of *said*."""
    event_type, data = read(firmware, line)
    assert (event_type, {key: data.get(key) for key in said}) == (kind, said)


# The first of each group is a plain name, and only the name differs in the rest.
@pytest.mark.parametrize("name", [
    "tag", ROW_NAME, "RSSI=-1 tag", "tag RSSI=-1 end", "tag RSSI=-1"])
def test_a_bluetooth_row_keeps_the_signal_the_board_printed(name):
    has(f"[BLE] Device: MAC={BLE} Name={name} RSSI=-60", "ble_found",
        mac=BLE, name=name, rssi=-60)


NETWORK_NAMES = [
    "cafe", f"Device: {BLE} x", f"cafe Device: {BLE} x", f"[BLE] DEV: {BLE} x RSSI=-1",
    f"STA: MAC={BLE} BSSID={OTHER} RSSI=-1", f"Client: {BLE} AP: {OTHER} RSSI: -1"]


@pytest.mark.parametrize("name", [
    *NETWORK_NAMES, f"x BSSID={OTHER} CH=1 RSSI=-1", f"x BSSID={OTHER} CH=1 RSSI=-1 ENC=OPEN y"])
def test_a_network_row_keeps_what_the_board_printed(name):
    has(f"[WiFi] AP: SSID={name} BSSID={AP} CH=6 RSSI=-40 ENC=WPA2", "ap_found",
        ssid=name, bssid=AP, channel=6, rssi=-40, encryption="WPA2", index=0)


@pytest.mark.parametrize("name", [
    *NETWORK_NAMES, f"x | BSSID: {OTHER} | CH: 1 | RSSI: -1",
    f"x | BSSID: {OTHER} | CH: 1 | RSSI: -1 | ENC: OPEN | y"])
def test_a_network_row_in_bars_keeps_what_the_board_printed(name):
    has(f"SSID: {name} | BSSID: {AP} | CH: 6 | RSSI: -40 | ENC: WPA2", "ap_found",
        ssid=name, bssid=AP, channel=6, rssi=-40, encryption="WPA2", index=0)


@pytest.mark.parametrize("line", [
    f"SSID: | BSSID: {AP} | CH: 6 | RSSI: -40", f"SSID:  | BSSID: {AP} | CH: 6 | RSSI: -40",
    f"[WiFi] AP: SSID=  BSSID={AP} CH=6 RSSI=-40"])
def test_a_network_that_hides_its_name_is_still_listed(line):
    has(line, "ap_found", ssid="", bssid=AP, channel=6, rssi=-40)


@pytest.mark.parametrize("line", [
    f"[BLE] DEV: {BLE}   RSSI=-60", f"[BLE] DEV: MAC={BLE} Name=  RSSI=-60"])
def test_a_bluetooth_device_without_a_name_is_still_listed(line):
    has(line, "ble_found", mac=BLE, name="", rssi=-60)


@pytest.mark.parametrize("row", [
    ROW_NAME, f"SSID: x | BSSID: {OTHER} | CH: 1 | RSSI: -1",
    f"STA: MAC={BLE} BSSID={OTHER} RSSI=-1", f"Client: {BLE} AP: {OTHER} RSSI: -1",
    f"Device: {BLE} x RSSI=-1"])
def test_a_status_line_that_quotes_a_row_lists_nothing(row):
    parser = get_protocol("esp32-div")
    status = parser.parse_line(f"[DIV] last seen {row}")
    assert (status.event_type, status.data) == ("status", {"message": f"last seen {row}"})
    network = parser.parse_line(f"[WiFi] AP: SSID=cafe BSSID={AP} CH=6 RSSI=-40")
    assert (network.data["bssid"], network.data["index"]) == (AP, 0)


@pytest.mark.parametrize("name", [
    f"[PMKID] {OTHER} aa", "[PKT] 9 frames", "[2.4G] CH=4 RSSI=-1", "[NRF] aa", "[ERR] no card",
    "Error: no card", "[DIV] ready", "[WiFi] scan", "[BLE] scan"])
def test_a_portal_name_that_holds_a_tag_is_plain_text(name):
    line = f"SSID: {name}"
    assert read("esp32-div", line) == ("info", {"message": line})


def test_a_capture_line_is_still_a_capture():
    assert read("esp32-div", f"[PMKID] {AP} deadbeefcafe") == (
        "pmkid_captured", {"bssid": AP, "pmkid": "deadbeefcafe"})


READ_ONE = """
import sys, time
from src.protocols import get_protocol
parser, line = get_protocol("esp32-div"), sys.argv[1] + sys.argv[2] * int(sys.argv[3]) + "x"
began = time.process_time()
parser.parse_line(line)
print(time.process_time() - began)
"""


@pytest.mark.parametrize("start, run, times", [
    ("SSID: ", " ", 2_000),
    ("SSID: ", " ", 65_000),
    ("SSID: ", "| ", 32_500),
    ("[WiFi] AP: SSID=", " ", 65_000),
    (f"[BLE] DEV: MAC={BLE} Name=", " ", 65_000),
    (f"[BLE] DEV: MAC={BLE} ", " ", 65_000),
])
def test_a_long_line_does_not_hold_up_the_board(start, run, times):
    # A pattern that is retrying cannot be stopped from a thread, so the line is read in a
    # process that can be. The processor time is the reader's own, however busy the machine is.
    done = subprocess.run([sys.executable, "-c", READ_ONE, start, run, str(times)],
                          capture_output=True, text=True, timeout=60, check=True)
    assert float(done.stdout) < 1


SERIAL_NAMES = ["ESP32-DIV", "ESP32-DIV serial/1", "ESP32-DIV serial/1 x"]


# This form keeps one word of a name.
@pytest.mark.parametrize("name", SERIAL_NAMES)
def test_a_serial_network_named_like_the_banner_is_a_network(name):
    has(f"AP idx=3 ssid={name} bssid={STATION} ch=6 rssi=-40 enc=WPA2", "ap_found",
        "esp32-div-serial", ssid="ESP32-DIV", bssid=STATION, channel=6, rssi=-40,
        encryption="WPA2", index=3)


@pytest.mark.parametrize("name", SERIAL_NAMES)
def test_a_serial_device_named_like_the_banner_is_a_device(name):
    has(f"BLE idx=1 mac={BLE} name={name} rssi=-60", "ble_found", "esp32-div-serial",
        mac=BLE, name="ESP32-DIV", rssi=-60)


@pytest.mark.parametrize("line", [
    f"AP idx=3 ssid=ESP32-DIV serial/1 bssid={STATION} ch=6 rssi=-40 enc=WPA2",
    f"BLE idx=1 mac={BLE} name=ESP32-DIV serial/1 rssi=-60",
    "0 | -40 | ESP32-DIV serial/1"])
def test_a_name_like_the_banner_does_not_identify_the_board(line):
    assert get_protocol("esp32-div-serial").identify(line) is False


def test_the_banner_is_still_status_and_names_the_board():
    assert read("esp32-div-serial", BANNER) == ("status", {"message": BANNER})
    assert get_protocol("esp32-div-serial").identify(f"  {BANNER}\r\n")


@pytest.mark.parametrize("stray", ["", "=x "])
def test_a_word_without_a_key_changes_no_field_of_a_station(stray):
    has(f"STA idx=1 {stray}mac={STATION} ap={STATION_AP} rssi=-40 mac={OTHER}", "client_found",
        "esp32-div-serial", client_mac=STATION, ap_mac=STATION_AP, rssi=-40)


@pytest.mark.parametrize("stray", ["", "=x "])
def test_a_word_without_a_key_changes_no_field_of_a_capture(stray):
    has(f"PMKID {stray}bssid={STATION} pmkid=aa bssid={OTHER}", "pmkid_captured",
        "esp32-div-serial", bssid=STATION, pmkid="aa")


def test_a_serial_network_with_an_empty_name_is_a_blank_name():
    has(f"AP idx=3 ssid= bssid={STATION} ch=6 rssi=-40 enc=WPA2", "ap_found",
        "esp32-div-serial", ssid="", bssid=STATION, channel=6, rssi=-40, encryption="WPA2")


class FakeConnection:
    """A connection as far as the ingestor uses one. It opens no port."""

    is_connected = True
    port = "SYNTHETIC_DIV"

    def __init__(self) -> None:
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)


@pytest.mark.parametrize("firmware, line, listed", [
    ("esp32-div", f"[BLE] Device: MAC={BLE} Name={ROW_NAME} RSSI=-60",
     ("ble", BLE.lower(), ROW_NAME, -60)),
    ("esp32-div", f"[WiFi] AP: SSID=Device: {BLE} x BSSID={AP} CH=6 RSSI=-40",
     ("ap", AP, f"Device: {BLE} x", -40)),
    ("esp32-div-serial",
     f"AP idx=3 ssid=ESP32-DIV serial/1 bssid={STATION} ch=6 rssi=-40 enc=WPA2",
     ("ap", STATION, "ESP32-DIV", -40)),
    ("esp32-div-serial", f"BLE idx=1 mac={BLE} name=ESP32-DIV serial/1 rssi=-60",
     ("ble", BLE.lower(), "ESP32-DIV", -60)),
])
def test_the_target_list_shows_the_row_the_board_printed(firmware, line, listed):
    pool, connection = TargetPool(EventBus()), FakeConnection()
    ingestor = TargetIngestor(pool)
    try:
        ingestor.attach(connection, get_protocol(firmware))
        for callback in list(connection.callbacks):
            callback(line)
    finally:
        ingestor.close()
    assert [(row.target_type.value, row.mac, row.ssid, row.rssi) for row in pool.all()] == [listed]
