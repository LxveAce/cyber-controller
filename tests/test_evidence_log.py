"""A survey's log read from its end, counted and its two marks found."""

import json

import pytest

from src.core.alerts import evidence_log
from src.core.alerts.evidence_log import EvidenceLog, export_line, redacted
from src.core.field.alert import Alert

LONGEST = 65536


def entry(number=0, **changes):
    row = dict(id=f"alert-{number}", time_utc=1_800_000_000 + number, category="camera", label="Camera",
               confidence="medium", evidence=("Name matches",), transport="ble",
               key=f"02:00:00:00:{number >> 8:02X}:{number & 255:02X}", name=f"Name {number}",
               vendor="Maker", rssi_peak=-50, count=1, first_seen=1_800_000_000, last_seen=1_800_000_000,
               sources=(), receiver={"lat": 3.25, "lon": -4.125}, priority=1, state="new", incident="",
               session_id=None)
    return Alert(**row | changes)


def text(number=0):
    return json.dumps(entry(number).to_json(), separators=(",", ":"))


@pytest.fixture
def log(tmp_path):
    return EvidenceLog(tmp_path / "recon" / "recon_20261225-140211.jsonl")


def write(log, *lines, end="\n"):
    log.path.parent.mkdir(exist_ok=True)
    log.path.write_bytes(("\n".join(lines) + end).encode())


def pages(log, rows):
    end, numbers = None, []
    while True:
        found, end = log.tail(end, rows)
        assert len(found) <= rows
        numbers += [int(alert.id.partition("-")[2]) for alert in found]
        if end is None:
            return numbers


@pytest.mark.parametrize("piece", [7, 100, 401, 65536])
@pytest.mark.parametrize("rows", [1, 3, 50])
def test_the_pages_go_back_through_every_entry_once(log, monkeypatch, piece, rows):
    log.mark("start", time_utc=1)
    for number in range(11):
        assert log.append(entry(number))
    log.mark("end", time_utc=2, why="person")
    # A page must not depend on where a piece of the file happens to end.
    monkeypatch.setattr(evidence_log, "_PIECE", piece)
    assert pages(log, rows) == list(range(10, -1, -1))
    assert log.count() == len(list(log.entries())) == 11


def test_a_torn_last_line_is_neither_shown_nor_counted(log):
    write(log, text(0), text(1), text(2)[:-30], end="")
    assert pages(log, 5) == [1, 0]
    assert log.count() == 2
    assert log.append(entry(3))
    assert pages(log, 5) == [3, 1, 0] and log.count() == 3


def test_an_entry_of_the_greatest_length_crosses_the_pieces(log):
    longest = " " * (LONGEST - len(text(1))) + text(1)
    write(log, text(0), longest, text(2))
    assert pages(log, 1) == [2, 1, 0]
    assert log.count() == 3


def test_an_empty_and_a_missing_log(log):
    assert log.tail(None, 5) == ([], None)
    assert log.count() == 0 and log.marks() == (None, None)
    write(log, end="")
    assert log.tail(None, 5) == ([], None)
    assert log.count() == 0 and log.marks() == (None, None)


def test_a_log_that_grows_between_two_pages_gives_nothing_twice(log):
    for number in range(6):
        log.append(entry(number))
    newest, older = log.tail(None, 3)
    before = log.count(older)
    log.append(entry(6))
    log.append(entry(7))
    rest, end = log.tail(older, 3)
    assert [alert.id for alert in newest + rest] == [f"alert-{n}" for n in range(5, -1, -1)]
    assert end is None and log.count(older) == before == 3
    assert log.count() == 8


def test_a_line_starts_only_after_a_line_end(log):
    write(log, text(0), text(1))
    _, older = log.tail(None, 1)
    assert log.line_starts(older)
    assert not any(log.line_starts(at) for at in (0, 1, older - 1, older + 1, older * 9))


def test_the_marks_stand_at_the_two_ends(log):
    log.mark("start", time_utc=10)
    assert log.marks() == ({"mark": "start", "time_utc": 10}, None)
    log.append(entry())
    assert log.marks()[1] is None
    log.mark("end", time_utc=20, why="limit")
    assert log.marks() == ({"mark": "start", "time_utc": 10}, {"mark": "end", "time_utc": 20, "why": "limit"})
    assert log.count() == 1
    with log.path.open("ab") as stream:
        stream.write(b'{"mark":"end"')
    assert log.marks()[1] is None


def test_an_entry_that_reads_like_a_mark_is_none(log):
    log.append(entry(label='{"mark":"start"}', name="mark"))
    assert log.marks() == (None, None)


def test_a_saved_line_holds_private_facts_only_when_asked():
    private = entry(1, name="=Name", receiver={"lat": 3.25, "lon": -4.125})
    for csv in (False, True):
        whole = export_line(private, csv=csv, addresses=True)
        assert all(word in whole for word in (private.key, "Name", "Maker", "Name matches", "3.25", "-4.125"))
        cut = export_line(private, csv=csv)
        assert not any(word in cut for word in (private.key, "=Name", "Name matches", "Maker", "3.25", "4.125"))
    assert "'=Name" in export_line(private, csv=True, addresses=True)
    hidden = export_line(redacted(private), addresses=True)
    assert private.key not in hidden and "Maker" not in hidden
