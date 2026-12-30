"""What the pool and the observers are given for each kind of line the two ESP32-DIV parsers
read, as the name, the dict and the row they get. Each list is written out in full, so a
change to what either reader is told shows here as a changed line.
"""
from __future__ import annotations

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol

PORT = "SYNTHETIC_DIV"
AP, OTHER, STATION, BLE = ("02:00:00:00:00:0A", "02:00:00:00:00:0B", "02:00:00:00:00:0C",
                           "02:00:00:00:00:0D")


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

    def feed(self, line: str) -> None:
        for callback in list(self.callbacks):
            callback(line)


def through(firmware: str, *lines: str) -> tuple[list, list]:
    """What an observer was handed for *lines*, and the rows the pool then holds."""
    pool, seen, connection = TargetPool(EventBus()), [], FakeConnection()
    ingestor = TargetIngestor(pool)
    try:
        ingestor.add_event_observer(
            lambda event, port: seen.append((event.event_type, dict(event.data))))
        ingestor.attach(connection, get_protocol(firmware))
        for line in lines:
            connection.feed(line)
    finally:
        ingestor.close()
    return seen, [dict(kind=row.target_type.value, mac=row.mac, name=row.ssid, rssi=row.rssi,
                       channel=row.channel, security=row.encryption, port=row.device_source,
                       extra=row.extra) for row in pool.all()]


def row(kind: str, mac: str, name: str = "", rssi: int = 0, channel: int = 0,
        security: str = "", **extra) -> dict:
    return dict(kind=kind, mac=mac, name=name, rssi=rssi, channel=channel, security=security,
                port=PORT, extra=extra)


#: What a record always says of a network and of a Bluetooth device, though the line does not.
AP_BLANKS = {"name_incomplete": False, "band": ""}
BLE_BLANKS = {"type": "", "name_incomplete": False, "label": "", "label_incomplete": False,
              "kind": "", "tracker": False}

STOCK = [
    (f"[WiFi] AP: SSID=Coffee Shop BSSID={AP} CH=6 RSSI=-40 ENC=WPA2", "ap_found",
     {"ssid": "Coffee Shop", "bssid": AP, "channel": 6, "rssi": -40, "encryption": "WPA2",
      "run": 1, "index": 0, **AP_BLANKS}),
    (f"SSID: Second | BSSID: {OTHER} | CH: 11 | RSSI: -71", "ap_found",
     {"ssid": "Second", "bssid": OTHER, "channel": 11, "rssi": -71, "encryption": "",
      "run": 1, "index": 1, **AP_BLANKS}),
    (f"[WiFi] STA: MAC={STATION} BSSID={AP} RSSI=-50", "client_found",
     {"client_mac": STATION, "ap_mac": AP, "rssi": -50, "run": 1, "index": 0}),
    (f"[BLE] DEV: MAC={BLE} Name=My Watch RSSI=-60", "ble_found",
     {"mac": BLE, "name": "My Watch", "rssi": -60, **BLE_BLANKS}),
    (f"[PMKID] {AP} deadbeefcafe", "pmkid_captured", {"bssid": AP, "pmkid": "deadbeefcafe"}),
    (f"Handshake captured from {AP}", "handshake_captured", {"bssid": AP}),
    (f"Deauth sent {AP}", "deauth_sent", {"target": AP}),
    ("Deauth attack", "deauth_sent", {"target": ""}),
    ("Beacon spam running", "beacon_flood", {}),
    ("[PKT] 120 frames", "packet", {"info": "120 frames"}),
    ("[PKT]", "packet", {"info": ""}),
    ("[2.4G] CH=40 RSSI=-88", "spectrum", {"channel": 40, "rssi": -88}),
    # The 2.4 GHz radio numbers its channels from 0.
    ("[2.4G] CH=0 RSSI=-90", "spectrum", {"channel": 0, "rssi": -90}),
    ("[NRF] payload aa bb", "nrf_data", {"message": "payload aa bb"}),
    ("ESP32-DIV v1.5.0", "version", {"version": "1.5.0"}),
    ("Saved /capture.pcap", "save", {"message": "/capture.pcap"}),
    ("[ERR] no card", "error", {"message": "no card"}),
    ("[DIV] ready", "status", {"message": "ready"}),
    ("[WiFi] scan started", "status", {"message": "scan started"}),
    ("[BLE] scan stopped", "status", {"message": "scan stopped"}),
    ("free heap 180000", "info", {"message": "free heap 180000"}),
]
STOCK_ROWS = [
    row("ap", AP, "Coffee Shop", -40, 6, "WPA2", run=1, index=0),
    row("ap", OTHER, "Second", -71, 11, run=1, index=1),
    row("client", STATION, rssi=-50, index=0, ap_mac=AP.lower()),
    row("ble", BLE.lower(), "My Watch", -60),
]

