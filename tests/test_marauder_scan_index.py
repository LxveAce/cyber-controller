"""Marauder scan-index ordinal (comms rework, 1.5). The scanall stream prints no per-AP index, so the parser
assigns one by discovery order (deduped by BSSID) — that's what `select -a {index}` / target_ingest's
extra['index'] bind to. Final list-vs-scan boundary behavior is bench-gated; the ordinal logic lands here.
"""
from __future__ import annotations

from src.protocols.marauder import MarauderProtocol
from tests.marauder_lines import scanning, start_scanall

# scanall rows as v1.20.0 prints them: the two bytes at the end say the board listed the network.
SCAN_DUMP = [
    "-40 Ch: 1 aa:bb:cc:dd:ee:01 ESSID: NetA 31 04",
    "-55 Ch: 6 aa:bb:cc:dd:ee:02 ESSID: NetB 31 04",
    "-60 Ch: 11 aa:bb:cc:dd:ee:03 ESSID: NetC 31 04",
]


def _ap_events(proto, lines):
    out = []
    for ln in lines:
        ev = proto.parse_line(ln)
        if ev is not None and ev.event_type == "ap_found":
            out.append(ev)
    return out


def test_ap_found_carries_running_index():
    aps = _ap_events(scanning(), SCAN_DUMP)
    assert [e.data["index"] for e in aps] == [0, 1, 2]
    assert [e.data["ssid"] for e in aps] == ["NetA", "NetB", "NetC"]


def test_a_station_of_a_listed_network_carries_its_index():
    p = scanning()
    _ap_events(p, SCAN_DUMP)  # 0,1,2
    station = p.parse_line("4: ap: aa:bb:cc:dd:ee:02 -> sta: 02:00:00:cc:dd:01")
    assert station.event_type == "client_found" and station.data["index"] == 1


def test_reset_scan_index_restarts_from_zero():
    p = scanning()
    _ap_events(p, SCAN_DUMP)
    p.reset_scan_index()
    fresh = ["-33 Ch: 3 aa:bb:cc:dd:ee:09 ESSID: FreshNet 31 04"]
    # The list was cleared. Nothing is numbered until the board is seen to start it again.
    assert "index" not in _ap_events(p, fresh)[0].data
    aps = _ap_events(start_scanall(p), fresh)
    assert aps[0].data["index"] == 0


def test_no_number_without_a_start():
    aps = _ap_events(MarauderProtocol(), SCAN_DUMP)
    assert len(aps) == 3 and all("index" not in e.data for e in aps)


def test_single_line_form_gives_no_index():
    # No Marauder prints it, so only a name from the air can.
    p = scanning()
    e0 = p.parse_line("SSID: One BSSID: aa:bb:cc:dd:ee:aa Ch: 1 RSSI: -30")
    e1 = p.parse_line("SSID: Two BSSID: aa:bb:cc:dd:ee:bb Ch: 6 RSSI: -44")
    assert e0.event_type == e1.event_type == "ap_found"
    assert "index" not in e0.data and "index" not in e1.data
