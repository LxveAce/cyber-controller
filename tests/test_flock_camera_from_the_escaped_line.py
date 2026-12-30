"""Only Flock-You's JSON output escapes names. A raw name can forge a line in the
human-readable output, so that text is display only. Fixtures follow dualPrintf,
emitDetectionJSON and macToStr with the reader's CR/LF splitting.
"""
from __future__ import annotations

import json
import re

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flock import FlockSession, cameras_geojson_to_csv
from src.core.target_ingest import TargetIngestor
from src.protocols.events import AlprSeen, LineKind, Mac, TextLine
from src.protocols.flock_you import FlockYouProtocol
from tests.test_feed_tap import listen, settle
from tests.test_feed_tap import rig as rig

MAC = "aa:bb:cc:11:22:33"


def _json_escape(name: str) -> str:
    """The name as the firmware's jsonEscape writes it."""
    out = []
    for ch in name:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def _ssid_hit(ssid: str, mac: str = MAC) -> str:
    """What Flock-You prints for a network whose name holds one of its keywords: the human line,
    then the JSON line."""
    return (
        f'[flockyou] DETECT-SSID type=probe_req mac={mac} ssid="{ssid}" rssi=-61 ch=6 count=1\n'
        '{"event":"detection","detection_method":"wifi_ssid","detection_tier":0,'
        f'"protocol":"wifi_2_4ghz","mac_address":"{mac}","oui":"{mac[:8]}",'
        f'"device_name":"","rssi":-61,"channel":6,"frequency":2437,'
        f'"ssid":"{_json_escape(ssid)}"}}\n')


def _as_the_reader_cuts(printed: str) -> list[str]:
    return [part for part in re.split(r"[\r\n]+", printed) if part]


class Board:
    port = "COM9"

    def on_line(self, callback):
        self.feed = callback


def test_a_detection_is_one_camera_and_its_human_line_is_shown():
    human, json_line = _as_the_reader_cuts(_ssid_hit("Flock-a1b2c3"))
    proto = FlockYouProtocol()

    shown = proto.parse_line(human)
    found = proto.parse_line(json_line)

    assert isinstance(shown, TextLine) and shown.kind is LineKind.INFO
    assert shown.text == (
        'DETECT-SSID type=probe_req mac=aa:bb:cc:11:22:33 ssid="Flock-a1b2c3" '
                "rssi=-61 ch=6 count=1")
    assert isinstance(found, AlprSeen)
    assert (found.address, found.name) == (Mac(MAC.upper()), "Flock-a1b2c3")

    hub = CrossCommHub(DeviceManager())
    board = Board()
    hub.ingestor.attach(board, FlockYouProtocol())
    for line in (human, json_line):
        board.feed(line)
    assert [(t.target_type.value, t.mac) for t in hub.pool.all()] == [("alpr", MAC)]


NO_MAC = "A Flock-You line named no MAC address, so the app does not list it as a camera."
# 30 bytes, within the 32 a network's name holds, and it holds "flock", so it is printed.
FORGED_NAME = 'flock\n{"mac_address":"flock"}\n'


def test_a_name_with_line_ends_writes_no_camera():
    assert len(FORGED_NAME.encode()) == 30
    *human, json_line = _as_the_reader_cuts(_ssid_hit(FORGED_NAME))
    proto = FlockYouProtocol()

    assert human[1] == '{"mac_address":"flock"}'
    events = [proto.parse_line(line) for line in human]
    assert isinstance(events[0], TextLine) and events[0].kind is LineKind.INFO
    assert events[1] == TextLine(kind=LineKind.INFO, text=NO_MAC)
    assert events[2] is None

    found = proto.parse_line(json_line)
    assert isinstance(found, AlprSeen)
    assert (found.address, found.name) == (Mac(MAC.upper()), FORGED_NAME)


def test_a_name_with_line_ends_puts_one_camera_in_the_pool_under_its_mac():
    hub = CrossCommHub(DeviceManager())
    board = Board()
    hub.ingestor.attach(board, FlockYouProtocol())
    for line in _as_the_reader_cuts(_ssid_hit(FORGED_NAME)):
        board.feed(line)
    assert [t.mac for t in hub.pool.all()] == [MAC]


def test_a_value_the_firmware_never_prints_as_a_mac_is_no_camera():
    proto = FlockYouProtocol()
    for line in ('{"mac_address":"flock"}', '{"mac_address":"a"}',
                 '{"mac_address":"AA:BB:CC:11:22"}', '{"mac_address":"AA-BB-CC-11-22-33"}',
                 '{"event":"detection","mac_address":"AA:BB:CC:11:22:33:44"}',
                 '{"event":"detection","mac":"AA:BB:CC:11:22:3G"}',
                 '{"event":"detection","mac_address":"a:bb:cc:11:22:33"}',
                 '{"event":"detection","mac_address":"aabbcc112233"}',
                 '{"event":"detection","bssid":" AA:BB:CC:11:22:33"}',
                 '{"event":"detection","mac_address":"AA:BB:CC:11:22:33\\n"}',
                 '{"event":"detection","mac_address":{"x":1}}',
                 '{"event":"detection","rssi":-61}'):
        ev = proto.parse_line(line)
        assert ev == TextLine(kind=LineKind.INFO, text=NO_MAC), line


