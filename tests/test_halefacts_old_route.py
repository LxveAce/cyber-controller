"""What an observer and the target list are given for each kind of line a HaleHound and a BW16
print. The literal lists hold the names and the keys the readers of the old route use.
"""
from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol

PORT = "SYNTHETIC_OLD"


class FakeConnection:
    """A connection as far as the ingestor uses one. It opens no port."""

    is_connected = True
    port = PORT

    def __init__(self) -> None:
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)


def old_route(parser, lines) -> tuple[list[tuple], list[tuple]]:
    """What an observer is handed for *lines*, and the rows the target list then holds."""
    seen, connection, pool = [], FakeConnection(), TargetPool(EventBus())
    ingestor = TargetIngestor(pool)
    try:
        ingestor.add_event_observer(
            lambda event, port: seen.append((event.event_type, dict(event.data))))
        ingestor.attach(connection, parser)
        for line in lines:
            for callback in list(connection.callbacks):
                callback(line)
    finally:
        ingestor.close()
    rows = [(row.target_type.value, row.mac, row.ssid, row.rssi, row.channel, row.encryption,
             row.extra) for row in pool.all()]
    return seen, rows


# What a record gives the old route for a field the board's line has no word for.
AP_EMPTY = {"name_incomplete": False, "encryption": "", "band": ""}
BLE_EMPTY = {"type": "", "name_incomplete": False, "label": "", "label_incomplete": False,
             "kind": "", "tracker": False}

HALEHOUND = [
    ("[WIFI] SSID: HomeNet | BSSID: aa:bb:cc:dd:ee:01 | CH: 6 | RSSI: -42 | ENC: WPA2",
     "ap_found", {"ssid": "HomeNet", "bssid": "AA:BB:CC:DD:EE:01", "channel": 6, "rssi": -42,
                  **AP_EMPTY}),
    ("[WIFI_STA] MAC: AA:BB:CC:DD:EE:02 | RSSI: -55 | AP_BSSID: 11:22:33:44:55:66",
     "client_found", {"client_mac": "AA:BB:CC:DD:EE:02", "rssi": -55}),
    ("[BLE] Name: Watch | ADDR: AA:BB:CC:DD:EE:03 | RSSI: -60 | Type: Random",
     "ble_found", {"name": "Watch", "mac": "AA:BB:CC:DD:EE:03", "rssi": -60, **BLE_EMPTY}),
    # No radio reads a signal of -200.
    ("[BLE] Name: Far | ADDR: AA:BB:CC:DD:EE:04 | RSSI: -200 | Type: Random",
     "ble_found", {"name": "Far", "mac": "AA:BB:CC:DD:EE:04", **BLE_EMPTY}),
    ("[SUBGHZ] Freq: 315.00MHz | Mod: ASK | Data: AA BB CC DD | RSSI: -30",
     "subghz_found", {"frequency": "315.00MHz", "modulation": "ASK", "data": "AA BB CC DD",
                      "rssi": -30}),
    ("[SUBGHZ] Freq: 433.92 MHz | Mod: FSK | Data: 01 02",
     "subghz_found", {"frequency": "433.92 MHz", "modulation": "FSK", "data": "01 02"}),
    ("[NFC] UID: 04:AB:CD:EF:12:34:56 | ATQA: 0044 | SAK: 00 | Type: NTAG215",
     "nfc_found", {"uid": "04:AB:CD:EF:12:34:56", "nfc_type": "", "atqa": "0044", "sak": "00"}),
    ("[NRF24] Channel: 76 | Addr: AA:BB:CC:DD:EE | Payload: 48656C6C6F",
     "nrf24_found", {"channel": 76, "addr": "AA:BB:CC:DD:EE", "payload": "48656C6C6F"}),
    ("[MOUSEJACK] Device: Logitech | Addr: AA:BB:CC:DD:EE | Type: Mouse",
     "mousejack", {"device": "Logitech", "addr": "AA:BB:CC:DD:EE", "device_type": "Mouse"}),
    ("[IOT] IP: 192.168.1.50 | MAC: aa:bb:cc:dd:ee:05 | Service: HTTP | Port: 80",
     "iot_found", {"ip": "192.168.1.50", "mac": "aa:bb:cc:dd:ee:05", "service": "HTTP"}),
    ("[GUARDIAN] ROGUE AP: EvilTwin | BSSID: AA:BB:CC:DD:EE:06 | CH: 11 | RSSI: -30",
     "rogue_ap", {"ssid": "EvilTwin", "bssid": "AA:BB:CC:DD:EE:06", "channel": 11, "rssi": -30,
                  **AP_EMPTY}),
    ("HaleHound booting", "info", {"message": "HaleHound booting"}),
]

