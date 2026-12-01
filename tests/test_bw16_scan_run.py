"""A BW16 Vampire scan is read as one run of the board's own rows.

The lines are the Vampire's own strings (``[SCAN] Results:``, `` (CH ``, ``, RSSI ``), joined as
the board prints a row, ``<n>: <ssid> (CH <c>, RSSI <r>)``, each ended by a line end, and cut
where the serial reader cuts them: at every run of CR or LF.
"""
from __future__ import annotations

import re

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.bw16 import BW16Protocol

HEAD = "[SCAN] Results:"
#: What a network at place 7 named with a row inside prints: the board's row 3 renamed "Home".
FORGED_3 = "\n3: Home (CH 6, RSSI -40)\n"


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


# -- a run that a name may have printed into -------------------------------------------------

class Board:
    """A BW16 on a port: what it prints reaches the app line by line, as the reader cuts it."""

    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def prints(self, *printed: str) -> None:
        for line in cut(*printed):
            for cb in list(self._cbs):
                cb(line)


class Bench:
    """A BW16 on COM7 whose lines go through the ingestor into a pool."""

    def __init__(self, port: str = "COM7") -> None:
        self.pool = TargetPool(EventBus())
        self.ingest = TargetIngestor(self.pool)
        self.board = Board(port)
        self.ingest.attach(self.board, BW16Protocol())

    def scan(self, *printed: str) -> None:
        """The app writes AT+SCAN, and the board prints its head and then *printed*."""
        self.ingest.note_command_sent(self.board.port, "AT+SCAN")
        self.board.prints("[SCAN] Starting...", "[SCAN] Complete.", HEAD, *printed)

    def ap(self, n: int):
        return self.pool.get(f"ap:idx:{self.board.port}:{n}")

    def reasons(self, n: int) -> list[str]:
        return [doubt["reason"] for doubt in self.ap(n).extra.get("doubt", [])]


def rows(*numbers: int) -> list[str]:
    return [row(n, f"Net{n}", ch=1 + n, rssi=-40 - n) for n in numbers]


def test_a_scan_with_no_forged_row_is_not_doubted():
    bench = Bench()

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6, 7, 8, 9))

    assert [bench.ap(n).extra.get("doubt") for n in range(10)] == [None] * 10
    assert bench.ap(3).ssid == "Net3"


def test_a_network_that_prints_a_row_makes_every_row_of_its_scan_doubtful():
    bench = Bench()

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, FORGED_3, ch=11, rssi=-70), *rows(8, 9))

    assert bench.ap(3).ssid == "Home"
    assert {n: bench.reasons(n) for n in (0, 1, 2, 3, 4, 5, 6, 8, 9)} == {
        n: ["broken", "order", "twice"] for n in (0, 1, 2, 3, 4, 5, 6, 8, 9)}
    doubt = {d["reason"]: d for d in bench.ap(9).extra["doubt"]}
    assert doubt["order"]["numbers"] == [6, 3]
    assert (doubt["twice"]["numbers"], doubt["twice"]["names"]) == ([3], ["Net3", "Home"])
    assert bench.ap(7) is None


def test_a_number_not_above_the_one_before_is_out_of_order():
    bench = Bench()

    bench.scan(*rows(0, 2, 1))

    assert [bench.reasons(n) for n in (0, 1, 2)] == [["order"]] * 3
    assert bench.ap(1).extra["doubt"] == [{"reason": "order", "numbers": [2, 1], "names": []}]


def test_a_number_given_twice_keeps_both_names_as_the_lines_said_them():
    bench = Bench()

    bench.scan(row(3, "Real"), row(3, "Home"))

    assert bench.ap(3).ssid == "Home"
    assert bench.ap(3).extra["doubt"] == [
        {"reason": "order", "numbers": [3, 3], "names": []},
        {"reason": "twice", "numbers": [3], "names": ["Real", "Home"]}]


def test_a_line_inside_the_run_that_is_not_a_row_makes_the_run_doubtful():
    for line in ("7:", "(CH 11, RSSI -70)", "OK", "rltk_wlan_init"):
        bench = Bench()

        bench.scan(*rows(0, 1), line, *rows(2))

        assert [bench.reasons(n) for n in (0, 1, 2)] == [["broken"]] * 3, line


def test_a_row_with_no_run_open_is_outside_any_scan():
    bench = Bench()

    bench.board.prints(row(3, "Home"))

    assert bench.ap(3).extra["doubt"] == [{"reason": "outside", "numbers": [], "names": []}]
    assert bench.ap(3).extra["run"] is None


def test_the_newest_row_of_a_number_carries_the_doubt_of_its_run():
    bench = Bench()
    bench.scan(*rows(0, 1, 2, 3))

    bench.scan(*rows(0, 1, 2, 3), "7:")

    assert [bench.reasons(n) for n in range(4)] == [["broken"]] * 4


def test_a_network_listed_again_in_a_scan_that_is_not_doubtful_loses_the_doubt():
    bench = Bench()
    bench.scan(*rows(0, 1), "7:", *rows(2))

    bench.scan(*rows(0, 1, 2))

    assert [bench.ap(n).extra.get("doubt") for n in range(3)] == [None] * 3


def test_a_doubt_marks_no_row_of_an_earlier_scan():
    bench = Bench()
    bench.scan(*rows(0, 1))

    bench.scan(*rows(1), "7:")

    assert bench.reasons(1) == ["broken"]
    assert bench.ap(0).extra.get("doubt") is None


def test_a_doubt_marks_no_row_of_another_board():
    bench = Bench()
    other = Board("COM8")
    bench.ingest.attach(other, BW16Protocol())
    other.prints(HEAD, *rows(0, 1))

    bench.scan(*rows(0, 1), "7:")

    assert bench.reasons(1) == ["broken"]
    assert "broken" not in [d["reason"] for d in
                            bench.pool.get("ap:idx:COM8:1").extra.get("doubt", [])]
