"""A BW16 Vampire scan is read as one run of the board's own rows.

The lines are the Vampire's own strings (``[SCAN] Results:``, `` (CH ``, ``, RSSI ``), joined as
the board prints a row, ``<n>: <ssid> (CH <c>, RSSI <r>)``, each ended by a line end, and cut
where the serial reader cuts them: at every run of CR or LF.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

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

    def writes(self, command: str) -> None:
        """The app writes *command* to the board, and tells the ingestor before the write and
        after it, as every send of the app does."""
        self.ingest.note_command_writing(self.board.port, command)
        self.ingest.note_command_sent(self.board.port, command)

    def scan(self, *printed: str) -> None:
        """The app writes AT+SCAN, and the board prints its head and then *printed*."""
        self.writes("AT+SCAN")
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


def test_a_hidden_network_at_a_number_shows_no_name_an_earlier_scan_had_there():
    bench = Bench()
    bench.scan(*rows(0, 1, 2), row(3, "Real"), "7:", row(3, "Home"))
    assert (bench.ap(3).ssid, bench.reasons(3)) == ("Home", ["broken", "order", "twice"])

    bench.scan(row(0, "a"), row(1, "b"), row(2, "c"), row(3, "", ch=136, rssi=-77))

    hidden = bench.ap(3)
    assert (hidden.ssid, hidden.channel, hidden.rssi) == ("", 136, -77)
    assert (hidden.extra["index"], hidden.extra["run"], hidden.extra.get("doubt")) == (3, 2, None)


def test_a_number_listed_again_with_its_name_keeps_when_the_app_first_saw_it():
    bench = Bench()
    bench.scan(*rows(0))
    bench.ap(0).timestamp = first = datetime(2020, 1, 2, tzinfo=timezone.utc)

    bench.scan(*rows(0))

    assert (bench.ap(0).ssid, bench.ap(0).timestamp) == ("Net0", first)


def test_another_network_at_a_number_is_first_seen_when_it_was_listed_there():
    from src.core.target_export import targets_to_csv
    from src.models.target import Target, TargetType
    pool = TargetPool(EventBus())
    home, office, hidden = (datetime(2020, 1, 2, hour, tzinfo=timezone.utc) for hour in (9, 14, 15))
    pool.add(Target(mac="idx:COM4:3", target_type=TargetType.AP, ssid="Home", timestamp=home))

    pool.add(Target(mac="idx:COM4:3", target_type=TargetType.AP, ssid="Office", timestamp=office))
    office_row = targets_to_csv(pool.all()).splitlines()[1]
    pool.add(Target(mac="idx:COM4:3", target_type=TargetType.AP, ssid="", timestamp=hidden))

    assert office_row.split(",")[8] == office.isoformat()
    assert pool.get("ap:idx:COM4:3").timestamp == hidden


def test_a_known_limit_a_name_that_closes_its_own_row_after_the_last_prints_a_row_unseen():
    # A known limit of the reading: on the board's last row, a name that closes its row and
    # prints a whole row after it gives two rows whose numbers rise, and nothing comes between
    # them. No rule of the parser tells them from two networks, so neither is doubted. The
    # action by number says instead what the board acts on, whatever the app shows.
    bench = Bench()

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6, 7), row(8, "X (CH 1, RSSI -1)\n9: E"))

    assert [(bench.ap(n).ssid, bench.ap(n).extra.get("doubt")) for n in (8, 9)] == [
        ("X", None), ("E", None)]


#: What a doubtful run says once the names of its older rows went.
NAMES_WENT = {"reason": "names_went", "numbers": [256], "names": []}


def test_a_run_keeps_the_names_of_its_newest_256_rows_and_says_when_older_ones_went():
    proto = BW16Protocol()
    proto.reset_scan_index()

    events = found(read(proto, HEAD, *[row(n, f"Net{n}") for n in range(258)], row(1, "Home"),
                        row(257, "Again")))

    assert [d for d in events[-2].data["doubt"]] == [
        {"reason": "order", "numbers": [257, 1], "names": []}, NAMES_WENT]
    assert events[-1].data["doubt"] == [
        {"reason": "order", "numbers": [257, 1], "names": []},
        {"reason": "twice", "numbers": [257], "names": ["Net257", "Again"]}, NAMES_WENT]


def test_a_run_with_no_doubt_says_nothing_of_the_names_that_went():
    proto = BW16Protocol()
    proto.reset_scan_index()

    events = found(read(proto, HEAD, *[row(n, f"Net{n}") for n in range(300)]))

    assert [ev.data.get("doubt") for ev in events] == [None] * 300


def test_a_run_whose_names_went_says_so_from_the_line_that_makes_it_doubtful():
    proto = BW16Protocol()
    proto.reset_scan_index()

    events = read(proto, HEAD, *[row(n, f"Net{n}") for n in range(257)], "7:")

    assert events[-1].event_type == "scan_doubt"
    assert events[-1].data["doubt"] == [
        {"reason": "broken", "numbers": [], "names": []}, NAMES_WENT]


def test_a_run_keeps_the_names_of_256_rows_and_no_fewer():
    proto = BW16Protocol()
    proto.reset_scan_index()

    events = found(read(proto, HEAD, *[row(n, f"Net{n}") for n in range(256)], row(0, "Again")))

    assert events[-1].data["doubt"] == [
        {"reason": "order", "numbers": [255, 0], "names": []},
        {"reason": "twice", "numbers": [0], "names": ["Net0", "Again"]}]


def test_a_command_that_is_no_scan_leaves_the_list_and_its_numbers_as_they_are():
    bench = Bench()
    bench.scan(*rows(0, 1))

    bench.writes("AT+STOP")
    bench.board.prints(*rows(2, 3))

    assert [bench.ap(n).extra["index"] for n in range(4)] == [0, 1, 2, 3]
    assert [bench.ap(n).extra.get("doubt") for n in range(4)] == [None] * 4


def test_a_write_of_a_command_that_is_no_scan_that_failed_takes_back_nothing():
    bench = Bench()
    bench.scan(*rows(0, 1))

    take_back = bench.ingest.note_command_writing("COM7", "AT+STOP")
    take_back()
    bench.board.prints(*rows(2))

    assert (bench.ap(2).extra["run"], bench.ap(2).extra.get("doubt")) == (1, None)


def test_a_parser_with_no_word_on_restarts_is_noted_as_before():
    from src.protocols.marauder import MarauderProtocol
    ingest = TargetIngestor(TargetPool(EventBus()))
    ingest.attach(Board("COM9"), MarauderProtocol())

    assert callable(ingest.note_command_writing("COM9", "scanap"))


def test_a_number_listed_again_is_seen_last_and_told_as_seen_again():
    bench = Bench()
    added: list[str] = []
    bench.pool.bus.subscribe("target.added", lambda _topic, payload: added.append(payload["mac"]))
    bench.scan(*rows(0, 1))

    bench.scan(row(0, "Other"))

    assert added == ["idx:COM7:0", "idx:COM7:1"]
    assert [t.key for t in bench.pool.all()] == ["ap:idx:COM7:1", "ap:idx:COM7:0"]


def test_a_name_is_shown_without_a_lone_half_of_a_pair():
    from src.core.action_resolver import shown_name

    assert shown_name("a\ud800b") == "ab"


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


# -- a new scan --------------------------------------------------------------------------------

def bw16_resolver(port: str = "COM7"):
    from types import SimpleNamespace

    from src.core.action_resolver import ActionResolver
    board = SimpleNamespace(port=port, firmware="bw16", name="bw16")
    return ActionResolver(SimpleNamespace(list_connected=lambda: [board]))


def deauth_lines(bench: Bench, n: int) -> list:
    return [action.lines for offer in bw16_resolver().offers(bench.ap(n))
            for action in offer.actions if action.name == "Deauth (this index)"]


def test_a_new_scan_takes_every_number_of_the_last_until_the_board_lists_it_again():
    bench = Bench()
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6, 7))
    assert deauth_lines(bench, 7) == [("AT+DEAUTHIDX=7",)]

    bench.writes("AT+SCAN")

    assert [bench.ap(n).extra.get("index") for n in range(8)] == [None] * 8
    assert [deauth_lines(bench, n) for n in range(8)] == [[]] * 8
    assert [bench.ap(n).ssid for n in range(8)] == [f"Net{n}" for n in range(8)]
    bench.board.prints("[SCAN] Starting...", "[SCAN] Complete.", HEAD, *rows(0, 1))
    assert [deauth_lines(bench, n) for n in (0, 1, 2)] == [
        [("AT+DEAUTHIDX=0",)], [("AT+DEAUTHIDX=1",)], []]


def test_the_board_says_which_commands_start_its_list_again():
    proto = BW16Protocol()

    assert [proto.restarts_list(c) for c in ("AT+SCAN", " at+scan ", "AT+SCAN=1", "AT+SCAN 2",
                                             "AT+STOP", "AT+DEAUTHIDX=3",
                                             "AT+BEACONRANDOM=5")] == [
        True, True, True, True, False, False, False]


def test_at_scan_with_text_after_it_takes_the_numbers_of_the_last_scan():
    bench = Bench()
    bench.scan(*rows(0, 1, 2))

    bench.writes("AT+SCAN=1")

    assert [bench.ap(n).extra.get("index") for n in range(3)] == [None] * 3


def test_a_row_with_no_head_since_the_app_wrote_at_scan_is_outside():
    bench = Bench()
    bench.scan(*rows(0, 1))

    bench.writes("AT+SCAN")
    bench.board.prints(*rows(2))

    assert bench.ap(2).extra["run"] is None
    assert bench.reasons(2) == ["outside"]


def test_a_head_the_app_did_not_start_a_scan_for_begins_a_doubtful_run():
    bench = Bench()
    bench.board.prints(HEAD, *rows(0, 1))
    assert [bench.reasons(n) for n in (0, 1)] == [["outside"]] * 2

    bench.scan(*rows(0, 1))
    assert [bench.ap(n).extra.get("doubt") for n in (0, 1)] == [None] * 2

    bench.board.prints(HEAD, *rows(0, 1))
    assert [bench.reasons(n) for n in (0, 1)] == [["outside"]] * 2


def test_a_head_a_network_name_printed_ends_the_board_s_run_and_begins_a_doubtful_one():
    bench = Bench()

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, "\n[SCAN] Results:\n", ch=1, rssi=-50),
               row(8, FORGED_3, ch=11, rssi=-70))

    # The cut lines: "7:" (broken, run 1), the head (run 2, which the app saw no scan start),
    # "(CH 1, RSSI -50)" (broken, run 2), "8:", "3: Home (CH 6, RSSI -40)" (the first row of
    # run 2) and "(CH 11, RSSI -70)".
    assert (bench.ap(3).ssid, bench.ap(3).extra["run"]) == ("Home", 2)
    assert bench.reasons(3) == ["outside", "broken"]
    assert {n: bench.reasons(n) for n in (0, 1, 2, 4, 5, 6)} == {
        n: ["broken"] for n in (0, 1, 2, 4, 5, 6)}


def test_a_head_that_begins_a_clean_list_inside_the_board_s_run_is_still_doubtful():
    bench = Bench()

    # 21 bytes: the board's tail " (CH 11, RSSI -70)" closes the forged row 0.
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, "\n[SCAN] Results:\n0: x", ch=11, rssi=-70),
               *rows(8, 9))

    assert (bench.ap(0).ssid, bench.ap(0).extra["run"]) == ("x", 2)
    assert {n: bench.reasons(n) for n in (0, 8, 9)} == {n: ["outside"] for n in (0, 8, 9)}


def test_a_tag_line_a_name_printed_ends_the_run_and_leaves_the_rest_outside_any():
    bench = Bench()

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, "\n[SCAN] Complete.\n", ch=11, rssi=-70),
               *rows(8, 9))

    assert {n: bench.reasons(n) for n in (0, 6)} == {n: ["broken"] for n in (0, 6)}
    assert {n: (bench.ap(n).extra["run"], bench.reasons(n)) for n in (8, 9)} == {
        n: (None, ["outside"]) for n in (8, 9)}


def test_a_head_after_a_list_two_names_ended_is_still_not_the_board_s():
    bench = Bench()

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, "\n[X]\n", ch=11, rssi=-70),
               row(8, "\n[SCAN] Results:\n0: x", ch=12, rssi=-71), *rows(9))

    assert (bench.ap(0).ssid, bench.ap(0).extra["run"]) == ("x", 2)
    assert {n: bench.reasons(n) for n in (0, 9)} == {n: ["outside"] for n in (0, 9)}


#: The doubt of a run whose head came after lines of the list before the scan the app wrote.
STILL_LISTING = {"reason": "still_listing", "numbers": [], "names": []}


def test_a_head_after_lines_of_the_last_list_is_not_taken_for_the_new_one():
    proto = BW16Protocol()
    read(proto, HEAD, row(7, "a", ch=1))
    proto.note_command("AT+SCAN")

    # The board ends its last list before it reads AT+SCAN. Its row 8 is named
    # "x\n[SCAN] Results:\n0: Evil" and closed by the board's own tail.
    forged = found(read(proto, row(8, "x\n[SCAN] Results:\n0: Evil", ch=6, rssi=-40)))
    real = found(read(proto, "[SCAN] Starting...", "[SCAN] Complete.", HEAD,
                      row(0, "Real", ch=1, rssi=-30)))

    assert [(ev.data["ssid"], ev.data["doubt"]) for ev in forged + real] == [
        ("Evil", [STILL_LISTING]), ("Real", [STILL_LISTING])]


def test_a_second_head_a_name_prints_buys_no_clean_run_either():
    bench = Bench()
    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6))
    bench.writes("AT+SCAN")

    bench.board.prints(row(7, "x\n[SCAN] Results:\n0: Evil", ch=6, rssi=-40),
                       row(8, "y\n[SCAN] Results:\n0: Evil2", ch=6, rssi=-40))
    assert (bench.ap(0).ssid, bench.reasons(0)) == ("Evil2", ["still_listing"])

    bench.board.prints("[SCAN] Starting...", "[SCAN] Complete.", HEAD, *rows(0, 1))
    assert [bench.reasons(n) for n in (0, 1)] == [["still_listing"]] * 2


def test_a_row_of_the_last_list_after_the_note_makes_the_new_list_doubtful():
    bench = Bench()
    bench.scan(*rows(0, 1))
    bench.writes("AT+SCAN")

    bench.board.prints(*rows(2), "[SCAN] Starting...", "[SCAN] Complete.", HEAD, *rows(0, 1))

    assert [bench.reasons(n) for n in (0, 1)] == [["still_listing"]] * 2
    assert bench.reasons(2) == ["outside"]


def test_the_next_scan_that_begins_cleanly_is_not_doubtful():
    bench = Bench()
    bench.scan(*rows(0, 1))
    bench.writes("AT+SCAN")
    bench.board.prints(*rows(2), HEAD, *rows(0, 1))

    bench.scan(*rows(0, 1))

    assert [bench.ap(n).extra.get("doubt") for n in (0, 1)] == [None] * 2


def test_a_scan_whose_write_failed_leaves_the_last_list_still_printing():
    bench = Bench()
    bench.scan(*rows(0, 1))
    bench.writes("AT+SCAN")
    bench.board.prints(*rows(2))

    bench.ingest.note_command_writing(bench.board.port, "AT+SCAN")()
    bench.board.prints("[SCAN] Starting...", "[SCAN] Complete.", HEAD, *rows(0, 1))

    assert [bench.reasons(n) for n in (0, 1)] == [["still_listing"]] * 2


def test_a_row_after_the_board_s_list_ended_says_nothing_of_a_list_still_printing():
    bench = Bench()
    bench.scan(*rows(0, 1), row(2, "\n[SCAN] Complete.\n", ch=11, rssi=-70), *rows(3))

    bench.board.prints(HEAD, *rows(0))

    assert (bench.reasons(3), bench.reasons(0)) == (["outside"], ["outside"])


def test_a_known_limit_a_head_whose_row_came_before_the_note_is_taken_for_the_board_s():
    # A known limit of the reading: the note of AT+SCAN can fall between the lines of one row
    # of the last list. When the row's own number came before it and the head a name wrote
    # after it, nothing of the last list came between the note and that head, so it is taken
    # for the board's own. The action by number says what the board acts on, whatever the app
    # shows, and the list the board prints after it is doubtful.
    bench = Bench()
    bench.scan(*rows(0, 1))
    forged = cut(row(2, "x\n[SCAN] Results:\n0: Evil", ch=6, rssi=-40))

    bench.board.prints(forged[0])
    bench.writes("AT+SCAN")
    bench.board.prints(*forged[1:])

    assert (bench.ap(0).ssid, bench.ap(0).extra.get("doubt")) == ("Evil", None)
    bench.board.prints("[SCAN] Starting...", "[SCAN] Complete.", HEAD, *rows(0))
    assert bench.reasons(0) == ["outside"]


# -- a bracket row -----------------------------------------------------------------------------

def test_a_bracket_row_is_kept_by_its_number_and_its_address_as_what_the_line_said():
    bench = Bench()

    bench.scan("[0] a 00:11:22:33:44:55")

    assert bench.pool.get("ap:00:11:22:33:44:55") is None
    assert [t.key for t in bench.pool.all()] == ["ap:idx:COM7:0"]
    assert bench.ap(0).extra["said_bssid"] == "00:11:22:33:44:55"
    assert bench.ap(0).vendor == ""


def test_a_network_named_with_a_bracket_row_inside_makes_no_access_point_of_its_address():
    bench = Bench()

    bench.scan(*rows(0, 1, 2), row(3, "\n[0] a 00:11:22:33:44:55\n", ch=11, rssi=-70))

    assert bench.pool.get("ap:00:11:22:33:44:55") is None
    assert bench.ap(0).ssid == "a"
    assert bench.reasons(0) == ["broken", "order", "twice"]


def test_a_bracket_row_gives_no_bssid_and_says_what_its_line_said():
    event = BW16Protocol().parse_line("[10] FiveGigNet  ch:149  -67dBm  11:22:33:44:55:66")

    assert "bssid" not in event.data
    assert event.data["said_bssid"] == "11:22:33:44:55:66"


def test_what_a_line_said_goes_when_the_board_lists_the_number_again_without_it():
    bench = Bench()
    bench.scan("[0] a 00:11:22:33:44:55")

    bench.scan(row(0, "a"))

    assert "said_bssid" not in bench.ap(0).extra


# -- what claims the board ---------------------------------------------------------------------

def test_the_vampire_s_ready_line_claims_the_board():
    proto = BW16Protocol()

    assert proto.identify("[Vampire Deauther Ready]") is True
    assert proto.identify("  [Vampire Deauther Ready]\r") is True


def test_a_marker_inside_a_line_claims_nothing():
    proto = BW16Protocol()

    for line in ("3: AT+ (CH 1, RSSI -50)", row(3, "AmebaD"), row(3, "rltk_wlan"),
                 row(3, "x AT+SCAN"), "[SCAN] Results: AT+", "[Vampire Deauther Ready] x",
                 "x [Vampire Deauther Ready]",
                 "Booting AmebaD...", "[ERROR] Unknown command: help"):
        assert proto.identify(line) is False, line


def test_a_line_that_begins_with_a_marker_claims_the_board():
    proto = BW16Protocol()

    for line in ("AT+SCAN", "RTL_HalBleMacInit: done", "rltk_wlan_init", "hci_read_rom_check",
                 "AmebaD SDK", "  AT+STOP"):
        assert proto.identify(line) is True, line


# -- what each line gives, and what each mark reaches ------------------------------------------

def test_the_first_line_that_is_no_row_says_the_run_is_doubtful_and_the_rest_say_what_they_are():
    proto = BW16Protocol()
    proto.reset_scan_index()

    events = read(proto, HEAD, row(0, "a"), "7:", "OK", row(1, "b"), row(0, "c"))

    assert [ev.event_type for ev in events] == [
        "info", "ap_found", "scan_doubt", "status", "ap_found", "ap_found"]
    assert events[2].data == {"run": 1, "doubt": [{"reason": "broken", "numbers": [],
                                                    "names": []}]}
    # Each row keeps the doubts its run had when it came.
    assert "doubt" not in events[1].data
    assert [d["reason"] for d in events[4].data["doubt"]] == ["broken"]
    assert [d["reason"] for d in events[5].data["doubt"]] == ["broken", "order", "twice"]


def test_a_target_is_told_again_only_when_its_doubt_changes():
    bench = Bench()
    told: list[str] = []
    bench.pool.bus.subscribe(
        "target.updated", lambda _topic, payload: told.append(payload["mac"]))

    bench.scan(*rows(0, 1, 2, 3, 4, 5, 6), row(7, FORGED_3, ch=11, rssi=-70), *rows(8, 9))

    # Once for "7:" (broken), once for the forged row 3 (order and twice).
    assert told.count("idx:COM7:0") == 2


def test_a_doubt_marks_no_row_of_an_earlier_run_that_still_holds_its_number():
    bench = Bench()
    bench.scan(*rows(0, 1))

    bench.board.prints(HEAD, *rows(1))

    assert bench.reasons(1) == ["outside"]
    assert (bench.ap(0).extra["index"], bench.ap(0).extra.get("doubt")) == (0, None)


def test_a_doubt_marks_no_row_that_lost_its_number_to_a_parser_before():
    bench = Bench()
    bench.scan(*rows(0, 1))
    bench.ingest.attach(bench.board, BW16Protocol())

    bench.scan(*rows(1), "7:")

    assert bench.reasons(1) == ["broken"]
    assert (bench.ap(0).extra["run"], bench.ap(0).extra.get("doubt")) == (1, None)


def test_a_row_outside_any_scan_marks_no_other_target_of_its_port():
    from src.models.target import Target, TargetType
    bench = Bench()
    bench.pool.add(Target(mac="AA:BB:CC:DD:EE:01", target_type=TargetType.AP,
                          device_source="COM7", extra={"index": 4}))

    bench.board.prints(*rows(3))

    assert bench.reasons(3) == ["outside"]
    assert "doubt" not in bench.pool.get("ap:AA:BB:CC:DD:EE:01").extra


def test_an_action_that_does_not_act_on_the_number_carries_no_doubt(monkeypatch):
    from types import SimpleNamespace

    from src.core import action_resolver
    from src.models.action import ActionCategory, TargetAction
    bench = Bench()
    bench.board.prints(*rows(3))
    table = SimpleNamespace(TARGET_ACTIONS={bench.ap(3).target_type: [
        TargetAction("By name", "AT+DEAUTH={ssid}", "", ActionCategory.ATTACK),
        TargetAction("By number", "AT+DEAUTHIDX={index}", "", ActionCategory.ATTACK)]})
    monkeypatch.setattr(action_resolver, "get_protocol_module", lambda name: table)

    [offer] = bw16_resolver().offers(bench.ap(3))

    assert [(a.name, bool(a.doubt)) for a in offer.actions] == [
        ("By name", False), ("By number", True)]
    # A doubt is said with the names it is about, also on a board that says nothing of its
    # numbers.
    assert [(a.name, a.names) for a in offer.actions] == [
        ("By name", ()), ("By number", ((3, "Net3"),))]


def test_every_action_on_a_bw16_s_number_says_the_board_acts_on_its_own_row():
    bench = Bench()
    bench.scan(*rows(0, 1, 2, 3))

    [offer] = bw16_resolver().offers(bench.ap(3))

    assert [(a.name, a.note) for a in offer.actions] == [(
        "Deauth (this index)",
        "The board acts on its own row 3, and the name the app shows for it was read from the "
        "board's list, which a device nearby can write into.")]


def test_an_action_on_a_name_carries_no_note(monkeypatch):
    from types import SimpleNamespace

    from src.core import action_resolver
    from src.models.action import ActionCategory, TargetAction
    from src.protocols import bw16
    bench = Bench()
    bench.scan(*rows(3))
    table = SimpleNamespace(NUMBER_NOTE=bw16.NUMBER_NOTE, TARGET_ACTIONS={
        bench.ap(3).target_type: [
            TargetAction("By name", "AT+DEAUTH={ssid}", "", ActionCategory.ATTACK),
            TargetAction("By number", "AT+DEAUTHIDX={index}", "", ActionCategory.ATTACK)]})
    monkeypatch.setattr(action_resolver, "get_protocol_module", lambda name: table)

    [offer] = bw16_resolver().offers(bench.ap(3))

    assert [(a.name, bool(a.note)) for a in offer.actions] == [
        ("By name", False), ("By number", True)]


def test_an_action_on_the_number_another_firmware_gave_carries_that_firmware_s_own_note():
    from types import SimpleNamespace

    from src.core.action_resolver import ActionResolver
    from src.models.target import Target, TargetType
    from src.protocols.marauder import NUMBER_NOTE as MARAUDER_NOTE
    board = SimpleNamespace(port="COM3", firmware="marauder", name="marauder")
    seen = Target(mac="AA:BB:CC:DD:EE:01", target_type=TargetType.AP, ssid="Lab",
                  device_source="COM3", extra={"index": 3})

    [offer] = ActionResolver(SimpleNamespace(list_connected=lambda: [board])).offers(seen)

    assert {a.name: (a.note, a.names) for a in offer.actions if a.uses_index}["Deauth AP"] == (
        MARAUDER_NOTE.format(index=3), ((3, "Lab"),))