def test_the_first_field_that_is_there_decides_what_the_mac_is():
    proto = FlockYouProtocol()
    for line in ('{"event":"detection","mac_address":"x","mac":"aa:bb:cc:11:22:33"}',
                 '{"event":"detection","mac_address":"x","bssid":"aa:bb:cc:11:22:33"}',
                 '{"event":"detection","mac":"x","bssid":"aa:bb:cc:11:22:33"}'):
        ev = proto.parse_line(line)
        assert ev == TextLine(kind=LineKind.INFO, text=NO_MAC), line
    ev = proto.parse_line('{"event":"detection","mac_address":"aa:bb:cc:11:22:33","mac":"x"}')
    assert isinstance(ev, AlprSeen) and ev.address == Mac(MAC.upper())


def test_a_pair_of_one_digit_or_three_is_no_mac_wherever_it_stands():
    proto = FlockYouProtocol()
    for place in range(6):
        for bad in ("a", "aaa", ""):
            pairs = ["aa"] * 6
            pairs[place] = bad
            line = '{"event":"detection","mac_address":"' + ":".join(pairs) + '"}'
            ev = proto.parse_line(line)
            assert ev == TextLine(kind=LineKind.INFO, text=NO_MAC), line


def test_a_record_uses_the_canonical_mac_whatever_its_case_in_the_line():
    proto = FlockYouProtocol()
    for field in ("mac_address", "mac", "bssid"):
        for mac in ("aa:bb:cc:11:22:33", "AA:BB:CC:11:22:33", "aA:Bb:cC:11:22:33"):
            ev = proto.parse_line(f'{{"event":"detection","{field}":"{mac}"}}')
            assert isinstance(ev, AlprSeen) and ev.address == Mac(MAC.upper())


def test_a_camera_printed_in_both_cases_is_one_camera_on_the_map_and_one_row_in_the_pool():
    small = f'{{"event":"detection","mac_address":"{MAC}","rssi":-61,"channel":6}}'
    capitals = small.replace(MAC, MAC.upper())
    session = FlockSession()
    session.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    hub = CrossCommHub(DeviceManager())
    board = Board()
    hub.ingestor.attach(board, FlockYouProtocol())

    for line in (small, capitals):
        session.observe(line, now="2026-01-01 00:00:00")
        board.feed(line)

    assert [(cam.mac, cam.count) for cam in session.cameras.values()] == [(MAC, 2)]
    assert [f["properties"]["mac"] for f in session.to_geojson()["features"]] == [MAC]
    assert [t.mac for t in hub.pool.all()] == [MAC]


@pytest.mark.parametrize(("given", "expected"), [
    (2437, 2437), ("5180", 5180), (2437.6, 2437), (0, None), (None, None), ("2.4GHz", None),
])
def test_camera_row_keeps_its_key_and_numeric_frequency_beside_the_feed(rig, given, expected):
    ingestor, board = rig.wire(FlockYouProtocol())
    inbox = listen(ingestor.feed, AlprSeen)
    fields = {} if given is None else {"frequency": given}
    for mac in (MAC, MAC.upper(), "aA:Bb:cC:11:22:33"):
        board.feed(json.dumps({"mac_address": mac, **fields}))
    settle(ingestor.feed)

    (row,) = rig.pool.all()
    assert (row.rssi, row.channel) == (0, 0)
    if expected is None:
        assert "frequency" not in row.extra
    else:
        assert type(row.extra["frequency"]) is int and row.extra["frequency"] == expected
    assert (row.mac, row.key) == (MAC, "alpr:" + MAC)
    assert len(inbox.records) == 3
    for event in inbox.records:
        assert event.address == Mac(MAC.upper())
        assert event.frequency == ("" if expected is None else str(expected))
        assert event.rssi is event.channel is None


def test_reload_keeps_one_key_and_a_missing_signal_cannot_move_it(tmp_path):
    path = tmp_path / "cameras.geojson"
    feature = {"geometry": {"coordinates": [11.0, 48.0]},
               "properties": {"mac": MAC, "count": 3, "rssi": -45, "frequency": 2437}}
    path.write_text(json.dumps({"features": [feature]}), encoding="utf-8")
    session = FlockSession.from_checkpoint(path)
    assert list(session.cameras) == [MAC]
    session.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert session.has_fix
    hub = CrossCommHub(DeviceManager())
    board = Board()
    try:
        hub.ingestor.attach(board, FlockYouProtocol())
        for mac in (MAC.upper(), MAC):
            line = json.dumps({"mac_address": mac})
            assert not session.observe(line)
            board.feed(line)
        assert [t.mac for t in hub.pool.all()] == [MAC]
    finally:
        hub.close()
    assert list(session.cameras) == [MAC]
    camera = session.cameras[MAC]
    assert (camera.lat, camera.lon, camera.rssi, camera.count) == (48.0, 11.0, -45, 5)
    geo = session.to_geojson()
    assert geo["features"][0]["properties"]["mac"] == MAC
    assert cameras_geojson_to_csv(geo).splitlines()[1].startswith(MAC + ",")


