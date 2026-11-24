"""Case changes do not create a new access point. A repeated row casts doubt on the scan
numbering.
"""
from __future__ import annotations

from tests.marauder_lines import scanning


def test_client_resolves_ap_index_across_bssid_case():
    p = scanning()
    ap = p.parse_line("-50 Ch: 6 AA:BB:CC:DD:EE:FF ESSID: MyNet 31 04")
    assert ap is not None and ap.event_type == "ap_found"
    assert ap.data["index"] == 0
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: aa:bb:cc:dd:ee:ff")
    assert ev is not None and ev.event_type == "client_found"
    assert ev.data.get("index") == 0, "client must resolve the known AP's index despite BSSID case"


def test_same_ap_deduped_across_case_paths():
    p = scanning()
    first = p.parse_line("-50 Ch: 6 AA:BB:CC:DD:EE:FF ESSID: MyNet 31 04")
    assert first is not None and first.data["index"] == 0
    # The board prints a network once a list, so a second row means the list is not what was
    # counted: every number goes.
    again = p.parse_line("-52 Ch: 6 aa:bb:cc:dd:ee:ff ESSID: MyNet 31 04")
    assert again is not None and again.event_type == "ap_list_restarted"
    assert again.data == {"cause": "not_sure", "why": "listed_twice"}


def test_client_same_case_still_resolves():
    p = scanning()
    p.parse_line("-50 Ch: 6 aa:bb:cc:dd:ee:ff ESSID: MyNet 31 04")
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: aa:bb:cc:dd:ee:ff")
    assert ev is not None and ev.data.get("index") == 0


def test_unknown_ap_client_has_no_index():
    p = scanning()
    ev = p.parse_line("Client: 11:22:33:44:55:66 AP: de:ad:be:ef:00:11")
    assert ev is not None and ev.event_type == "client_found"
    assert "index" not in ev.data, "an unseen AP must not be assigned a guessed index"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
