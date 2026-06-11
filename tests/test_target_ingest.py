"""A scan on one board can trigger routing to another. Feed serial lines through the parser and
shared target pool so the router sees real target events.
"""
from __future__ import annotations

from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols import get_protocol

# The Marauder parser expects this capitalization of Ch.
_AP_LINE = "AP: MyLab BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42"


class _FakeConn:
    """Minimal stand-in for SerialConnection: records on_line callbacks and lets the test feed lines."""

    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs = []

    def on_line(self, cb):
        self._cbs.append(cb)

    def feed(self, line: str) -> None:
        for cb in list(self._cbs):
            cb(line)


def _wire():
    bus = EventBus()
    pool = TargetPool(bus)
    routed: list[tuple[str, str]] = []
    router = AutoRouter(bus, lambda port, cmd: routed.append((port, cmd)))
    router.add_rule(RoutingRule(
        name="ap-to-deviceB", target_type=TargetType.AP, ssid_pattern="lab", min_rssi=-90,
        command_template="attack {mac} ch {channel}", device_port="COM_B", cooldown=0.0, enabled=True,
    ))
    ingest = TargetIngestor(pool)
    conn = _FakeConn("COM_A")
    ingest.attach(conn, get_protocol("marauder"))
    return conn, pool, routed


def test_parser_line_actually_matches():
    ev = get_protocol("marauder").parse_line(_AP_LINE)
    assert ev is not None and ev.event_type == "ap_found", ev
    assert ev.data["bssid"] == "DE:AD:BE:EF:00:11" and ev.data["channel"] == 6


def test_full_loop_serial_to_cross_device_command():
    conn, pool, routed = _wire()
    conn.feed(_AP_LINE)
    assert len(routed) == 1, f"expected exactly one routed command, got {routed}"
    port, cmd = routed[0]
    assert port == "COM_B"
    assert "de:ad:be:ef:00:11" in cmd.lower() and "ch 6" in cmd.lower(), cmd


def test_ap_landed_in_pool():
    conn, pool, _ = _wire()
    conn.feed(_AP_LINE)
    macs = [t.mac.lower() for t in pool.all()]
    assert "de:ad:be:ef:00:11" in macs


def test_non_matching_line_is_ignored():
    conn, _, routed = _wire()
    conn.feed("Scan complete")        # not an AP/client line
    conn.feed("> ready")
    assert routed == []
