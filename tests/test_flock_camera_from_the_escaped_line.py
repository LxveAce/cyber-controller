"""A Flock camera is read from Flock-You's JSON line only, the line in which the firmware escapes
every name it heard. Its human line prints a network's or a device's name as it came from the air,
so a name with a line end can write a line of its own there; that line is shown, never listed.

Every line here is what the app's reader makes of what Flock-You prints: the human line from its
``dualPrintf`` formats, the JSON line from ``emitDetectionJSON`` with ``jsonEscape``, the MAC as
``macToStr`` writes it, cut at every run of CR or LF as the serial reader cuts."""
from __future__ import annotations

import re

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flock import FlockSession
from src.protocols.flock_you import FlockYouProtocol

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

    assert shown.event_type == "info"
    assert shown.data["message"] == (
        'DETECT-SSID type=probe_req mac=aa:bb:cc:11:22:33 ssid="Flock-a1b2c3" '
                "rssi=-61 ch=6 count=1")
    assert (found.event_type, found.data["mac"], found.data["ssid"]) == (
        "alpr_found", MAC, "Flock-a1b2c3")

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
    assert [ev and ev.event_type for ev in events] == ["info", "info", None]
    assert events[1].data["message"] == NO_MAC

    found = proto.parse_line(json_line)
    assert (found.event_type, found.data["mac"], found.data["ssid"]) == (
        "alpr_found", MAC, FORGED_NAME)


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
        assert (ev.event_type, ev.data, ev.raw) == ("info", {"message": NO_MAC}, line), line


def test_a_mac_is_kept_as_the_firmware_printed_it():
    proto = FlockYouProtocol()
    for field in ("mac_address", "mac", "bssid"):
        for mac in ("aa:bb:cc:11:22:33", "AA:BB:CC:11:22:33"):
            ev = proto.parse_line(f'{{"event":"detection","{field}":"{mac}"}}')
            assert (ev.event_type, ev.data["mac"]) == ("alpr_found", mac)


def test_a_device_name_of_control_bytes_stays_in_its_field():
    name = "".join(chr(1 + n % 31) for n in range(32))
    printed = (
        f'[flockyou] DETECT-BLE method=ble_mfg mac={MAC} name="{name}" rssi=-70 count=1\n'
        '{"event":"detection","detection_method":"ble_mfg","detection_tier":2,'
        f'"protocol":"ble","mac_address":"{MAC}","oui":"{MAC[:8]}",'
        f'"device_name":"{_json_escape(name)}","rssi":-70,"channel":255,"frequency":0,'
        '"ssid":""}\n')
    proto = FlockYouProtocol()

    events = [proto.parse_line(line) for line in _as_the_reader_cuts(printed)]
    found = [ev for ev in events if ev is not None and ev.event_type == "alpr_found"]

    assert [(ev.data["mac"], ev.data["ssid"]) for ev in found] == [(MAC, name)]


def test_the_flock_map_places_one_camera_from_the_same_lines():
    session = FlockSession()
    session.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")

    for line in _as_the_reader_cuts(_ssid_hit(FORGED_NAME)):
        session.observe(line, now="2026-01-01 00:00:00")

    assert [(cam.mac, cam.count, cam.ssid) for cam in session.cameras.values()] == [
        (MAC, 1, FORGED_NAME)]
    assert [f["properties"]["mac"] for f in session.to_geojson()["features"]] == [MAC]
