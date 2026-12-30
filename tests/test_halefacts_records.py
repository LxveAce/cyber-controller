"""Each line of a HaleHound is one frozen record, published on the feed once. A value past what
its record takes is left out where the record has a word for that, and else costs its line.
"""
from __future__ import annotations

import dataclasses
import logging
import threading

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.observe.bridge import typed
from src.core.observe.feed import AtClose
from src.core.serial_handler import SerialConnection, _CappedLine
from src.core.target_ingest import TargetIngestor
from src.protocols import events, get_protocol, halehound
from src.protocols.events import BoardSaid, Event, LineKind, Mac, Sighting, TextLine
from tests.test_fix_cc_sub_audit import _run, _Scripted

ADDRESS = "AA:BB:CC:DD:EE:01"
LONG = "n" * 65


class FakeConnection:
    """A connection as far as the ingestor uses one. It opens no port."""

    is_connected = True
    port = "SYNTHETIC_HALE"

    def __init__(self) -> None:
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)


def through(*lines: str) -> tuple[list[Event], list[tuple], TargetPool]:
    """What a listener on the feed and an observer are handed for *lines*, and the pool."""
    got, seen, connection, pool = [], [], FakeConnection(), TargetPool(EventBus())
    ingestor = TargetIngestor(pool)
    try:
        ingestor.feed.on(lambda event, heard: got.append(event), Event, name="a test's mailbox",
                         queue=256, at_close=AtClose.DROP)
        ingestor.add_event_observer(
            lambda event, port: seen.append((event.event_type, dict(event.data))))
        ingestor.attach(connection, get_protocol("halehound"))
        for line in lines:
            for callback in list(connection.callbacks):
                callback(line)
        assert ingestor.feed.idle(10.0), "the mailbox never emptied"
    finally:
        ingestor.close()
    return got, seen, pool


def ap_line(name="HomeNet", address=ADDRESS, channel="6", rssi="-42") -> str:
    return f"[WIFI] SSID: {name} | BSSID: {address} | CH: {channel} | RSSI: {rssi} | ENC: WPA2"


def rogue_line(name="EvilTwin", address=ADDRESS, channel="6", rssi="-30") -> str:
    return f"[GUARDIAN] ROGUE AP: {name} | BSSID: {address} | CH: {channel} | RSSI: {rssi}"


def ble_line(name="Watch", address=ADDRESS, rssi="-60") -> str:
    return f"[BLE] Name: {name} | ADDR: {address} | RSSI: {rssi} | Type: Random"


def client_line(address=ADDRESS, rssi="-55") -> str:
    return f"[WIFI_STA] MAC: {address} | RSSI: {rssi} | AP_BSSID: 11:22:33:44:55:66"


AP = dict(address=Mac(ADDRESS), name="HomeNet", name_incomplete=False, channel=6, rssi=-42,
          auth="", band="", rogue=False, run=None, number=None)
CLIENT = dict(address=Mac(ADDRESS), ap=None, channel=None, rssi=-55, run=None, number=None)
BLE = dict(address=Mac(ADDRESS), address_type="", name="Watch", name_hex=None,
           name_incomplete=False, label="", label_incomplete=False, rssi=-60, company=None,
           appearance=None, seen_as="", tracker=False)

