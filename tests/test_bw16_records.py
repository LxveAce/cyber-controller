"""A BW16's plain answers are frozen records, and the rows of its scan keep the dict that says
why a row may not be the board's.
"""
from __future__ import annotations

import dataclasses
import logging
import threading

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.observe.feed import AtClose
from src.core.serial_handler import SerialConnection, _CappedLine
from src.core.target_ingest import TargetIngestor
from src.protocols import bw16, events
from src.protocols.base import ParsedEvent
from src.protocols.events import BoardSaid, Event, LineKind, Sighting, TextLine
from tests.test_fix_cc_sub_audit import _run, _Scripted


class FakeConnection:
    """A connection as far as the ingestor uses one. It opens no port."""

    is_connected = True
    port = "SYNTHETIC_BW16"

    def __init__(self) -> None:
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)


def through(*lines: str) -> tuple[list[Event], list[tuple]]:
    """What a listener on the feed and what an observer is handed for *lines*."""
    got, seen, connection = [], [], FakeConnection()
    ingestor = TargetIngestor(TargetPool(EventBus()))
    try:
        ingestor.feed.on(lambda event, heard: got.append(event), Event, name="a test's mailbox",
                         queue=256, at_close=AtClose.DROP)
        ingestor.add_event_observer(
            lambda event, port: seen.append((event.event_type, dict(event.data))))
        ingestor.attach(connection, bw16.BW16Protocol())
        for line in lines:
            for callback in list(connection.callbacks):
                callback(line)
        assert ingestor.feed.idle(10.0), "the mailbox never emptied"
    finally:
        ingestor.close()
    return got, seen


# Each line, the name of the record it gives, its fields and its old name. The class is looked
# up when its case runs, so one that is missing fails its own case.
CASES = [
    ("[ERROR] Unknown command: AT", "TaggedError",
     dict(ok=False, tag="ERROR", message="Unknown command: AT"), "status"),
    ("[error]", "TaggedError", dict(ok=False, tag="ERROR", message=None), "status"),
    ("[SCAN] Starting...", "TaggedLine", dict(tag="SCAN", message="Starting..."), "info"),
    ("[SCAN] Results:", "TaggedLine", dict(tag="SCAN", message="Results:"), "info"),
    ("[sys]", "TaggedLine", dict(tag="SYS", message=None), "info"),
    ("OK", "Answered", dict(ok=True, message=None), "status"),
    ("ok: scanning", "Answered", dict(ok=True, message="scanning"), "status"),
    ("ERROR: invalid index", "Answered", dict(ok=False, message="invalid index"), "status"),
    ("rltk_wlan_init", "TextLine", dict(text="rltk_wlan_init", kind=LineKind.INFO), "info"),
]


@pytest.mark.parametrize("line, kind, fields, old", CASES, ids=[case[0] for case in CASES])
def test_a_line_gives_its_record_with_these_fields_once(line, kind, fields, old):
    (made,), (seen,) = through(line)
    assert type(made) is getattr(bw16, kind)
    assert {field.name: getattr(made, field.name) for field in dataclasses.fields(made)} == fields
    # Neither a sighting nor what a board says of itself: no lamp and no gate rests on it.
    assert not isinstance(made, (Sighting, BoardSaid))
    # A key the line did not fill is left out for the old readers, as it always was.
    assert seen == (old, {"message" if name == "text" else name: value
                          for name, value in fields.items()
                          if value is not None and name != "kind"})


def test_a_row_and_a_doubt_keep_the_dict_that_says_why():
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    made = [parser.parse_line(line) for line in (
        "[SCAN] Results:", "0: Home (CH 1, RSSI -42)", "1: Cut", "2: Lab (CH 44, RSSI -46)")]
    assert [type(event) for event in made[1:]] == [ParsedEvent] * 3
    broken = {"reason": "broken", "numbers": [], "names": []}
    assert made[2].data == {"run": 1, "doubt": [broken]}
    assert made[3].data["doubt"] == [broken]


@pytest.mark.parametrize("cut", [_CappedLine(" " * 65_537), " " * 65_537, _CappedLine(" ")],
                         ids=["capped", "too long", "tail"])
def test_only_a_cut_blank_line_puts_the_open_scan_in_doubt(cut):
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    parser.parse_line("[SCAN] Results:")
    assert parser.parse_line(" " * 65_536) is None
    before = parser.parse_line("0: Before (CH 1, RSSI -40)")
    assert "doubt" not in before.data
    said = parser.parse_line(cut)
    assert said.event_type == "scan_doubt"
    assert said.data == {"run": 1, "doubt": [{"reason": "broken", "numbers": [], "names": []}]}
    after = parser.parse_line("1: After (CH 1, RSSI -42)")
    assert (after.data["run"], after.data["doubt"]) == (1, said.data["doubt"])


@pytest.mark.parametrize("line", [case[0] for case in CASES])
def test_no_answer_past_the_bound_gives_a_record(line):
    # The reader may have cut it, so what it seems to say is not taken.
    assert through(line.ljust(65_537), _CappedLine(line + "x" * 65_537)) == ([], [])
    assert len(through(line.ljust(65_536))[0]) == 1


def test_a_tag_line_past_the_bound_still_ends_the_scan_list():
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    parser.parse_line("[SCAN] Results:")
    assert parser.parse_line("[SCAN] Complete.".ljust(65_537)) is None
    assert parser.parse_line("7: Late (CH 1, RSSI -40)").data["run"] is None