HALEHOUND_ROWS = [
    ("ap", "AA:BB:CC:DD:EE:01", "HomeNet", -42, 6, "", {}),
    ("client", "AA:BB:CC:DD:EE:02", "", -55, 0, "", {}),
    ("ble", "aa:bb:cc:dd:ee:03", "Watch", -60, 0, "", {}),
    ("ble", "aa:bb:cc:dd:ee:04", "Far", 0, 0, "", {}),
    ("subghz", "315.00MHz:ASK:AA BB CC DD", "ASK", -30, 0, "",
     {"data": "AA BB CC DD", "frequency": "315.00MHz"}),
    ("subghz", "433.92 MHz:FSK:01 02", "FSK", 0, 0, "",
     {"data": "01 02", "frequency": "433.92 MHz"}),
    ("nfc", "04:AB:CD:EF:12:34:56", "00", 0, 0, "", {"atqa": "0044", "sak": "00"}),
    ("ap", "AA:BB:CC:DD:EE:06", "EvilTwin", -30, 11, "", {"rogue": True}),
]


def test_what_a_halehound_line_gives_an_observer_and_the_target_list():
    seen, rows = old_route(get_protocol("halehound"), [line for line, _, _ in HALEHOUND])
    assert seen == [(name, data) for _, name, data in HALEHOUND]
    assert rows == HALEHOUND_ROWS


BROKEN = {"reason": "broken", "numbers": [], "names": []}
OUTSIDE = {"reason": "outside", "numbers": [], "names": []}

BW16 = [
    ("rltk_wlan_init", "info", {"message": "rltk_wlan_init"}),
    ("OK", "status", {"ok": True}),
    ("ok: scanning", "status", {"ok": True, "message": "scanning"}),
    ("ERROR: invalid index", "status", {"ok": False, "message": "invalid index"}),
    ("[ERROR] Unknown command: AT", "status",
     {"ok": False, "tag": "ERROR", "message": "Unknown command: AT"}),
    ("[error]", "status", {"ok": False, "tag": "ERROR"}),
    ("[SYS]", "info", {"tag": "SYS"}),
    ("[SCAN] Starting...", "info", {"tag": "SCAN", "message": "Starting..."}),
    ("7: Early (CH 1, RSSI -40)", "ap_found",
     {"index": 7, "ssid": "Early", "channel": 1, "rssi": -40, "run": None, "doubt": [OUTSIDE]}),
    ("AT+SCAN", None, None),
    ("[SCAN] Results:", "info", {"tag": "SCAN", "message": "Results:"}),
    ("0: Home (CH 1, RSSI -42)", "ap_found",
     {"index": 0, "ssid": "Home", "channel": 1, "rssi": -42, "run": 1}),
    ("1: Cut", "scan_doubt", {"run": 1, "doubt": [BROKEN]}),
    ("[2] Fork  ch:44  -46dBm  AA:BB:CC:DD:EE:FF", "ap_found",
     {"index": 2, "ssid": "Fork", "said_bssid": "AA:BB:CC:DD:EE:FF", "channel": 44, "rssi": -46,
      "run": 1, "doubt": [BROKEN]}),
    ("still inside the list", "info", {"message": "still inside the list"}),
    ("[SCAN] Complete.", "info", {"tag": "SCAN", "message": "Complete."}),
]

BW16_ROWS = [
    ("ap", f"idx:{PORT}:7", "Early", -40, 1, "", {"index": 7, "run": None, "doubt": [OUTSIDE]}),
    ("ap", f"idx:{PORT}:0", "Home", -42, 1, "", {"index": 0, "run": 1, "doubt": [BROKEN]}),
    ("ap", f"idx:{PORT}:2", "Fork", -46, 44, "",
     {"index": 2, "run": 1, "doubt": [BROKEN], "said_bssid": "AA:BB:CC:DD:EE:FF"}),
]


class Noted:
    """A BW16 parser that takes the line ``AT+SCAN`` as the app writing that command."""

    def __init__(self, parser) -> None:
        self._parser = parser
        self.protocol_name = parser.protocol_name

    def parse_line(self, line: str):
        if line == "AT+SCAN":
            self._parser.note_command(line)
            return None
        return self._parser.parse_line(line)


def test_what_a_bw16_line_gives_an_observer_and_the_target_list():
    seen, rows = old_route(Noted(get_protocol("bw16")), [line for line, _, _ in BW16])
    assert seen == [(name, data) for _, name, data in BW16 if name is not None]
    assert rows == BW16_ROWS
