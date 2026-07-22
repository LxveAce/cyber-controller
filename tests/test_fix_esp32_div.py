"""A broadcast can omit the target address. When present, the address must survive parsing."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "line,expected_mac",
    [
        ("Deauth sent AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:FF"),
        ("Deauth frame to 11:22:33:44:55:66", "11:22:33:44:55:66"),
        ("DEAUTH attack on AA:BB:CC:DD:EE:99", "AA:BB:CC:DD:EE:99"),
    ],
)
def test_div_deauth_captures_target_mac(line, expected_mac):
    from src.protocols import get_protocol

    ev = get_protocol("esp32-div").parse_line(line)
    assert ev.event_type == "deauth_sent"
    assert ev.data["target"] == expected_mac


def test_div_deauth_without_mac_still_registers():
    from src.protocols import get_protocol

    ev = get_protocol("esp32-div").parse_line("Deauth sent")
    assert ev.event_type == "deauth_sent"
    assert ev.data["target"] == ""


def test_div_offensive_verbs_carry_explicit_danger():
    """Keep the serial fork's lab-only and illegal-transmission labels visible."""
    from src.core import safety
    from src.protocols import get_protocol

    # Stock ESP32-DIV is touch-only (no serial CLI); the offensive verbs live on the serial fork.
    cmds = {ci.name: ci for ci in get_protocol("esp32-div-serial").cached_commands()}
    for verb in ("deauth", "deauth all", "beacon", "beacon target", "probe", "rickroll",
                 "blespam", "blespam apple"):
        assert safety.classify(cmds[verb].name, cmds[verb]) == safety.LAB_ONLY, verb
    assert safety.classify(cmds["nrf jam"].name, cmds["nrf jam"]) == safety.ILLEGAL_TX
    # Genuinely passive verbs stay safe (no false danger on scans / sniffs / captures).
    # The classifier also matches the stop command, so even stopping can request confirmation.
    for verb in ("scanwifi", "nrf sniff", "sniff start", "handshake start", "pmkid start"):
        assert safety.classify(cmds[verb].name, cmds[verb]) == safety.SAFE, verb