def test_a_scan_head_past_the_bound_opens_no_run_so_its_rows_are_doubtful():
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    assert parser.parse_line("[SCAN] Results:".ljust(65_537)) is None
    row = parser.parse_line("0: Home (CH 1, RSSI -42)")
    assert row.data["run"] is None
    assert [doubt["reason"] for doubt in row.data["doubt"]] == ["outside"]
    # The list may be that head's still, so a head after its rows is not known for the board's.
    parser.parse_line("[SCAN] Results:")
    row = parser.parse_line("0: Home (CH 1, RSSI -42)")
    assert [doubt["reason"] for doubt in row.data["doubt"]] == ["still_listing"]


def test_a_cut_row_past_the_bound_still_marks_the_rows_listed_before_it():
    connection, pool, parser = FakeConnection(), TargetPool(EventBus()), bw16.BW16Protocol()
    ingestor = TargetIngestor(pool)
    try:
        ingestor.attach(connection, parser)
        parser.note_command("AT+SCAN")
        for line in ("[SCAN] Results:", "0: Home (CH 1, RSSI -42)", _CappedLine("x" * 65_537)):
            connection.callbacks[0](line)
    finally:
        ingestor.close()
    (row,) = pool.all()
    assert [doubt["reason"] for doubt in row.extra["doubt"]] == ["broken"]


def test_a_line_longer_than_a_record_holds_gives_nothing_and_a_short_one_its_text():
    made, seen = through(_CappedLine("x" * 65_537), _CappedLine("x" + " " * 65_536),
                         _CappedLine("x" * 80))
    assert made == [TextLine(text="x" * 80, kind=LineKind.INFO)]
    assert type(made[0].text) is str
    assert seen == [("info", {"message": "x" * 80})]


def test_a_line_too_long_to_keep_still_makes_its_scan_doubtful():
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    assert parser.parse_line("x" * 65_537) is None
    parser.parse_line("[SCAN] Results:")
    row = parser.parse_line("0: Home (CH 1, RSSI -42)")
    assert [doubt["reason"] for doubt in row.data["doubt"]] == ["still_listing"]


@pytest.mark.parametrize("head", ["[ERROR] ", "[SYS] ", "ERROR: "])
def test_an_answer_past_the_bound_costs_that_line_alone_and_is_logged(head, monkeypatch, caplog):
    # Each refusal is logged once in a run of the app, and another case may have met this one.
    monkeypatch.setattr(events, "_told", set())
    with caplog.at_level(logging.ERROR):
        made, _seen = through(head + "x" * 65_537, "next")
    assert [event.data for event in made] == [{"message": "next"}]
    (told,) = [entry.getMessage() for entry in caplog.records]
    assert told.startswith("bw16 gave no ")


@pytest.mark.parametrize("line", ["[ERROR] SSID not found", "OK", "[SCAN] Results:"])
def test_the_end_of_a_line_the_reader_cut_is_text_and_no_answer(line):
    made, _seen = through(_CappedLine(line))
    assert made == [TextLine(text=line, kind=LineKind.INFO)]


def test_a_scan_head_at_the_end_of_a_cut_line_opens_no_run():
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    parser.parse_line(_CappedLine("[SCAN] Results:"))
    row = parser.parse_line("0: Home (CH 1, RSSI -42)")
    assert row.data["run"] is None and row.data["doubt"]


ROWS = ["0: Home (CH 1, RSSI -42)", "[0] Home ch:6 -42dBm AA:BB:CC:DD:EE:FF"]


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("cut", [_CappedLine, lambda row: row.ljust(65_537)], ids=["end", "too long"])
def test_no_row_of_a_cut_line_is_taken_for_a_network(row, cut):
    parser = bw16.BW16Protocol()
    assert getattr(parser.parse_line(cut(row)), "event_type", "") != "ap_found"
    parser.note_command("AT+SCAN")
    parser.parse_line("[SCAN] Results:")
    parser.parse_line("0: Before (CH 1, RSSI -40)")
    said = parser.parse_line(cut(row))
    assert said.event_type == "scan_doubt"
    assert said.data == {"run": 1, "doubt": [{"reason": "broken", "numbers": [], "names": []}]}
    # The run goes on, under that doubt.
    after = parser.parse_line("1: After (CH 1, RSSI -40)")
    assert (after.data["run"], after.data["doubt"]) == (1, said.data["doubt"])


@pytest.mark.parametrize("row", ROWS)
def test_the_reader_s_end_of_a_long_line_puts_no_network_in_the_list(row):
    lines, whole = [], threading.Event()
    conn = SerialConnection("SYNTHETIC_BW16")
    conn.on_line(lambda line: (lines.append(line), whole.set() if len(lines) == 4 else None))
    conn._serial = _Scripted([b"[SCAN] Results:\n0: Before (CH 1, RSSI -40)\n", *[b"x" * 1024] * 65,
                              row.encode() + b"\n"])
    reader = _run(conn)
    try:
        assert whole.wait(5.0)
    finally:
        conn._stop_event.set()
        reader.join(5.0)
    parser = bw16.BW16Protocol()
    parser.note_command("AT+SCAN")
    said = [parser.parse_line(line) for line in lines]
    assert [getattr(each, "event_type", "") for each in said[1:3]] == ["ap_found", "scan_doubt"]
    assert said[3] == TextLine(text=row, kind=LineKind.INFO)
