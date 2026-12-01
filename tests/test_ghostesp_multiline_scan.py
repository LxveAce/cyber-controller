"""GhostESP's access point rows: given on the Channel line, from the board's whole lines.

GhostESP v2.2.2 prints each access point of `scanap` and `list -a` with one call
(main/scans/wifi/ap_scan.c:147-151, 913-920):

    [<n>] SSID: <ssid>,
         BSSID: <MAC>,
         RSSI: <r>,
         Channel: <c>,

then, each with a call of its own, `Band:` and `Security:` (with `PMF:` in the same call when it is
required) on a C5 or C6 only, and `Vendor:` when the address is in its table (ap_scan.c:155-213).
The scan ends with the prompt, which has no line end, so nothing may wait for a line after the
last access point. It is given on its Channel line, and given again with each line that follows
right after it.

The first block below is a capture from a real board: a GhostESP build flashed onto an ESP32
through the app (COM4), then `scanap`.
"""

from __future__ import annotations

import re

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

# ── captured from COM4 (GhostESP flashed by the app, `scanap`) ────────────────────────────────
_REAL_SCAN = """\
[0] SSID: ESP_1119AD,
BSSID: B4:BF:E9:11:19:AD,
RSSI: -21,
Channel: 1,
[1] SSID: SpectrumSetup-B566,
BSSID: 5C:FA:25:D6:21:D4,
RSSI: -43,
Channel: 11,
[2] SSID: KashPatels007,
BSSID: 90:D3:CF:3C:16:C1,
RSSI: -43,
Channel: 11,
[3] SSID: DIRECT-50-HP Smart Tank,
BSSID: 00:04:EA:7B:F7:EE,
RSSI: -48,
Channel: 6,
"""


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


def ap_lines(n: int = 0, ssid: str = "Net", bssid: str = "AA:BB:CC:DD:EE:FF", rssi: int = -30,
             channel: int = 6) -> list[str]:
    return board(f"[{n}] SSID: {ssid},\n     BSSID: {bssid},\n     RSSI: {rssi},\n"
                 f"     Channel: {channel},\n")


def events(lines, proto=None):
    proto = proto or GhostESPProtocol()
    return [ev for line in lines if (ev := proto.parse_line(line)) is not None]


def aps(lines, proto=None):
    return [ev for ev in events(lines, proto) if ev.event_type == "ap_found"]


def test_every_access_point_of_the_real_scan_is_given_with_no_line_after_it() -> None:
    found = aps(board(_REAL_SCAN))
    assert [ev.data["index"] for ev in found] == [0, 1, 2, 3]
    assert found[0].data == {"ssid": "ESP_1119AD", "bssid": "B4:BF:E9:11:19:AD", "channel": 1,
                             "rssi": -21, "index": 0}
    assert found[3].data["ssid"] == "DIRECT-50-HP Smart Tank"


def test_an_access_point_is_given_on_its_channel_line() -> None:
    proto = GhostESPProtocol()
    *head, channel = ap_lines(5)
    assert [proto.parse_line(line) for line in head] == [None, None, None]
    ev = proto.parse_line(channel)
    assert ev is not None and ev.event_type == "ap_found"
    assert ev.data == {"ssid": "Net", "bssid": "AA:BB:CC:DD:EE:FF", "channel": 6, "rssi": -30,
                       "index": 5}


def test_the_line_after_an_access_point_keeps_its_own_event() -> None:
    proto = GhostESPProtocol()
    events(ap_lines(0), proto)
    ev = proto.parse_line("Scan complete")
    assert ev is not None and ev.event_type == "info"
    assert ev.data == {"message": "Scan complete"}


def test_a_handshake_right_after_the_last_access_point_is_given() -> None:
    lines = ap_lines(0) + board("Handshake found!\nAP=aa:bb:cc:dd:ee:ff\nPair=M1/M2\n")
    kinds = [ev.event_type for ev in events(lines)]
    assert kinds == ["ap_found", "handshake_captured"]


