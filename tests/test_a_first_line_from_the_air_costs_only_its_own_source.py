"""A newline in a network name can put a key header on its own line. The report cannot
distinguish it from a real header. Only that terminal loses data lines and up to 32 quiet
lines after each. Other sources must match a report without the name. All key material here
is synthetic.
"""

from __future__ import annotations

import logging
import random
import re

import pytest

from src.core import diagnostics, redaction
from src.core.serial_handler import ConnectionState, SerialConnection
from tests.test_bytes_are_heard import _Reads

AFTER_A_BEGIN = ("After a private key begins, possible key-data lines and up to 32 lines after "
                 "each are withheld wherever they occur in that source.")
FIRST_LINES = {"a BEGIN line": "-----BEGIN PRIVATE KEY-----",
               "a Private-Lines line": "Private-Lines: 1"}
EOLS = {"lf": "\n", "crlf": "\r\n", "cr": "\r"}
#: Where the row of the name stands among the board's 200 lines.
PLACES = {"first": 0, "in the middle": 100, "last": 200}
ROW = "ESSID: "


def _data() -> list[str]:
    rng = random.Random(120826)
    return ["".join(rng.choices("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz+/", k=24))
            for _ in range(100)]


DATA = _data()
PROSE = [f"wrote region {number} of the scan" for number in range(100)]
#: The board's own lines: fifty of data, fifty of prose, and again.
BOARD = [*DATA[:50], *PROSE[:50], *DATA[50:], *PROSE[50:]]
#: The log's records, made once, so that both reports write the same time before each.
RECORDS = [logging.LogRecord("cc.board", logging.INFO, __file__, 1, line, None, None)
           for line in DATA]


def _report(monkeypatch, name: str | None, place: int) -> diagnostics.Report:
    """A report of two terminal sources, a note and a log, which all hold the same lines of
    data. The board of the first prints *name* in a row of a scan at *place*, when there is
    one."""
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    printed = list(BOARD)
    if name is not None:
        printed.insert(place, ROW + name)
    for lines in (printed, DATA):
        conn = SerialConnection("INERT")
        conn._serial = _Reads(conn, [("\r\n".join(lines) + "\r\n").encode()])
        conn._set_state(ConnectionState.CONNECTED)
        conn._reader_loop()
    for record in RECORDS:
        ring.emit(record)
    return diagnostics.build_report("\n".join(DATA), facts={}, logs="this_run",
                                    known=redaction.Known())


def _parts(text: str) -> dict[str, str]:
    """The report's sections by their headings, the head under ``head``."""
    head, *rest = re.split(r"^## ", text, flags=re.MULTILINE)
    return {"head": head, **{part.split("\n", 1)[0]: part for part in rest}}


def _terminal_lines(part: str) -> list[str]:
    return part.rstrip("\n").split("\n")[3:]


def _withheld(board: list[str], first: int) -> list[str]:
    """Expected redaction from the header at *first*. Each data line restarts the
    32-line window.
    """
    shown, quiet = [*board[:first], "<key>"], 0
    for printed in board[first + 1:]:
        quiet = 0 if printed in DATA else quiet + 1
        shown.append("<key>" if quiet <= 32 else printed)
    return shown


def _differ(lines: list[str], expected: list[str]) -> list[int]:
    """Where *lines* is not what was expected, by position: no line of data is printed."""
    print(f"lines={len(lines)} expected={len(expected)}")
    return [at for at, (line, wanted) in enumerate(zip(lines, expected)) if line != wanted] + (
        [min(len(lines), len(expected))] if len(lines) != len(expected) else [])


@pytest.mark.parametrize("place", PLACES.values(), ids=PLACES.keys())
@pytest.mark.parametrize("eol", EOLS.values(), ids=EOLS.keys())
@pytest.mark.parametrize("first", FIRST_LINES.values(), ids=FIRST_LINES.keys())
def test_limit_a_first_line_from_the_air_withholds_data_lines_of_its_own_source_only(
        first, eol, place, monkeypatch):
    said = _parts(_report(monkeypatch, f"x{eol}{first}", place).text)
    without = _parts(_report(monkeypatch, None, place).text)

    lines = _terminal_lines(said["Terminal source 1"])
    expected = _withheld([*BOARD[:place], ROW + "x", first, *BOARD[place:]], place + 1)
    assert _differ(lines, expected) == []
    for part in ("What happened", "Log of this run", "Terminal source 2"):
        same = said[part] == without[part]
        assert same, part
    withheld = lines.count("<key>")
    word = "line" if withheld == 1 else "lines"
    assert said["head"].split("\n")[3:6] == [
        "Taken out before you saw it: 1 private key.", AFTER_A_BEGIN,
        f"Possible private-key data was withheld from {withheld} {word} in terminal source 1."]
    assert said["head"].count("Possible private-key data was withheld") == 1


@pytest.mark.parametrize("place", PLACES.values(), ids=PLACES.keys())
def test_limit_private_lines_at_the_end_of_a_scan_row_opens_the_reach(place, monkeypatch):
    said = _parts(_report(monkeypatch, "x Private-Lines: 1", place).text)

    lines = _terminal_lines(said["Terminal source 1"])
    expected = _withheld([*BOARD[:place], ROW + "x Private-Lines: 1", *BOARD[place:]], place)
    assert _differ(lines, expected) == []
    assert "Taken out before you saw it: 1 private key." in said["head"]


@pytest.mark.parametrize("place", PLACES.values(), ids=PLACES.keys())
def test_private_lines_with_words_after_it_in_a_scan_row_opens_nothing(place, monkeypatch):
    said = _parts(_report(monkeypatch, "x Private-Lines: 1 ch 6", place).text)

    lines = _terminal_lines(said["Terminal source 1"])
    assert _differ(lines, [*BOARD[:place], ROW + "x Private-Lines: 1 ch 6", *BOARD[place:]]) == []
    assert "private key" not in said["head"]
    assert "Possible private-key data" not in said["head"]