# Each line, the module and the name of the record it gives, and that record's fields. The
# class is looked up when its case runs, so one that is missing fails its own case.
CASES = [
    (ap_line(), events, "ApSeen", AP),
    (rogue_line(), events, "ApSeen", {**AP, "name": "EvilTwin", "rssi": -30, "rogue": True}),
    (client_line(), events, "ClientSeen", CLIENT),
    (ble_line(), events, "BleSeen", BLE),
    ("[SUBGHZ] Freq: 315.00MHz | Mod: ASK | Data: AA BB | RSSI: -30", events, "SubGhzSeen",
     dict(frequency="315.00MHz", protocol="ASK", code="AA BB", rssi=-30)),
    ("[SUBGHZ] Freq: 433.92 MHz | Mod: FSK | Data: 01 02", events, "SubGhzSeen",
     dict(frequency="433.92 MHz", protocol="FSK", code="01 02", rssi=None)),
    ("[NFC] UID: 04:AB:CD:EF:12:34:56 | ATQA: 0044 | SAK: 00 | Type: NTAG215", events, "NfcSeen",
     dict(uid="04:AB:CD:EF:12:34:56", tag_type="", atqa="0044", sak="00")),
    ("[NRF24] Channel: 0 | Addr: AA:BB:CC:DD:EE | Payload: 48656C", halehound, "NrfHeard",
     dict(channel=0, addr="AA:BB:CC:DD:EE", payload="48656C")),
    ("[MOUSEJACK] Device: Logitech | Addr: AA:BB:CC:DD:EE | Type: Mouse", halehound,
     "MouseJackFound", dict(device="Logitech", addr="AA:BB:CC:DD:EE", device_type="Mouse")),
    ("[IOT] IP: 192.168.1.50 | MAC: aa:bb:cc:dd:ee:05 | Service: HTTP | Port: 80", halehound,
     "IotFound", dict(ip="192.168.1.50", mac="aa:bb:cc:dd:ee:05", service="HTTP")),
    ("HaleHound booting", events, "TextLine",
     dict(text="HaleHound booting", kind=LineKind.INFO)),
]


@pytest.mark.parametrize("line, module, kind, fields", CASES, ids=[case[0][:24] for case in CASES])
def test_a_line_gives_its_record_with_these_fields_once(line, module, kind, fields):
    (made,), (_old,), _pool = through(line)
    assert type(made) is getattr(module, kind)
    assert {field.name: getattr(made, field.name) for field in dataclasses.fields(made)} == fields
    # Its own three kinds wake no reader of sightings, and none is the board's word on itself.
    assert isinstance(made, Sighting) is (module is events and kind != "TextLine")
    assert not isinstance(made, BoardSaid)


@pytest.mark.parametrize("line, old, data", [
    (ap_line(), "ap_found", dict(ssid="HomeNet", bssid=ADDRESS, channel=6, rssi=-42)),
    (ap_line(LONG, ADDRESS.lower()), "ap_found",
     dict(ssid=LONG, bssid=ADDRESS.lower(), channel=6, rssi=-42)),
    (ap_line(channel="0", rssi="-200"), "ap_found",
     dict(ssid="HomeNet", bssid=ADDRESS, channel=0, rssi=-200)),
    (rogue_line(), "rogue_ap", dict(ssid="EvilTwin", bssid=ADDRESS, channel=6, rssi=-30)),
    (rogue_line(LONG), "rogue_ap", dict(ssid=LONG, bssid=ADDRESS, channel=6, rssi=-30)),
    (client_line(), "client_found", dict(mac=ADDRESS, rssi=-55)),
    (client_line(ADDRESS.lower(), "128"), "client_found", dict(mac=ADDRESS.lower(), rssi=128)),
    (ble_line(), "ble_found", dict(name="Watch", mac=ADDRESS, rssi=-60)),
    (ble_line(LONG, ADDRESS.lower(), "-200"), "ble_found",
     dict(name=LONG, mac=ADDRESS.lower(), rssi=-200)),
], ids=["ap", "ap long name", "ap out of range", "rogue", "rogue long name", "client",
        "client out of range", "ble", "ble long name"])
def test_the_parser_makes_the_record_the_bridge_made_of_the_old_dict(line, old, data):
    made = get_protocol("halehound").parse_line(line)
    assert made == typed(old, data)
    assert made is not None


def test_a_rogue_access_point_is_marked_in_the_target_list():
    _made, seen, pool = through(rogue_line())
    assert [name for name, _data in seen] == ["rogue_ap"]
    (row,) = pool.all()
    assert row.extra["rogue"] is True


@pytest.mark.parametrize("line, signal", [
    ("[SUBGHZ] Freq: 315.00MHz | Mod: ASK | Data: AA BB | RSSI: -30", -30),
    ("[SUBGHZ] Freq: 315.00MHz | Mod: ASK | Data: AA BB", 0)])
def test_a_sub_ghz_signal_is_a_row_with_and_without_its_strength(line, signal):
    (made,), _seen, pool = through(line)
    assert made.rssi == (signal or None)
    (row,) = pool.all()
    assert (row.mac, row.rssi, row.extra) == (
        "315.00MHz:ASK:AA BB", signal, {"data": "AA BB", "frequency": "315.00MHz"})


