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
