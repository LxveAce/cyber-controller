"""An advertised BLE name can resemble an AP record. It must never create a network or
consume a scan index.
"""
from __future__ import annotations

from src.protocols.marauder import MarauderProtocol

# Only the trailing RSSI belongs to the BLE report.
_CRAFTED_BLE = (
    "BLE: aa:bb:cc:dd:ee:ff Name: x SSID: evilnet "
    "BSSID: 11:22:33:44:55:66 Ch: 6 RSSI: -40 RSSI: -50"
)
_ATTACKER_BSSID = "11:22:33:44:55:66"
_REAL_BLE_MAC = "aa:bb:cc:dd:ee:ff"


def test_crafted_ble_name_is_not_misrouted_to_ap():
    p = MarauderProtocol()
    ev = p.parse_line(_CRAFTED_BLE)
    assert ev is not None
    assert ev.event_type == "ble_found", (
        f"crafted BLE line misrouted to {ev.event_type} (HEAD emits ap_found)"
    )
    assert ev.data.get("mac") == _REAL_BLE_MAC
    assert ev.data.get("bssid") != _ATTACKER_BSSID


def test_crafted_ble_name_injects_no_phantom_index():
    p = MarauderProtocol()
    p.parse_line(_CRAFTED_BLE)
    assert p._ap_indices == {}, "a BLE line must not seed _ap_indices with a phantom AP"


def test_legacy_single_line_ap_still_parses():
    from tests.marauder_lines import scanning

    p = scanning()
    ev = p.parse_line("AP: HomeNet BSSID: de:ad:be:ef:00:11 Ch: 11 RSSI: -60")
    assert ev is not None and ev.event_type == "ap_found"
    assert ev.data["bssid"] == "de:ad:be:ef:00:11"
    assert "index" not in ev.data, "no Marauder prints this form, so it takes no number"


def test_normal_ble_line_still_parses():
    p = MarauderProtocol()
    ev = p.parse_line("BLE: 12:34:56:78:9a:bc Name: MyWatch RSSI: -55")
    assert ev is not None and ev.event_type == "ble_found"
    assert ev.data["mac"] == "12:34:56:78:9a:bc"


def test_client_line_still_parses():
    p = MarauderProtocol()
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: de:ad:be:ef:00:11")
    assert ev is not None and ev.event_type == "client_found"
    assert ev.data["client_mac"] == "11:22:33:44:55:66"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
