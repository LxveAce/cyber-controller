"""Only discoveries belong in the target pool and only captured material belongs in the capture
log. Treating activity reports as discoveries would let AutoRouter and the Operate menus act on
them.
"""
from __future__ import annotations

import pytest

from src.core.target_ingest import TargetIngestor
from src.protocols.base import ParsedEvent

# These events must stay out of both stores even when they carry a valid BSSID.
_OFFENSIVE_OR_ACTIVITY = [
    "deauth_sent", "deauth_detected", "beacon_flood", "beacon_spam", "evil_portal",
    "karma_event", "mousejack", "probe_request", "probe_activity", "iot_found",
    "capture",  # Portal credentials must stay out of the capture log.
]
_STATUS_TELEMETRY_CHATTER = [
    "status", "info", "command", "warning", "stopped", "error", "scan_complete",
    "channel_changed", "gps_fix", "sd_event", "packet", "spectrum", "nrf_data",
    "version", "save", "ir_found",
]
_ALL_NON_ROUTED = _OFFENSIVE_OR_ACTIVITY + _STATUS_TELEMETRY_CHATTER


def _ingestor() -> TargetIngestor:
    return TargetIngestor(pool=None, captures=None)


@pytest.mark.parametrize("event_type", _ALL_NON_ROUTED)
def test_non_discovery_event_is_never_a_target_or_capture(event_type):
    ing = _ingestor()
    ev = ParsedEvent(
        event_type=event_type,
        data={"bssid": "DE:AD:BE:EF:00:11", "mac": "DE:AD:BE:EF:00:11", "ssid": "victim",
              "rssi": -40, "channel": 6},
        raw=f"<{event_type}>",
    )
    assert TargetIngestor._event_to_target(ev, "COM_X") is None, f"{event_type} pooled"
    assert ing._event_to_capture(ev, "COM_X") is None, f"{event_type} captured"


def test_offensive_events_specifically_never_pool_as_actionable_targets():
    for et in _OFFENSIVE_OR_ACTIVITY:
        ev = ParsedEvent(event_type=et, data={"bssid": "AA:BB:CC:DD:EE:FF"}, raw="")
        assert TargetIngestor._event_to_target(ev, "COM_A") is None


def test_positive_control_real_discovery_and_capture_still_route():
    # The exclusions would pass even if routing had stopped altogether.
    ing = _ingestor()
    ap = ParsedEvent(
        event_type="ap_found",
        data={"bssid": "AA:BB:CC:00:11:22", "ssid": "net", "rssi": -50, "channel": 1}, raw="")
    t = TargetIngestor._event_to_target(ap, "COM_A")
    assert t is not None and t.mac == "AA:BB:CC:00:11:22"

    hs = ParsedEvent(event_type="handshake_captured", data={"bssid": "AA:BB:CC:00:11:22"}, raw="")
    assert ing._event_to_capture(hs, "COM_A") is not None
