"""Parse canned CSI verdicts in the format printed by firmware/node/node.ino. No hardware is
used.
"""
from __future__ import annotations

import pytest

pytest.importorskip("src.protocols")

from src.core import sensing
from src.protocols import PROTOCOL_DISPLAY_NAMES, get_protocol


def _p():
    return get_protocol("csi-sensor")


def test_registered_and_functional_but_not_yet_advertised():
    assert _p().protocol_name == "csi-sensor"
    # The parser is registered, but the firmware has only been compiled. Exclude it from
    # advertised counts until hardware validation.
    assert "csi-sensor" not in PROTOCOL_DISPLAY_NAMES


def test_is_a_passive_receive_only_sensor():
    p = _p()
    assert p.get_commands() == []
    assert p.driver_type == "controlmap"
    assert "wifi" in p.capabilities


def test_verdict_line_becomes_a_sensing_verdict_event():
    ev = _p().parse_line("csi presence=1 motion=0.42 conf=0.82")
    assert ev is not None and ev.event_type == "sensing_verdict"
    assert ev.data["presence"] is True
    assert abs(ev.data["motion"] - 0.42) < 1e-6
    assert abs(ev.data["confidence"] - 0.82) < 1e-6
    assert ev.data["tier"] == sensing.PROVEN


def test_idle_verdict_parses_to_empty_room():
    ev = _p().parse_line("csi presence=0 motion=0.00 conf=0.00")
    assert ev.event_type == "sensing_verdict"
    assert ev.data["presence"] is False
    assert ev.data["motion"] == 0.0 and ev.data["confidence"] == 0.0


def test_identify_only_a_real_verdict_line():
    p = _p()
    assert p.identify("csi presence=1 motion=0.30 conf=0.7")
    assert p.identify("csi presence=0")
    assert not p.identify("ESP32-DIV v3.2")
    assert not p.identify("AP idx=0 ssid=Home ch=6 rssi=-40")
    assert not p.identify("csi motion=0.3")
    assert not p.identify("")


def test_non_verdict_lines_are_ignored():
    assert _p().parse_line("boot ok") is None
    assert _p().parse_line("heartbeat") is None
    assert _p().parse_line("") is None


def test_sensing_verdict_is_not_a_scan_target():
    # A presence verdict must stay out of the target pool. A person is never a target.
    ev = _p().parse_line("csi presence=1 motion=0.5 conf=0.6")
    assert ev.event_type == "sensing_verdict"
    assert "mac" not in ev.data and "bssid" not in ev.data
