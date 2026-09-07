"""GhostESP reports Flippers and AirTags as BLE devices. Both records end on the RSSI line. The
formats come from flipper_scan.c, airtag_scan.c and the firmware's webui/src/parsers.js.
"""

from __future__ import annotations

from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

_FLIPPER = """\
[0] White Flipper Found:
     MAC: AA:BB:CC:DD:EE:F0,
     Name: Flipper Zynq,
     RSSI: -60 dBm
"""

_AIRTAG = """\
[0] AirTag Found (Total: 3)
     MAC: AA:BB:CC:DD:EE:F1,
     RSSI: -55 dBm (Near),
"""


def _parse_all(text: str):
    proto = GhostESPProtocol()
    return [ev for line in text.splitlines() if (ev := proto.parse_line(line.strip())) is not None]


def test_flipper_scan_emits_one_ble_found_with_kind() -> None:
    events = _parse_all(_FLIPPER)
    assert [e.event_type for e in events] == ["ble_found"]
    d = events[0].data
    assert d["kind"] == "flipper"
    assert d["flipper_type"] == "White"
    assert d["mac"] == "AA:BB:CC:DD:EE:F0"
    assert d["name"] == "Flipper Zynq"
    assert d["rssi"] == -60
    assert d["index"] == 0


def test_airtag_scan_emits_one_ble_found_with_kind() -> None:
    events = _parse_all(_AIRTAG)
    assert [e.event_type for e in events] == ["ble_found"]
    d = events[0].data
    assert d["kind"] == "airtag"
    assert d["total"] == 3
    assert d["mac"] == "AA:BB:CC:DD:EE:F1"
    assert d["rssi"] == -55
    assert "name" not in d  # AirTags advertise no name.


def test_tracker_intermediate_lines_return_none() -> None:
    # Only the final line should emit an event.
    proto = GhostESPProtocol()
    assert proto.parse_line("[0] Black Flipper Found:") is None
    assert proto.parse_line("MAC: AA:BB:CC:DD:EE:F0,") is None
    assert proto.parse_line("Name: Zero,") is None
    ev = proto.parse_line("RSSI: -70 dBm")
    assert ev is not None and ev.event_type == "ble_found" and ev.data["flipper_type"] == "Black"


def test_tracker_without_mac_does_not_emit() -> None:
    # A record without a MAC address cannot identify a device.
    proto = GhostESPProtocol()
    proto.parse_line("[0] AirTag Found (Total: 1)")
    assert proto.parse_line("RSSI: -40 dBm (Far),") is None


def test_tracker_resolves_end_to_end_to_a_ble_target() -> None:
    ev = _parse_all(_FLIPPER)[0]
    t = TargetIngestor._event_to_target(ev, "COM4")
    assert t is not None
    # Target normalizes the MAC address to lowercase. The parser keeps the original case.
    assert t.mac == "aa:bb:cc:dd:ee:f0"
    assert t.ssid == "Flipper Zynq"
    assert t.rssi == -60


def test_normal_ble_device_still_parses_and_trackers_dont_shadow_it() -> None:
    # Ordinary BLE records can arrive alongside tracker records.
    proto = GhostESPProtocol()
    ev = proto.parse_line("BLE Device: 11:22:33:44:55:66 Name: Watch RSSI: -48")
    assert ev is not None and ev.event_type == "ble_found"
    assert ev.data["mac"] == "11:22:33:44:55:66" and "kind" not in ev.data
