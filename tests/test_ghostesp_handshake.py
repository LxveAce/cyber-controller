"""GhostESP's handshake is the board's three whole lines in a row.

GhostESP v2.2.2 prints a handshake with one call (main/core/callbacks.c:1371-1372):

    glog("Handshake found!\\nAP=%s\\nPair=%s/%s\\n", ap, msg_name(ap_msg), msg_name(sta_msg))

with the access point in small hex letters (callbacks.c:1360-1361) and each message named M1 to M4,
or M? (callbacks.c:1335-1336). While `listenprobes` runs it prints every probe request as
`Probe Req: <src> -> <dst> for <ssid>` with the name as it came over the air
(callbacks.c:4247-4292), so a phone nearby chooses the end of such a line. A handshake is taken
only from the three lines whole, in that order, and given on the last.
"""

from __future__ import annotations

import re

import pytest

from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

AP = "b4:bf:e9:11:19:ad"
_TRIPLE = f"Handshake found!\nAP={AP}\nPair=M1/M2\n"


def board(text: str) -> list[str]:
    """What the serial reader makes of the board's output: cut at every run of line ends."""
    return [line for line in re.split(r"[\r\n]+", text) if line]


def events(lines, proto=None):
    proto = proto or GhostESPProtocol()
    return [ev for line in lines if (ev := proto.parse_line(line)) is not None]


def handshakes(lines):
    return [ev for ev in events(lines) if ev.event_type == "handshake_captured"]


def test_the_board_triple_gives_one_handshake_on_its_pair_line() -> None:
    proto = GhostESPProtocol()
    first, second, third = board(_TRIPLE)
    assert proto.parse_line(first) is None
    assert proto.parse_line(second) is None
    ev = proto.parse_line(third)
    assert ev is not None and ev.event_type == "handshake_captured"
    assert ev.data == {"ap_mac": AP, "bssid": AP, "pair": "M1/M2"}


def test_two_probe_requests_record_no_handshake() -> None:
    lines = board("Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for Handshake found\n"
                  "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for AP=aa:bb:cc:dd:ee:ff\n")
    assert handshakes(lines) == []


def test_the_triple_inside_probe_names_records_no_handshake() -> None:
    lines = board("Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for Handshake found!\n"
                  "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for AP=aa:bb:cc:dd:ee:ff\n"
                  "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for Pair=M1/M2\n")
    assert handshakes(lines) == []


@pytest.mark.parametrize("gap", [1, 2])
def test_a_line_between_the_three_ends_the_record(gap: int) -> None:
    lines = board(_TRIPLE)
    lines.insert(gap, "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for x")
    assert handshakes(lines) == []


@pytest.mark.parametrize("ap_line", [f"AP={AP} x", f"AP= {AP}", f"AP={AP}:00", "AP=b4:bf:e9:11:19"])
def test_an_access_point_line_that_is_more_or_less_than_the_board_prints_is_not_taken(
        ap_line: str) -> None:
    assert handshakes(["Handshake found!", ap_line, "Pair=M1/M2"]) == []


@pytest.mark.parametrize("pair_line", ["Pair=M1/M2 x", "Pair=M1", "Pair=M1/M2/M3", "Pair= M1/M2"])
def test_a_pair_line_that_is_more_or_less_than_the_board_prints_is_not_taken(
        pair_line: str) -> None:
    assert handshakes(["Handshake found!", f"AP={AP}", pair_line]) == []


def test_a_message_the_board_could_not_name_is_still_a_pair() -> None:
    [ev] = handshakes(board(f"Handshake found!\nAP={AP}\nPair=M?/M2\n"))
    assert ev.data["pair"] == "M?/M2"


def test_a_first_line_inside_a_probe_name_begins_no_handshake() -> None:
    lines = ["Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for Handshake found!",
             f"AP={AP}", "Pair=M1/M2"]
    assert handshakes(lines) == []


def test_an_access_point_line_without_the_first_line_is_no_handshake() -> None:
    assert handshakes([f"AP={AP}", "Pair=M1/M2"]) == []


def test_a_broken_record_does_not_hold_back_the_next_one() -> None:
    lines = ["Handshake found!", "Unknown command", *board(_TRIPLE)]
    assert [ev.data["bssid"] for ev in handshakes(lines)] == [AP]


def test_the_handshake_becomes_an_eapol_capture_of_its_access_point() -> None:
    [ev] = handshakes(board(_TRIPLE))
    rec = TargetIngestor(pool=None)._event_to_capture(ev, "COM4")
    assert rec is not None
    assert rec.bssid == AP
    assert rec.capture_type == "eapol"
