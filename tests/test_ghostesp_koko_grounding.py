"""The command catalog follows GhostESP-Revival/GhostESP and docs.ghostesp.net. BLE_SPAM stays in
the palette only. The word 'spam' in the scan description is needed for lab-only classification
(test_fix_ghostesp and test_safety).
"""
from __future__ import annotations

from src.core.safety import LAB_ONLY, classify
from src.protocols.ghost_esp import GhostESPProtocol


def _catalog():
    return {c.name: c for c in GhostESPProtocol().get_commands()}


def test_real_capture_modes_present():
    names = _catalog()
    for mode in ("capture -ble", "capture -wiresharkble", "capture -skimmer"):
        assert mode in names, f"missing real GhostESP capture mode: {mode}"


def test_attack_csa_and_gtk_present_and_gated():
    # Both commands require lab-only classification so the two-factor arming check applies.
    c = _catalog()
    assert "attack -c" in c and "attack -g <ssid> <password>" in c
    assert classify("attack -c", c["attack -c"]) == LAB_ONLY
    assert classify("attack -g <ssid> <password>", c["attack -g <ssid> <password>"]) == LAB_ONLY


def test_wigle_api_uses_the_case_sensitive_name_colon_token_form():
    # The firmware requires uppercase API and a colon between the name and token.
    names = _catalog()
    assert "wigle API <name>:<token>" in names
    assert "wigle api <token>" not in names


def test_ble_spam_stays_palette_only_not_broadcast():
    from src.core.broadcast import BroadcastVerb
    from src.protocols.ghost_esp import BROADCAST_CAPABILITIES
    assert BroadcastVerb.BLE_SPAM not in BROADCAST_CAPABILITIES
