"""A PuTTY key's private lines stay out of a report whatever is printed between them.

Every key here is drawn from letters by the test and is no key.
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timezone

import pytest

from src.core import diagnostics, redaction

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
#: Base64's letters without its digits: a run of four of them cannot be a part of a time.
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz+/"
BETWEEN = {"a blank line": "", "prose": "other task finished at channel six",
           "an address": "192.168.2.30", "a hex dump": "00 11 22 33 44 55 66 77",
           "a forged END": "-----END PRIVATE KEY-----",
           "a BEGIN": "-----BEGIN PRIVATE KEY-----"}
DRESSES = {"bare": "", "a log's dress": "I (135) board: "}
EOLS = {"lf": "\n", "cr": "\r", "crlf": "\r\n"}
HEAD = ["PuTTY-User-Key-File-3: ssh-rsa", "Encryption: none", "Comment: test",
        "Public-Lines: 1", "AAAAB3NzaC1yc2EAAAADAQABAAA=", "Private-Lines: 2"]
MAC = "Private-MAC: 0000000000000000000000000000000000000000"


def _grams(text: str) -> set[str]:
    return {text[at:at + 4] for at in range(len(text) - 3)}


def _report(text: str, route: str, monkeypatch) -> diagnostics.Report:
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    if route == "the note":
        return diagnostics.build_report(text, facts={}, logs="none", known=redaction.Known(),
                                        now=NOW)
    ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, text, None, None))
    return diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known(),
                                    now=NOW)


def _private_lines(monkeypatch) -> list[str]:
    """Two lines drawn from base64's letters, of which no four letters in a row are anywhere in
    a report's own words or in the lines around them."""
    fixed = "\n".join([*HEAD, MAC, *BETWEEN.values(), *DRESSES.values(), "cc.board INFO"])
    clear = _grams(fixed) | _grams(_report(fixed + "\n-----BEGIN PRIVATE KEY-----\nx",
                                           "the note", monkeypatch).text)
    clear |= _grams(_report(fixed, "the log", monkeypatch).text)
    rng = random.Random(120826)
    drawn: list[str] = []
    while len(drawn) < 2:
        line = "".join(rng.choices(LETTERS, k=44))
        if not _grams(line) & clear:
            drawn.append(line)
    return drawn


#: The gaps a note can hold under ``NOTE_MOST``, and the log holds them all.
CASES = [(route, gap) for route in ("the note", "the log") for gap in (1, 31, 32, 33, 350)
         if not (route == "the note" and gap == 350)]


@pytest.mark.parametrize("eol", EOLS.values(), ids=EOLS.keys())
@pytest.mark.parametrize("dress", DRESSES.values(), ids=DRESSES.keys())
@pytest.mark.parametrize("between", BETWEEN.values(), ids=BETWEEN.keys())
@pytest.mark.parametrize("route, gap", CASES, ids=[f"{route}, {gap} between"
                                                   for route, gap in CASES])
def test_no_four_letters_of_a_putty_key_s_private_lines_are_in_the_report(
        route, gap, between, dress, eol, monkeypatch):
    first, later = _private_lines(monkeypatch)
    lines = [*HEAD, first, *[between] * gap, later, MAC]
    text = "".join(dress + line + eol for line in lines)

    report = _report(text, route, monkeypatch)

    shown = sorted(at for line in (first, later) for at in range(len(line) - 3)
                   if line[at:at + 4] in report.text)
    print(f"gap={gap} shown_at={shown[:5]} keys={report.removed.get('private-key', 0)}")
    assert shown == []
