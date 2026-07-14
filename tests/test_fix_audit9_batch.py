from __future__ import annotations

import threading
import unittest.mock as mock

from src.protocols import get_protocol


def _completes_within(fn, timeout=3.0):
    """Bound the wait in case the parser stalls on malformed input."""
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive()


def test_esp32div_ble_name_with_ap_substring_not_misrouted():
    p = get_protocol("esp32-div")
    line = ("[BLE] Device: MAC=DE:AD:BE:EF:00:01 "
            "Name=AP: SSID=x BSSID=11:22:33:44:55:66 CH=1 RSSI=-1 RSSI=-60")
    ev = p.parse_line(line)
    assert ev is not None
    # A BLE name can contain an AP record.
    assert ev.event_type == "ble_found"
    assert ev.data["mac"] == "DE:AD:BE:EF:00:01"


def test_esp32div_genuine_ap_still_ap_found():
    p = get_protocol("esp32-div")
    ev = p.parse_line("[WiFi] AP: SSID=HomeNet BSSID=aa:bb:cc:dd:ee:ff CH=6 RSSI=-40")
    assert ev is not None and ev.event_type == "ap_found"
    assert ev.data["bssid"] == "aa:bb:cc:dd:ee:ff"


def test_ghostesp_ap_redos_line_parses_promptly():
    p = get_protocol("ghost-esp")
    payload = "SSID: " + " " * 6000 + "x"   # Missing delimiter.
    assert _completes_within(lambda: p.parse_line(payload))


def test_ghostesp_ble_redos_line_parses_promptly():
    p = get_protocol("ghost-esp")
    payload = "BLE Device: AA:BB:CC:DD:EE:FF Name: " + " " * 6000 + "x"   # no 'RSSI:'
    assert _completes_within(lambda: p.parse_line(payload))


def test_ghostesp_genuine_ap_and_ble_still_parse():
    p = get_protocol("ghost-esp")
    ap = p.parse_line("SSID: MyNet | BSSID: B4:BF:E9:11:19:AD | CH: 1 | RSSI: -23")
    assert ap is not None and ap.event_type == "ap_found"
    assert ap.data["ssid"] == "MyNet" and ap.data["bssid"] == "B4:BF:E9:11:19:AD"
    assert ap.data["channel"] == 1 and ap.data["rssi"] == -23
    ble = p.parse_line("BLE Device: AA:BB:CC:DD:EE:FF Name: MyPhone RSSI: -55")
    assert ble is not None and ble.event_type == "ble_found"
    assert ble.data["name"] == "MyPhone" and ble.data["mac"] == "AA:BB:CC:DD:EE:FF"


def test_halehound_guardian_rogue_ap_not_downgraded():
    p = get_protocol("halehound")
    line = ("[GUARDIAN] ROGUE AP: [WIFI] SSID: CorpWiFi "
            "| BSSID: DE:AD:BE:EF:00:01 | CH: 6 | RSSI: -30")
    ev = p.parse_line(line)
    assert ev is not None
    # A field can contain a Wi-Fi marker. Matching it mid-line would hide the Guardian alert.
    assert ev.event_type == "rogue_ap"
    assert ev.data["bssid"] == "DE:AD:BE:EF:00:01"


def test_halehound_genuine_wifi_and_guardian_parse():
    p = get_protocol("halehound")
    ap = p.parse_line("[WIFI] SSID: HomeNet | BSSID: AA:BB:CC:DD:EE:FF | CH: 6 | RSSI: -42")
    assert ap is not None and ap.event_type == "ap_found"
    assert ap.data["ssid"] == "HomeNet" and ap.data["bssid"] == "AA:BB:CC:DD:EE:FF"
    g = p.parse_line("[GUARDIAN] ROGUE AP: EvilTwin | BSSID: 11:22:33:44:55:66 | CH: 6 | RSSI: -30")
    assert g is not None and g.event_type == "rogue_ap"
    assert g.data["ssid"] == "EvilTwin"


def test_lockout_remaining_clamped_against_backward_clock():
    from src.security import physical_key as pk

    # A clock reset can put a recorded lockout in the future.
    cfg = {"failed_attempts": 5, "last_failure_ts": 2_000_000_000.0}
    with mock.patch.object(pk, "_now", return_value=1_000_000_000.0):
        rem = pk._lockout_remaining(cfg)
    # A clock change must never extend the lockout beyond the cooldown.
    assert rem <= pk._LOCKOUT_MAX_SECS
    assert rem == pk._LOCKOUT_BASE_SECS
