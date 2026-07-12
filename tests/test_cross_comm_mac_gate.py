"""Non-WiFi records can store a frequency, UID or index in the mac field. Validate MAC
syntax only when the rule uses the MAC placeholder. No hardware is used.
"""

from __future__ import annotations

import pytest

cross_comm = pytest.importorskip("src.core.cross_comm")


def _rule(**kw):
    from src.core.cross_comm import RoutingRule
    base = dict(name="r", target_type=None, ssid_pattern="", min_rssi=-100,
                device_port="COMX", command_template="nfc emulate {ssid}", cooldown=0.0, enabled=True)
    base.update(kw)
    return RoutingRule(**base)


def _fire(rule, payload):
    bus = cross_comm.EventBus()
    sends: list[tuple[str, str]] = []
    router = cross_comm.AutoRouter(bus, lambda port, cmd: sends.append((port, cmd)))
    router.add_rule(rule)
    router._on_target("target.added", dict(payload))
    return sends


def test_non_mac_target_routes_when_template_has_no_mac():
    # NFC target: mac holds a 20-char UID (not MAC-shaped). A rule using only {ssid} must still fire.
    sends = _fire(_rule(command_template="nfc emulate {ssid}"),
                  {"target_type": "nfc", "mac": "04:A2:2B:3C:4D:5E:6F", "ssid": "MyTag", "rssi": 0, "channel": 0})
    assert sends == [("COMX", "nfc emulate MyTag")]


def test_subghz_frequency_target_routes_without_mac_template():
    # SubGHz target: mac holds a frequency string like "433.92" (contains '.', not MAC-shaped).
    sends = _fire(_rule(command_template="subghz tx --preset ook"),
                  {"target_type": "subghz", "mac": "433.92", "ssid": "", "rssi": 0, "channel": 0})
    assert sends == [("COMX", "subghz tx --preset ook")]


def test_mac_template_still_rejects_a_malformed_mac():
    sends = _fire(_rule(command_template="deauth {mac}"),
                  {"target_type": "subghz", "mac": "433.92", "ssid": "", "rssi": 0, "channel": 0})
    assert sends == []


def test_mac_template_sends_for_a_valid_mac():
    sends = _fire(_rule(command_template="deauth {mac}"),
                  {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:FF", "ssid": "", "rssi": 0, "channel": 0})
    assert sends == [("COMX", "deauth AA:BB:CC:DD:EE:FF")]
