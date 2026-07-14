"""Case changes do not create a new access point. A repeated row casts doubt on the scan
numbering.
"""
from __future__ import annotations

from src.protocols.marauder import MarauderProtocol


def test_client_resolves_ap_index_across_bssid_case():
    p = MarauderProtocol()
    ap = p.parse_line("SSID: MyNet BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -50")
    assert ap is not None and ap.event_type == "ap_found"
    assert ap.data["index"] == 0
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: aa:bb:cc:dd:ee:ff")
    assert ev is not None and ev.event_type == "client_found"
    assert ev.data.get("index") == 0, "client must resolve the known AP's index despite BSSID case"


def test_same_ap_deduped_across_case_paths():
    """The SAME AP re-seen through a second parse path in the other case must keep its index."""
    p = MarauderProtocol()
    first = p.parse_line("SSID: MyNet BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -50")
    assert first is not None and first.data["index"] == 0
    # Re-observe the same AP via the multi-line accumulator with a lowercase BSSID.
    p.parse_line("ESSID: MyNet")
    p.parse_line("BSSID: aa:bb:cc:dd:ee:ff")
    done = p.parse_line("RSSI: -52")
    assert done is not None and done.event_type == "ap_found"
    assert done.data["index"] == 0, "a re-seen AP must keep its index regardless of BSSID case"


def test_client_same_case_still_resolves():
    p = MarauderProtocol()
    p.parse_line("SSID: MyNet BSSID: aa:bb:cc:dd:ee:ff Ch: 6 RSSI: -50")
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: aa:bb:cc:dd:ee:ff")
    assert ev is not None and ev.data.get("index") == 0


def test_unknown_ap_client_has_no_index():
    p = MarauderProtocol()
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: de:ad:be:ef:00:11")
    assert ev is not None and ev.event_type == "client_found"
    assert "index" not in ev.data, "an unseen AP must not be assigned a guessed index"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