def _ble_hit(name: str, mac: str = MAC) -> tuple[str, str]:
    """What Flock-You prints for a device whose name holds a Xuntong maker id: the human line, then
    the JSON line with its line end, as ``dualPrintf`` is handed them."""
    human = f'[flockyou] DETECT-BLE method=ble_mfg mac={mac} name="{name}" rssi=-70 count=1\n'
    json_line = (
        '{"event":"detection","detection_method":"ble_mfg","detection_tier":2,'
        f'"protocol":"ble","mac_address":"{mac}","oui":"{mac[:8]}",'
        f'"device_name":"{_json_escape(name)}","rssi":-70,"channel":255,"frequency":0,'
        '"ssid":""}\n')
    return human, json_line


def test_a_bluetooth_camera_with_zero_frequency_has_no_frequency_detail():
    _, line = _ble_hit("tag")
    event = FlockYouProtocol().parse_line(line.strip())
    assert isinstance(event, AlprSeen)
    target = TargetIngestor._event_to_target(event, "test-port")
    assert target is not None and target.extra["detection_method"] == "ble_mfg"
    assert "frequency" not in target.extra
    assert event.frequency == ""


# dualPrintf formats into 384 bytes: 383 characters and a NUL.
FIRMWARE_BUFFER = 384


def test_a_device_name_that_fits_the_firmwares_buffer_stays_in_its_field():
    # A control byte is written as six characters, so 29 of them are the most a line holds.
    name = "".join(chr(1 + n % 31) for n in range(29))
    human, json_line = _ble_hit(name)
    assert len(json_line) < FIRMWARE_BUFFER
    proto = FlockYouProtocol()

    events = [proto.parse_line(line) for line in _as_the_reader_cuts(human + json_line)]
    found = [ev for ev in events if isinstance(ev, AlprSeen)]

    assert [(ev.address, ev.name) for ev in found] == [(MAC.upper(), name)]


def test_a_name_with_a_quote_a_backslash_and_a_letter_beyond_ascii_comes_back_as_it_was():
    name = 'a"b\\c\u00e9\x01d'
    _human, json_line = _ble_hit(name)

    found = FlockYouProtocol().parse_line(json_line.strip())

    assert isinstance(found, AlprSeen) and found.name == name


def test_a_device_named_with_32_control_bytes_is_not_listed_and_the_next_one_is():
    """A 32-byte name of control bytes makes a JSON line longer than the buffer. ``vsnprintf``
    writes 383 characters and a NUL, and ``Serial.write`` is given the whole length, so the board
    sends the 383 characters, the NUL and the bytes that lie past the buffer, with no line end. The
    next print follows on the same line. Nothing is known of the bytes past the buffer: letters
    stand in for them."""
    name = "".join(chr(1 + n % 31) for n in range(32))
    other = "bb:cc:dd:44:55:66"
    human, json_line = _ble_hit(name)
    assert len(json_line) > FIRMWARE_BUFFER
    stray = "x" * (len(json_line) - FIRMWARE_BUFFER)
    written = json_line[:FIRMWARE_BUFFER - 1] + "\x00" + stray
    next_human, next_json = _ble_hit("tag", other)
    lines = _as_the_reader_cuts(human + written + next_human + next_json)
    proto = FlockYouProtocol()

    events = [proto.parse_line(line) for line in lines]

    joined = next(ev for line, ev in zip(lines, events) if line.startswith('{"event"'))
    assert isinstance(joined, TextLine) and joined.kind is LineKind.INFO
    assert joined.text.startswith("DETECT-BLE")
    found = [ev for ev in events if isinstance(ev, AlprSeen)]
    assert [(ev.address, ev.name) for ev in found] == [(other.upper(), "tag")]

    hub = CrossCommHub(DeviceManager())
    board = Board()
    hub.ingestor.attach(board, FlockYouProtocol())
    for line in lines:
        board.feed(line)
    assert [t.mac for t in hub.pool.all()] == [other]


def test_the_flock_map_places_one_camera_from_the_same_lines():
    session = FlockSession()
    session.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")

    for line in _as_the_reader_cuts(_ssid_hit(FORGED_NAME)):
        session.observe(line, now="2026-01-01 00:00:00")

    assert [(cam.mac, cam.count, cam.ssid) for cam in session.cameras.values()] == [
        (MAC, 1, FORGED_NAME)]
    assert [f["properties"]["mac"] for f in session.to_geojson()["features"]] == [MAC]
