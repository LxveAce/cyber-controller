"""A diagnostics report is made once: the text a person reads is the text that is saved, with its
SHA-256 and its size. What it takes out and what it could not look for is said in it.

No board, no port, no network. The ring is one of the test's own, put in the module's place and
taken out again. The home folder and the user are handed in, never read from this computer.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from datetime import datetime, timezone

import pytest

from src.core import diagnostics
from src.core.diagnostics import Report, build_report
from src.core.redaction import Known

NOW = datetime(2026, 11, 23, 14, 5, 9, tzinfo=timezone.utc)
HOST = Known(user_names=("robin",), computer_names=("deskbox",), homes=("C:\\Users\\robin",))


@pytest.fixture
def ring(monkeypatch):
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)
    return handler


def said(ring, message, level=logging.INFO):
    record = logging.LogRecord("cc.test", level, __file__, 1, message, None, None)
    record.created, record.msecs = NOW.timestamp(), 0
    ring.emit(record)


def report(note="it broke", *, facts=None, logs="this_run", known=HOST, now=NOW) -> Report:
    return build_report(note, facts=facts or {}, logs=logs, known=known, now=now)


def test_the_same_inputs_give_the_same_text_and_a_later_record_is_not_in_it(ring):
    said(ring, "flash started on the board")
    first = report()
    said(ring, "a record logged after the report was made")

    assert "flash started on the board" in first.text
    assert "a record logged after" not in first.text
    ring.clear()
    said(ring, "flash started on the board")
    again = report()
    assert (again.text, again.sha256) == (first.text, first.sha256)


def test_the_hash_and_the_size_are_of_the_text_as_utf8(ring):
    said(ring, "Grüße from the board")
    made = report("é" * 10)
    data = made.text.encode("utf-8")
    assert made.sha256 == hashlib.sha256(data).hexdigest()
    assert made.size == len(data) > len(made.text)


def test_the_report_keeps_what_was_asked_and_when_and_is_not_changed_after(ring):
    made = report(logs="this_run")
    assert (made.logs, made.made_at) == ("this_run", NOW)
    with pytest.raises(dataclasses.FrozenInstanceError):
        made.text = "something else"  # type: ignore[misc]
