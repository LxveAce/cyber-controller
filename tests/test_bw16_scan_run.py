"""A BW16 Vampire scan is read as one run of the board's own rows.

The lines are the Vampire's own strings (``[SCAN] Results:``, `` (CH ``, ``, RSSI ``), joined as
the board prints a row, ``<n>: <ssid> (CH <c>, RSSI <r>)``, each ended by a line end, and cut
where the serial reader cuts them: at every run of CR or LF.
"""
from __future__ import annotations

import re

from src.protocols.bw16 import BW16Protocol

HEAD = "[SCAN] Results:"


def row(n: int, ssid: str, ch: int = 6, rssi: int = -50) -> str:
    """What the board prints for its row *n*, a network named *ssid*, before its line end."""
    return f"{n}: {ssid} (CH {ch}, RSSI {rssi})"


def cut(*printed: str) -> list[str]:
    """The lines the serial reader hands over for what the board printed, each with its line
    end."""
    return [line for line in re.split(r"[\r\n]+", "".join(p + "\r\n" for p in printed)) if line]


def read(proto: BW16Protocol, *printed: str) -> list:
    """The events of *proto* for what the board printed, one for each line that gives one."""
    return [ev for ev in map(proto.parse_line, cut(*printed)) if ev is not None]


def found(events: list) -> list:
    return [ev for ev in events if ev.event_type == "ap_found"]


# -- a run -------------------------------------------------------------------------------------

def test_each_row_after_the_head_carries_the_run_it_came_in():
    proto = BW16Protocol()

    rows = found(read(proto, "[SCAN] Starting...", "[SCAN] Complete.", HEAD,
                      row(0, "Lab"), row(1, "Cafe"), row(2, "")))

    assert [(ev.data["index"], ev.data["run"]) for ev in rows] == [(0, 1), (1, 1), (2, 1)]


def test_a_second_head_begins_the_next_run():
    proto = BW16Protocol()

    rows = found(read(proto, HEAD, row(0, "Lab"), "[SCAN] Starting...", "[SCAN] Complete.",
                      HEAD, row(0, "Lab"), row(1, "Cafe")))

    assert [ev.data["run"] for ev in rows] == [1, 2, 2]


def test_a_tag_line_of_the_board_ends_the_run():
    for tag in ("[SCAN] Complete.", "[ERROR] Scan failed", "[DEAUTH] Deauthing: Lab",
                "[BEACON] Spamming SSID: x", "[SYSTEM] Attack stopped.", "[OTHER] x"):
        proto = BW16Protocol()

        rows = found(read(proto, HEAD, row(0, "Lab"), tag, row(1, "Cafe")))

        assert [ev.data["run"] for ev in rows] == [1, None], tag


def test_a_head_inside_a_line_begins_no_run():
    proto = BW16Protocol()

    rows = found(read(proto, "[SCAN] Results: 3", row(0, "Lab")))

    assert rows[0].data["run"] is None
