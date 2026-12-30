"""The two ESP32-DIV parsers give records. A row keeps the address and the number the board
printed whatever the network calls itself, and a number the board did not give is not 0.
"""
from __future__ import annotations

import dataclasses
import logging

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.observe.bridge import typed
from src.core.observe.feed import AtClose
from src.core.serial_handler import _CappedLine
from src.core.target_ingest import TargetIngestor
from src.protocols import esp32_div, events, get_protocol
from src.protocols.base import ParsedEvent
from src.protocols.events import (
    ApListed,
    ApSeen,
    BleSeen,
    ClientSeen,
    Event,
    LineKind,
    Mac,
    TextLine,
)

A, B, C, D = (Mac(f"02:00:00:00:00:0{digit}") for digit in "ABCD")
STOCK, SERIAL = "esp32-div", "esp32-div-serial"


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


def published(firmware: str, *lines: str) -> list[Event]:
    """What a listener on the ingestor's feed is handed for *lines*."""
    got, connection = [], FakeConnection()
    ingestor = TargetIngestor(TargetPool(EventBus()))
    try:
        ingestor.feed.on(lambda event, heard: got.append(event), Event, name="a test's mailbox",
                         queue=256, at_close=AtClose.DROP)
        ingestor.attach(connection, get_protocol(firmware))
        for line in lines:
            for callback in list(connection.callbacks):
                callback(line)
        assert ingestor.feed.idle(10.0), "the mailbox never emptied"
    finally:
        ingestor.close()
    return got


def fields(made: Event) -> dict:
    return {field.name: getattr(made, field.name) for field in dataclasses.fields(made)}


def places(protocol, *lines: str) -> list[tuple]:
    rows = [protocol.parse_line(line) for line in lines]
    return [(row.run, row.number) for row in rows]


def test_a_name_that_holds_an_address_and_a_number_writes_neither_of_its_rows():
    row = get_protocol(SERIAL).parse_line(
        "AP idx=3 bssid=AA:BB:CC:DD:EE:01 ch=6 rssi=-40 enc=WPA2 ssid=cafe idx=0 "
        "bssid=11:22:33:44:55:66")
    assert (type(row), row.address, row.number) == (ApSeen, "AA:BB:CC:DD:EE:01", 3)
    assert (row.name, row.channel, row.rssi, row.auth) == ("cafe", 6, -40, "WPA2")


def test_a_name_printed_between_the_fields_writes_none_of_them():
    # The serial form's own description of a row puts the name here.
    row = get_protocol(SERIAL).parse_line(
        f"AP idx=3 ssid=x idx=0 bssid={B} ch=1 rssi=-1 enc=OPEN bssid={A} ch=6 rssi=-40 enc=WPA2")
    assert fields(row) == dict(address=A, name="x", name_incomplete=False, channel=6, rssi=-40,
                               auth="WPA2", band="", rogue=False, run=1, number=3)
    device = get_protocol(SERIAL).parse_line(f"BLE idx=0 mac={D} name=x mac={B} rssi=-1 rssi=-44")
    assert (device.address, device.name, device.rssi) == (D, "x", -44)


def test_a_repeated_key_never_replaces_the_first_in_a_line_with_no_name():
    protocol = get_protocol(SERIAL)
    station = protocol.parse_line(f"STA idx=1 mac={C} ap={A} rssi=-60 mac={B} idx=7 ap={B}")
    assert (station.address, station.ap, station.number) == (C, A, 1)
    assert protocol.parse_line(f"PMKID bssid={A} pmkid=aa bssid={B}").data["bssid"] == A
    assert protocol.parse_line(
        f"ATTACK verb=deauth state=start target={A} target={B}").target == A


def test_a_row_with_no_number_and_no_address_is_no_row_and_the_log_says_so_once(caplog):
    protocol = get_protocol(SERIAL)
    with caplog.at_level(logging.WARNING):
        for line in ("AP ssid=x", "AP ssid=PRIVATE", "STA idx=1 rssi=-4", "STA mac=zz",
                     "BLE name=PRIVATE", "BLE idx=2 name=x"):
            assert protocol.parse_line(line) is None
    said = [entry.getMessage() for entry in caplog.records]
    assert len(said) == 3 and "PRIVATE" not in "".join(said)


def test_a_reading_the_board_did_not_give_is_none():
    protocol = get_protocol(SERIAL)
    seen = protocol.parse_line(f"AP ssid=x bssid={A}")
    assert (seen.channel, seen.rssi, seen.run, seen.number) == (None, None, None, None)
    station = protocol.parse_line(f"STA mac={C}")
    assert (station.ap, station.rssi, station.run, station.number) == (None, None, None, None)
    assert protocol.parse_line(f"BLE mac={D} name=x").rssi is None
    assert "index" not in seen.data and "rssi" not in seen.data