@pytest.mark.parametrize("line", [case[0] for case in CASES], ids=lambda line: line[:24])
def test_no_kind_of_line_past_the_bound_gives_a_record(line):
    # The reader may have cut it, so what it seems to say is not taken.
    made, seen, pool = through(line.ljust(65_537), _CappedLine(line + "x" * 65_537))
    assert (made, seen, pool.all()) == ([], [], [])
    assert len(through(line.ljust(65_536))[0]) == 1


def test_a_line_longer_than_a_record_holds_gives_nothing_and_a_short_one_its_text():
    made, seen, _pool = through(_CappedLine("x" * 65_537), _CappedLine("x" + " " * 65_536),
                                _CappedLine("x" * 80))
    assert made == [TextLine(text="x" * 80, kind=LineKind.INFO)]
    assert type(made[0].text) is str
    assert seen == [("info", {"message": "x" * 80})]


@pytest.mark.parametrize("head", [
    "[SUBGHZ] Freq: 315.00MHz | Mod: RAW | Data: ",
    "[NRF24] Channel: 76 | Addr: AA:BB:CC:DD:EE | Payload: "])
def test_the_longest_code_a_line_can_carry_is_kept_whole(head):
    code = "A" * (65_536 - len(head))
    (made,), _seen, _pool = through(head + code)
    assert (made.code if head.startswith("[SUBGHZ]") else made.payload) == code


@pytest.mark.parametrize("line", [
    ap_line(address=":" * 17), rogue_line(address="AABBCCDDEEFF:::::"),
    client_line(address=":" * 17), ble_line(address=":" * 17),
    f"[SUBGHZ] Freq: {'3' * 30}MHz | Mod: ASK | Data: AA",
    f"[SUBGHZ] Freq: 315MHz | Mod: {'M' * 65} | Data: AA",
    f"[SUBGHZ] Freq: 315MHz | Mod: ASK | Data: {'A' * 65_537}",
    f"[NFC] UID: {'04' * 17} | ATQA: 0044 | SAK: 00",
    f"[NFC] UID: 04 | ATQA: {'0' * 33} | SAK: 00",
    f"[NRF24] Channel: 76 | Addr: AA | Payload: {'A' * 65_537}"], ids=lambda line: line[:40])
def test_a_line_a_record_refuses_costs_that_line_alone_and_is_logged(line, monkeypatch, caplog):
    # Each refusal is logged once in a run of the app, and another case may have met this one.
    monkeypatch.setattr(events, "_told", set())
    with caplog.at_level(logging.ERROR):
        made, _seen, _pool = through(line, "next")
    assert [event.data for event in made] == [{"message": "next"}]
    (told,) = [entry.getMessage() for entry in caplog.records]
    assert told.startswith("halehound gave no ")


@pytest.mark.parametrize("said, kept", [
    ("1", 1), ("14", 14), ("177", 177), ("233", 233), ("0", None), ("234", None), ("9999", None)])
def test_a_channel_outside_every_wi_fi_band_is_left_out(said, kept):
    for line in (ap_line(channel=said), rogue_line(channel=said)):
        (made,), _seen, _pool = through(line)
        assert made.channel == kept


@pytest.mark.parametrize("line", [case[0] for case in CASES], ids=lambda line: line[:24])
def test_the_end_of_a_line_the_reader_cut_is_text_and_no_report(line):
    (made,), _seen, pool = through(_CappedLine(line))
    assert made == TextLine(text=line, kind=LineKind.INFO)
    assert pool.all() == []


def test_the_reader_marks_the_end_of_a_line_past_its_cap():
    lines, whole = [], threading.Event()
    conn = SerialConnection("SYNTHETIC_HALE")
    conn.on_line(lambda line: (lines.append(line), whole.set() if len(lines) == 3 else None))
    conn._serial = _Scripted([b"x" * 1024] * 65 + [ap_line().encode() + b"\n" + ble_line().encode() + b"\n"])
    reader = _run(conn)
    try:
        assert whole.wait(5.0)
    finally:
        conn._stop_event.set()
        reader.join(5.0)
    made, _seen, _pool = through(*lines)
    assert [type(event).__name__ for event in made] == ["TextLine", "BleSeen"]
