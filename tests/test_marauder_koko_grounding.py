"""Fixtures follow JustCallMeKoko's ESP32 Marauder v1.14.1 source."""
from __future__ import annotations

from src.core import wardrive as wd
from src.core.broadcast import BroadcastVerb
from src.protocols.marauder import BROADCAST_CAPABILITIES, MarauderProtocol


def test_capture_handshakes_routes_to_sniffpmkid_not_sniffpwn():
    # The firmware treats beacon monitoring and handshake capture as distinct operations.
    assert BROADCAST_CAPABILITIES[BroadcastVerb.CAPTURE_HANDSHAKES][1] == "sniffpmkid"


def test_gpstracker_is_in_the_gps_catalog():
    # The GPS tracker records the board's own path. Point-of-interest markers are separate.
    names = {c.name for c in MarauderProtocol().get_commands()}
    assert "gpstracker -c <start|stop>" in names


def test_to_wigle_row_writes_accuracy_from_hdop():
    # WiGLE accuracy is 2.5 times HDOP. GpsFix holds the raw GGA value, while MicroNMEA uses
    # tenths.
    obs = wd.ApObservation(bssid="aa:bb:cc:dd:ee:ff", ssid="Net", channel=6, rssi=-40, auth="[WPA2][ESS]")
    fix = wd.GpsFix(lat=48.1173, lon=11.5167, alt=545.4, has_fix=True, hdop=1.5)
    accuracy = wd.to_wigle_row(obs, fix, "2026-06-27 12:00:00").split(",")[10]
    assert accuracy == "3.8"                                             # 2.5 × 1.5 = 3.75 -> "3.8"

    no_hdop = wd.GpsFix(lat=48.1173, lon=11.5167, alt=545.4, has_fix=True)   # hdop defaults 0.0
    assert wd.to_wigle_row(obs, no_hdop, "2026-06-27 12:00:00").split(",")[10] == "0"
