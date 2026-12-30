"""Parse canned CSI verdicts in the format printed by firmware/node/node.ino. No hardware is
used.
"""
from __future__ import annotations

import pytest

pytest.importorskip("src.protocols")

from src.core import sensing
from src.protocols import PROTOCOL_DISPLAY_NAMES, csi_sensor, get_protocol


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
    assert ev == csi_sensor.SensingVerdict(presence=True, motion=0.42, confidence=0.82,
                                           tier=sensing.PROVEN, node_id="")


def test_idle_verdict_parses_to_empty_room():
    ev = _p().parse_line("csi presence=0 motion=0.00 conf=0.00")
    assert isinstance(ev, csi_sensor.SensingVerdict)
    assert ev.presence is False
    assert ev.motion == ev.confidence == 0.0


def test_node_id_and_tier_bounds(monkeypatch):
    parse = _p().parse_line
    node = "a" * 65536
    line = "csi presence=1 node=" + node
    assert parse(line).node_id == node
    assert parse(line + "a") is None
    # The decoder only names known tiers, all shorter than the record allows.
    monkeypatch.setattr(sensing, "PROVEN", "t" * 32)
    assert parse("csi presence=1").tier == "t" * 32
    monkeypatch.setattr(sensing, "PROVEN", "t" * 33)
    assert parse("csi presence=1") is None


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