def test_the_lines_of_a_c5_are_each_given_with_their_field() -> None:
    lines = ap_lines(0) + board("     Band: 2.4GHz,\n"
                                "     Security: WPA2/WPA3\n     PMF: Required (WPA3)\n"
                                "     Vendor: Espressif Inc.\n")
    found = aps(lines)
    assert len(found) == 5
    assert {ev.data["bssid"] for ev in found} == {"AA:BB:CC:DD:EE:FF"}
    assert "band" not in found[0].data
    assert found[1].data["band"] == "2.4GHz"
    assert found[2].data["encryption"] == "WPA2/WPA3"
    assert found[3].data["pmf"] == "Required (WPA3)"
    assert found[4].data == {"ssid": "Net", "bssid": "AA:BB:CC:DD:EE:FF", "channel": 6, "rssi": -30,
                             "index": 0, "band": "2.4GHz", "encryption": "WPA2/WPA3",
                             "pmf": "Required (WPA3)", "vendor": "Espressif Inc."}


def test_a_vendor_line_alone_gives_the_same_address_again_with_the_vendor() -> None:
    found = aps(ap_lines(0) + ["     Vendor: Espressif"])
    assert [ev.data["bssid"] for ev in found] == ["AA:BB:CC:DD:EE:FF"] * 2
    assert found[1].data["vendor"] == "Espressif"


def test_the_security_of_a_c5_reaches_the_analyzer_grade() -> None:
    from src.core.wifi_analyzer import security_grade
    found = aps(ap_lines(0) + board("     Band: 5GHz,\n     Security: WPA2\n"))
    assert security_grade(found[-1].data["encryption"]) == "strong"


@pytest.mark.parametrize("later", ["     BSSID: 11:22:33:44:55:66,", "     RSSI: -10,",
                                   "     Channel: 11,"])
def test_a_line_of_the_first_four_after_the_channel_line_is_not_taken(later: str) -> None:
    proto = GhostESPProtocol()
    events(ap_lines(0), proto)
    ev = proto.parse_line(later)
    assert ev is not None and ev.event_type == "info"
    assert aps(["     Vendor: Espressif"], proto) == []


def test_a_line_between_ends_the_trailing_fields() -> None:
    found = aps(ap_lines(0) + ["Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for x",
                               "     Vendor: Espressif"])
    assert len(found) == 1 and "vendor" not in found[0].data


@pytest.mark.parametrize("later", ["     Security: WPA2 x", "     AP Vendor: Cisco",
                                   "     Band: 2.4GHz"])
def test_a_trailing_line_more_or_less_than_the_board_prints_is_not_taken(later: str) -> None:
    found = aps(ap_lines(0) + [later])
    assert len(found) == 1


def test_trailing_fields_out_of_their_order_are_not_taken() -> None:
    found = aps(ap_lines(0) + ["     Vendor: Espressif", "     Security: Open"])
    assert len(found) == 2 and "encryption" not in found[-1].data


@pytest.mark.parametrize("drop", [1, 2, 3])
def test_a_record_missing_a_line_gives_nothing(drop: int) -> None:
    lines = ap_lines(0)
    del lines[drop]
    assert aps(lines) == []


def test_lines_out_of_their_order_give_nothing() -> None:
    lines = ap_lines(0)
    lines[1], lines[2] = lines[2], lines[1]
    assert aps(lines) == []


@pytest.mark.parametrize("at, line", [
    (0, "x [0] SSID: Net,"),
    (0, "[0] SSID: Net"),
    (0, "[0] SSID: Net, x"),
    (1, "BSSID: AA:BB:CC:DD:EE:FF, x"),
    (1, "BSSID: AA:BB:CC:DD:EE:FF:00,"),
    (1, "BSSID: AA:BB:CC:DD:EE:FF"),
    (2, "RSSI: -30"),
    (3, "Channel: 6, x"),
    (3, "Channel: 6"),
])
def test_a_line_that_is_more_or_less_than_the_board_prints_is_not_taken(at: int, line: str) -> None:
    lines = ap_lines(0)
    lines[at] = line
    assert aps(lines) == []


def test_a_name_with_a_comma_in_it_is_kept_whole() -> None:
    [ev] = aps(ap_lines(0, ssid="Cafe, upstairs"))
    assert ev.data["ssid"] == "Cafe, upstairs"


def test_the_access_point_becomes_one_target_of_the_pool() -> None:
    pool = TargetPool(EventBus())
    added = []
    pool.bus.subscribe("target.added", lambda _topic, payload: added.append(payload))
    ingestor = TargetIngestor(pool)
    for ev in aps(ap_lines(2) + board("     Band: 2.4GHz,\n     Security: WPA2\n     Vendor: X\n")):
        ingestor._route(ev, "COM4")
    [target] = pool.all()
    assert target.mac == "AA:BB:CC:DD:EE:FF"
    assert target.extra.get("index") == 2
    assert len(added) == 1