def test_a_numbered_row_with_no_address_is_a_listed_one():
    row = get_protocol(SERIAL).parse_line("AP idx=5 ssid=x ch=6 rssi=-40")
    assert fields(row) == dict(run=1, number=5, name="x", name_incomplete=False, said_address="",
                               channel=6, rssi=-40)
    assert type(row) is ApListed


def test_a_listed_rows_security_still_reaches_the_target_list():
    line = "AP idx=5 ssid=x bssid=zz ch=6 rssi=-40 enc=WPA2"
    old = get_protocol(SERIAL).parse_line(line)
    assert type(old) is ParsedEvent and old.data["encryption"] == "WPA2"
    assert [(type(row), row.run, row.number) for row in published(SERIAL, line)] == [
        (ApListed, 1, 5)]


# Each line, and the name and dict the parsers gave for it before they gave records.
SIGHTINGS = [
    (STOCK, f"[WiFi] AP: SSID=Coffee Shop BSSID={A} CH=6 RSSI=-40 ENC=WPA2", "ap_found",
     {"ssid": "Coffee Shop", "bssid": A, "channel": 6, "rssi": -40, "encryption": "WPA2",
      "index": 0}),
    (STOCK, f"SSID: {'n' * 70} | BSSID: {B.lower()} | CH: 0 | RSSI: -171", "ap_found",
     {"ssid": "n" * 70, "bssid": B.lower(), "channel": 0, "rssi": -171, "encryption": "",
      "index": 0}),
    (STOCK, f"AP: SSID=x BSSID={A} CH=6 RSSI=-40 ENC={'W' * 161}", "ap_found",
     {"ssid": "x", "bssid": A, "channel": 6, "rssi": -40, "encryption": "W" * 161, "index": 0}),
    (STOCK, f"STA: MAC={C} BSSID={A} RSSI=-50", "client_found",
     {"mac": C, "bssid": A, "rssi": -50, "index": 0}),
    (STOCK, f"client: {C} ap: {':' * 17} rssi: -50", "client_found",
     {"mac": C, "bssid": ":" * 17, "rssi": -50, "index": 0}),
    (STOCK, f"[BLE] DEV: MAC={D} Name={'n' * 65} RSSI=-60", "ble_found",
     {"mac": D, "name": "n" * 65, "rssi": -60}),
    (SERIAL, f"AP idx=3 ssid=Cafe bssid={A.lower()} ch=11 rssi=-52 enc=WPA2", "ap_found",
     {"ssid": "Cafe", "bssid": A.lower(), "channel": 11, "rssi": -52, "encryption": "WPA2",
      "index": 3}),
    (SERIAL, f"AP idx=3 ssid= bssid={A} ch=99999999999 rssi=128 enc=", "ap_found",
     {"ssid": "", "bssid": A, "channel": 99999999999, "rssi": 128, "encryption": "",
      "index": 3}),
    (SERIAL, f"STA idx=1 mac={C} ap={A} rssi=-60", "client_found",
     {"mac": C, "bssid": A, "rssi": -60, "index": 1}),
    (SERIAL, f"BLE idx=0 mac={D} name=Watch rssi=-44", "ble_found",
     {"mac": D, "name": "Watch", "rssi": -44, "index": 0}),
]


@pytest.mark.parametrize("firmware, line, name, old", SIGHTINGS)
def test_each_sighting_is_the_record_its_old_dict_stood_for(firmware, line, name, old):
    made = get_protocol(firmware).parse_line(line)
    old = {key: str(value) if type(value) is Mac else value for key, value in old.items()}
    before = typed(name, old)
    assert before is not None
    assert type(made) is {"ap_found": ApSeen, "client_found": ClientSeen,
                          "ble_found": BleSeen}[name]
    after = fields(made)
    if name != "ble_found":
        assert (made.run, made.number) == (1, old["index"])
        after |= {"run": None, "number": None}
    assert after == fields(before)


