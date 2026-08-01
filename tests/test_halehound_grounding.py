"""HaleHound has a touchscreen but no serial command line. The app can read output and must offer
no send controls. See Wontfallo/CYD-ESP32, the source mirror of JesseCHale/HaleHound-CYD.
"""
from __future__ import annotations

from src.protocols.halehound import HaleHoundProtocol


def test_no_serial_command_catalog():
    p = HaleHoundProtocol()
    assert p.get_commands() == []
    assert p.driver_type == "controlmap"


def test_format_command_never_builds_a_serial_string():
    # An empty result keeps the app from reporting a command the board cannot read as sent.
    p = HaleHoundProtocol()
    assert p.format_command("wifi_deauth", {"target": "AA:BB:CC:DD:EE:FF"}) == ""
    assert p.format_command("anything") == ""


def test_gps_capability_present_for_the_real_wardriver():
    # HaleHound's WiGLE-1.6 Wardriver needs an external GPS.
    assert "gps" in HaleHoundProtocol().capabilities
