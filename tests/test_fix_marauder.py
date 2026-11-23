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
    # The signal monitor changed names in v1.14.0. Both firmware generations remain supported.
    assert "sigmon" in names and any(n.startswith("foxhunt") for n in names)
    assert not any(n.startswith("deselect") for n in names)


def test_marauder_v1_14_0_commands_present():
    # Version-specific names follow justcallmekoko/ESP32Marauder.
    from src.protocols import get_protocol
    cmds = {c.name: c for c in get_protocol("marauder").get_commands()}
    assert "list -b" in cmds                          # list discovered Bluetooth devices
    assert "upload -d <wdg/wigle/both>" in cmds        # upload wardrive logs
    assert "foxhunt -b" in cmds and "foxhunt -w" in cmds
    for safe in ("list -b", "upload -d <wdg/wigle/both>", "foxhunt -b"):
        assert not cmds[safe].danger, f"{safe} should be passive/safe"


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


def test_marauder_identify_rejects_foreign_firmware_tokens():
    """GhostESP and ESP32-DIV share several output markers with Marauder. Those alone cannot
    identify firmware.
    """
    from src.protocols import get_protocol

    m = get_protocol("marauder")
    assert not m.identify("scanap - Scan for access points")          # GhostESP command
    assert not m.identify("SSID: Net | BSSID: aa:bb:cc:dd:ee:ff | CH: 6 | RSSI: -40")  # GhostESP AP line
    assert not m.identify("Deauth sent AA:BB:CC:DD:EE:FF")            # ESP32-DIV deauth line
    assert m.identify("ESP32 Marauder v1.12.3")
    assert m.identify("  scanall")
    assert m.identify("  sniffpmkid")


def test_ghostesp_help_not_misdetected_as_marauder():
    from src.core.handshake import detect_firmware

    ghost_help = [
        "GhostESP v1.0.0",
        "  scanap - Scan for access points",
        "  blescan - Scan BLE",
        "  stopscan",
    ]
    assert detect_firmware(ghost_help) == "ghost-esp"
    assert detect_firmware(["scanap", "blescan", "stopscan"]) != "marauder"


def test_marauder_ap_actions_use_documented_grammar():
    from src.protocols.marauder import TARGET_ACTIONS
    from src.models.target import TargetType
    by_name = {a.name: a for a in TARGET_ACTIONS[TargetType.AP]}
    assert by_name["Beacon Clone"].command_template == "attack -t beacon -l"
    assert by_name["Beacon Clone"].pre_commands == ['ssid -a -n "{ssid}"']
    assert by_name["Probe Flood"].command_template == "attack -t probe"
    assert by_name["Sniff PMKID"].command_template == "sniffpmkid"
    assert by_name["Sniff PMKID"].pre_commands == ["channel -s {channel}"]
    assert not any("attack -t beacon -s" in a.command_template or "attack -t probe -s" in a.command_template
                   for a in TARGET_ACTIONS[TargetType.AP])


def test_marauder_evil_portal_commands_present_and_gated():
    """Keep the active commands from CommandLine.cpp behind the lab-only gate."""
    from src.protocols import get_protocol
    from src.core import safety

    cmds = {c.name: c for c in get_protocol("marauder").get_commands()}
    for name in ("evilportal -c start", "evilportal -c setap <idx>", "evilportal -c sethtml <file>"):
        assert name in cmds, f"missing documented evil-portal verb: {name}"
        assert safety.classify(name, cmds[name]) == safety.LAB_ONLY
    # Keep serial-only variants and unimplemented commands out of the button list.
    assert "evilportal -c reset" not in cmds
    assert "evilportal -c ack" not in cmds
    assert "evilportal -c sethtmlstr" not in cmds


def test_marauder_evil_portal_ap_action_uses_real_grammar():
    from src.protocols.marauder import TARGET_ACTIONS
    from src.models.target import TargetType
    by_name = {a.name: a for a in TARGET_ACTIONS[TargetType.AP]}
    assert by_name["Evil Portal"].command_template == "evilportal -c start"
    assert by_name["Evil Portal"].pre_commands == ["evilportal -c setap {index}"]
