"""Marauder command compatibility and multi-line scan output."""

from __future__ import annotations


def test_marauder_tokens_corrected():
    from src.protocols import get_protocol
    names = [c.name for c in get_protocol("marauder").get_commands()]
    assert "scanall" in names
    assert "scanap" not in names and "scansta" not in names
    assert "channel -s <ch>" in names and "channel <ch>" not in names
    # BLE: real verbs are sniffbt / sniffskim (blescan/bletrack/bleskimmer don't exist)
    assert any("sniffbt" in n for n in names)
    assert "blescan" not in names and "bletrack" not in names
    assert any("sourapple" in n for n in names) and not any("blespam -t apple" == n for n in names)


def test_marauder_multiline_ap_parse():
    """v1.12.3 prints each AP across separate ESSID/BSSID/RSSI lines; the parser accumulates them into one
    ap_found (only once a BSSID + RSSI are seen). Leading whitespace from the firmware is tolerated."""
    from src.protocols import get_protocol
    p = get_protocol("marauder")
    assert p.parse_line("   ESSID: MyNet").event_type == "info"          # starts a record
    assert p.parse_line("   BSSID: aa:bb:cc:dd:ee:ff").event_type == "info"  # incomplete (no RSSI yet)
    ev = p.parse_line("    RSSI: -52")                                    # completes -> ap_found
    assert ev.event_type == "ap_found"
    assert ev.data["ssid"] == "MyNet"
    assert ev.data["bssid"] == "aa:bb:cc:dd:ee:ff"
    assert ev.data["rssi"] == -52


def test_marauder_livescan_line_is_not_ap_found():
    """Live scan summaries lack the BSSID needed for an AP target."""
    from src.protocols import get_protocol
    p = get_protocol("marauder")
    ev = p.parse_line(" Ch: 6  RSSI: -50  ESSID: MyNet")
    assert ev is None or ev.event_type != "ap_found"


def test_marauder_legacy_singleline_still_parses():
    """The legacy single-line 'AP: .. BSSID: .. Ch: .. RSSI: ..' form is kept for back-compat / older builds."""
    from src.protocols import get_protocol
    ev = get_protocol("marauder").parse_line("AP: CoffeeShop BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -42")
    assert ev.event_type == "ap_found"


def test_marauder_ap_actions_use_documented_grammar():
    from src.protocols.marauder import TARGET_ACTIONS
    from src.models.target import TargetType
    by_name = {a.name: a for a in TARGET_ACTIONS[TargetType.AP]}
    assert by_name["Beacon Clone"].command_template == "attack -t beacon -l"
    assert by_name["Beacon Clone"].pre_commands == ["ssid -a -n {ssid}"]
    assert by_name["Probe Flood"].command_template == "attack -t probe"
    assert by_name["Sniff PMKID"].command_template == "sniffpmkid"
    assert by_name["Sniff PMKID"].pre_commands == ["channel -s {channel}"]
    assert not any("attack -t beacon -s" in a.command_template or "attack -t probe -s" in a.command_template
                   for a in TARGET_ACTIONS[TargetType.AP])