BANNER = "ESP32-DIV serial/1 fork=1.0.0 base=v3.2 caps=0x7"
SERIAL = [
    (BANNER, "status", {"message": BANNER}),
    (f"AP idx=3 ssid=Cafe bssid={AP} ch=11 rssi=-52 enc=WPA2", "ap_found",
     {"ssid": "Cafe", "bssid": AP, "channel": 11, "rssi": -52, "encryption": "WPA2",
      "run": 1, "index": 3, **AP_BLANKS}),
    (f"STA idx=1 mac={STATION} ap={AP} rssi=-60", "client_found",
     {"client_mac": STATION, "ap_mac": AP, "rssi": -60, "run": 1, "index": 1}),
    (f"BLE idx=0 mac={BLE} name=Watch rssi=-44", "ble_found",
     {"mac": BLE, "name": "Watch", "rssi": -44, **BLE_BLANKS}),
    (f"PMKID bssid={AP} pmkid=deadbeefcafe", "pmkid_captured",
     {"bssid": AP, "pmkid": "deadbeefcafe"}),
    (f"EAPOL bssid={AP} sta={STATION} msg=2", "handshake_captured", {"bssid": AP}),
    (f"ATTACK verb=deauth state=start target={AP}", "deauth_sent", {"target": AP}),
    ("ATTACK verb=deauth state=start", "deauth_sent", {"target": ""}),
    ("ATTACK verb=deauth state=stop target=all", "info",
     {"message": "ATTACK verb=deauth state=stop target=all"}),
    ("PKT type=beacon n=12", "packet", {"info": "type=beacon n=12"}),
    ("JAM state=stub reason=owner-completes", "info",
     {"message": "JAM state=stub reason=owner-completes"}),
]
SERIAL_ROWS = [
    row("ap", AP, "Cafe", -52, 11, "WPA2", run=1, index=3),
    row("client", STATION, rssi=-60, index=1, ap_mac=AP.lower()),
    row("ble", BLE.lower(), "Watch", -44),
]


@pytest.mark.parametrize("firmware, corpus, rows", [
    ("esp32-div", STOCK, STOCK_ROWS), ("esp32-div-serial", SERIAL, SERIAL_ROWS)])
def test_each_kind_of_line_gives_the_same_name_dict_and_rows(firmware, corpus, rows):
    seen, held = through(firmware, *(line for line, _name, _data in corpus))
    assert seen == [(name, data) for _line, name, data in corpus]
    assert held == rows


@pytest.mark.parametrize("line, given, rows", [
    # The network's name holds an address and a number of its own.
    (f"AP idx=3 bssid={AP} ch=6 rssi=-40 enc=WPA2 ssid=cafe idx=0 bssid={OTHER}",
     [("ap_found", {"ssid": "cafe", "bssid": AP, "channel": 6, "rssi": -40,
                    "encryption": "WPA2", "run": 1, "index": 3, **AP_BLANKS})],
     [row("ap", AP, "cafe", -40, 6, "WPA2", run=1, index=3)]),
    ("AP ssid=x", [], []),
    # A row with a number and no address keeps what it says of the network's security.
    ("AP idx=5 ssid=x ch=6 rssi=-40 enc=WPA2",
     [("ap_found", {"ssid": "x", "said_bssid": "", "name_incomplete": False, "channel": 6,
                    "rssi": -40, "encryption": "WPA2", "run": 1, "index": 5})],
     [row("ap", f"idx:{PORT}:5", "x", -40, 6, "WPA2", run=1, index=5, said_bssid="")]),
    (f"AP idx=4 ssid=x bssid={AP.lower()} ch=0 rssi=-200 enc=",
     [("ap_found", {"ssid": "x", "bssid": AP, "encryption": "", "run": 1, "index": 4,
                    **AP_BLANKS})],
     [row("ap", AP, "x", run=1, index=4)]),
])
def test_a_serial_row_that_is_short_or_carries_a_misleading_name(line, given, rows):
    assert through("esp32-div-serial", line) == (given, rows)