@pytest.mark.parametrize("firmware, line, kind, given", [
    (STOCK, f"Deauth sent {A}", "DeauthSent", {"target": A}),
    (STOCK, "Beacon flood", "BeaconFlood", {}),
    (STOCK, "[PKT] 120 frames", "Packet", {"info": "120 frames"}),
    (STOCK, "[2.4G] CH=0 RSSI=-90", "Spectrum", {"channel": 0, "rssi": -90}),
    (STOCK, "[2.4G] CH=9999999999 RSSI=-900", "Spectrum", {"channel": None, "rssi": None}),
    (STOCK, "[NRF] aa bb", "NrfData", {"message": "aa bb"}),
    (STOCK, "ESP32-DIV v1.5.0", "Version", {"version": "1.5.0"}),
    (STOCK, "Saved /a.pcap", "Save", {"message": "/a.pcap"}),
    (SERIAL, "ATTACK verb=deauth state=start target=all", "DeauthSent", {"target": "all"}),
    (SERIAL, "PKT type=beacon n=12", "Packet", {"info": "type=beacon n=12"}),
])
def test_each_line_only_these_boards_print_has_a_record_of_its_own(firmware, line, kind, given):
    made = get_protocol(firmware).parse_line(line)
    assert type(made) is getattr(esp32_div, kind) and type(made).__mro__[1] is Event
    assert fields(made) == given
    assert made.data == {key: value for key, value in given.items() if value is not None}


@pytest.mark.parametrize("firmware, line, kind, text", [
    (STOCK, "[ERR] no card", LineKind.ERROR, "no card"),
    (STOCK, "[DIV] ready", LineKind.STATUS, "ready"),
    (STOCK, "[WiFi] scan started", LineKind.STATUS, "scan started"),
    (STOCK, "[BLE] scan stopped", LineKind.STATUS, "scan stopped"),
    (STOCK, "free heap 180000", LineKind.INFO, "free heap 180000"),
    (SERIAL, "ESP32-DIV serial/1 fork=1.0.0", LineKind.STATUS, "ESP32-DIV serial/1 fork=1.0.0"),
    (SERIAL, "ATTACK verb=beacon state=start", LineKind.INFO, "ATTACK verb=beacon state=start"),
    (SERIAL, "JAM state=stub", LineKind.INFO, "JAM state=stub"),
])
def test_each_line_with_no_fields_is_text_of_its_kind(firmware, line, kind, text):
    assert get_protocol(firmware).parse_line(line) == TextLine(text=text, kind=kind)


@pytest.mark.parametrize("firmware, network, station", [
    (STOCK, "AP: SSID=x BSSID={0} CH=6 RSSI=-40", "STA: MAC={0} BSSID={0} RSSI=-50"),
    (SERIAL, "AP idx=0 ssid=x bssid={0} ch=6 rssi=-40 enc=WPA2", "STA idx=0 mac={0} ap={0}"),
])
def test_a_restart_the_parser_is_told_of_raises_the_run_of_that_list_alone(
        firmware, network, station):
    protocol = get_protocol(firmware)
    rows = network.format(A), station.format(C)
    assert places(protocol, *rows) == [(1, 0), (1, 0)]
    protocol.reset_scan_index()
    assert places(protocol, *rows) == [(2, 0), (1, 0)]
    protocol.reset_station_index()
    assert places(protocol, *rows) == [(2, 0), (2, 0)]
    protocol.reset_scan_index()
    protocol.reset_scan_index()
    assert places(protocol, *rows) == [(4, 0), (2, 0)]


def test_a_number_that_comes_back_with_another_address_starts_a_run_of_that_list():
    network, station = "AP idx={0} bssid={1} ssid=x", "STA idx={0} mac={1}"
    assert places(get_protocol(SERIAL), network.format(0, A), network.format(1, B),
                  network.format(0, A.lower()), "AP idx=0 ssid=x", station.format(0, C),
                  network.format(0, B), network.format(1, B), network.format(0, A),
                  station.format(0, C), station.format(0, D)) == [
        (1, 0), (1, 1), (1, 0), (1, 0), (1, 0), (2, 0), (2, 1), (3, 0), (1, 0), (2, 0)]


@pytest.mark.parametrize("firmware", [STOCK, SERIAL])
def test_a_line_longer_than_a_record_keeps_gives_nothing_and_a_short_cut_one_its_text(
        firmware, monkeypatch, caplog):
    monkeypatch.setattr(events, "_told", set())
    short = _CappedLine("x" * 80)
    assert published(firmware, _CappedLine("x" * 65_537), short) == [
        TextLine(text="x" * 80, kind=LineKind.INFO)]
    assert len([entry for entry in caplog.records if "TextLine" in entry.getMessage()]) == 1


def test_a_long_line_gives_nothing_though_its_text_alone_would_fit():
    protocol = get_protocol(STOCK)
    assert protocol.parse_line("[DIV] " + "x" * 65_531) is None
    assert protocol.parse_line("[DIV] " + "x" * 65_530) == TextLine(
        text="x" * 65_530, kind=LineKind.STATUS)


@pytest.mark.parametrize("firmware", [STOCK, SERIAL])
def test_each_row_is_published_once(firmware):
    lines = [line for form, line, _name, _old in SIGHTINGS if form == firmware]
    assert [type(event) for event in published(firmware, *lines)] == [
        type(get_protocol(firmware).parse_line(line)) for line in lines]
