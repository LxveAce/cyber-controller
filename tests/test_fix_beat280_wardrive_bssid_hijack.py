"""An SSID can look like a MAC address. Prefer the labelled BSSID when present."""
from __future__ import annotations

from src.core import wardrive as wd


def test_legacy_space_form_mac_ssid_does_not_hijack_bssid():
    obs = wd.parse_marauder_ap("SSID: de:ad:be:ef:00:11 BSSID: aa:bb:cc:dd:ee:ff Ch: 6 RSSI: -40")
    assert obs is not None and obs.bssid == "aa:bb:cc:dd:ee:ff"


def test_ghostesp_pipe_form_mac_ssid_does_not_hijack_bssid():
    line = "SSID: aa:aa:aa:aa:aa:aa | BSSID: 11:22:33:44:55:66 | Ch: 6 | RSSI: -42"
    obs = wd.parse_marauder_ap(line)
    assert obs is not None and obs.bssid == "11:22:33:44:55:66"


def test_scanall_bssid_first_still_correct():
    """The unlabelled scan format places the address before the name."""
    fields = wd._extract_ap_fields("-50 Ch: 6 11:22:33:44:55:66 ESSID: MyNet 11 05")
    assert fields.get("bssid") == "11:22:33:44:55:66"
    assert fields.get("ssid") == "MyNet"


def test_normal_legacy_line_unchanged():
    obs = wd.parse_marauder_ap("SSID: HomeNet BSSID: 11:22:33:44:55:66 Ch: 6 RSSI: -50")
    assert obs is not None and obs.bssid == "11:22:33:44:55:66"


def test_labelled_bssid_only_line():
    assert wd._extract_ap_fields("BSSID: 11:22:33:44:55:66").get("bssid") == "11:22:33:44:55:66"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
