"""The wardrive log reads a Marauder scan row the way the parser does: by the row's own
format. A station, a probe request or a deauth frame is not an access point there either.
"""
from __future__ import annotations

from src.core import wardrive as wd

AP_A = "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04"
AP_B = "-50 Ch: 6 02:00:00:aa:bb:0b ESSID: B 31 04"
STATION = "1: ap: 02:00:00:aa:bb:0a -> sta: 02:00:00:cc:dd:01"
PROBE = "-66 Ch: 6 Client: 02:00:00:cc:dd:03 Requesting: HomeNet"
DEAUTH = "-71 Ch: 11 02:00:00:aa:bb:01 -> 02:00:00:cc:dd:01"


def test_the_wardrive_extractor_takes_only_an_access_point_row_for_an_access_point():
    for row in (STATION, "3: sta: 02:00:00:cc:dd:02 -> ap: 02:00:00:aa:bb:0a", PROBE, DEAUTH,
                "> " + PROBE, DEAUTH + " "):
        assert wd._extract_ap_fields(row) == {}, row
        assert wd.parse_marauder_ap(row) is None, row


def test_the_wardrive_accumulator_logs_no_station_probe_or_deauth_row():
    acc = wd._ApAccumulator()
    rows = [AP_A, STATION, PROBE, "RSSI: -30", DEAUTH, "RSSI: -31", AP_B]

    seen = [obs for obs in (acc.feed(row) for row in rows) if obs is not None]

    assert [(obs.bssid, obs.ssid, obs.rssi, obs.channel) for obs in seen] == [
        ("02:00:00:aa:bb:0a", "A", -40, 1), ("02:00:00:aa:bb:0b", "B", -50, 6)]


def test_the_wardrive_extractor_reads_the_name_as_the_parser_does():
    assert wd._extract_ap_fields("-61 Ch: 11 02:00:00:aa:bb:02 ESSID: Cafe Guest 1A FF") == {
        "bssid": "02:00:00:aa:bb:02", "rssi": -61, "channel": 11, "ssid": "Cafe Guest"}
    assert wd._extract_ap_fields("-70 Ch: 1 02:00:00:aa:bb:03 ESSID: Room 12 34 31 04")[
        "ssid"] == "Room 12 34"
    assert wd._extract_ap_fields("-80 Ch: 3 02:00:00:aa:bb:04 ESSID:  02:00:00:aa:bb:04 11 04")[
        "ssid"] == ""
    # A name that only looks like a security word is a name, not the network's security.
    assert "auth" not in wd._extract_ap_fields("-52 Ch: 6 02:00:00:aa:bb:01 ESSID: WPA2 11 04")
    row = wd.scan_row("-58 Ch: 6 02:00:00:aa:bb:07 ESSID: Lab 10 20", capability_bytes=False)
    assert row["ssid"] == "Lab 10 20" and row["kept"] is False
