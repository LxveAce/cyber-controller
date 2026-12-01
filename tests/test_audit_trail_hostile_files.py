"""The activity log reads files that anybody can make, and a file made to be hard to read stops
no record and holds up no start: a count nested deeper than the parser goes, and a last line of
many braces."""
from __future__ import annotations

import itertools
import json
import random

import pytest

from src.security import audit_trail
from src.security.audit_trail import AuditTrail


@pytest.fixture
def path(tmp_path, monkeypatch):
    # Making a file owner-only starts a program each time a trail is opened.
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl"


#: JSON nested deeper than the parser goes: it raises RecursionError for it, not ValueError.
DEEP = b"[" * 100_000 + b"]" * 100_000


def unmarked(counted: dict) -> dict:
    return {name: value for name, value in counted.items() if name != "mark"}


# -- a count nested too deep --------------------------------------------------------------------

def a_full_log(path) -> AuditTrail:
    """A small log written past its limit: it has counted what it did not write."""
    trail = AuditTrail(path, max_bytes=2000, kept_files=2)
    for number in range(200):
        trail.record("flash", {"n": number})
    assert trail.not_written()["records"] > 0
    return trail


def test_a_count_nested_too_deep_is_a_count_that_cannot_be_read(path, caplog):
    trail = a_full_log(path)
    path.with_name("audit-trail.jsonl.unwritten").write_bytes(DEEP)

    assert trail.not_written() == audit_trail.UNKNOWN and "could not be read" in caplog.text


def test_a_record_after_a_count_nested_too_deep_is_counted_and_not_lost(path):
    trail = a_full_log(path)
    path.with_name("audit-trail.jsonl.unwritten").write_bytes(DEEP)

    trail.record("flash")

    assert unmarked(trail.not_written()) == unmarked(audit_trail.UNKNOWN)
    kept = json.loads(path.with_name("audit-trail.jsonl.unwritten").read_bytes())
    assert unmarked(kept) == unmarked(audit_trail.UNKNOWN)
    assert type(kept["mark"]) is str, "a count not known lost its mark as it grew"


# -- a last line of many braces -----------------------------------------------------------------

RECORD = (b'{"timestamp":"2026-01-01T00:00:00+00:00","action":"flash","details":{"n":1},'
          b'"prev_hash":"' + b"0" * 64 + b'","entry_hash":"' + b"1" * 64 + b'"}')
CUT = b'{"timestamp":"2026-01-01T00:00:00+00:00","action":"fla'
#: A record whose own text holds braces, quotes and the start of a record.
TEXT = (b'{"timestamp":"t","action":"flash","details":{"text":"}{\\"}{\\\\\\"{\\"timestamp\\":"},'
        b'"prev_hash":"p","entry_hash":"e"}')

LINES = {
    "a whole record": (RECORD, True),
    "a whole record and blanks": (RECORD + b" \t\r", True),
    "a torn start and a whole record": (CUT + RECORD, True),
    "a torn start and a record that holds braces in its text": (CUT + TEXT, True),
    "a torn start of braces and a whole record": (b"{" * 50 + RECORD, True),
    "a torn start, a whole record and blanks": (CUT + RECORD + b" \t\r", True),
    "a torn start and an object with lists in it": (CUT + b'{"a":[{"b":1},[2]],"c":[]}', True),
    "a torn start and an object that holds a list of its own": (CUT + b'{"a":[1]}', True),
    "a torn start and an object with an escaped quote": (
        CUT + b'{"a":"x\\"y","b":{"c":1}}', True),
    "a torn start and an object whose text ends in a backslash": (
        CUT + b'{"a":"x\\\\","b":{"c":1}}', True),
    "two whole objects": (b'{"a":1}{"b":2}', True),
    "a number": (b"5", True),
    "a list": (b"[1,2]", True),
    "a torn start alone": (CUT, False),
    "a whole record and a torn start": (RECORD + CUT, False),
    "a whole record and text": (RECORD + b"x", False),
    "a torn start and a list": (CUT + b"[1,2]", False),
    "braces alone": (b"{" * 50, False),
    "closing braces alone": (b"}" * 50, False),
    "nothing": (b"", False),
    "blanks": (b"  \n", False),
    "an object that is not closed, with a whole one in it": (b'{"a":{"b":1}', True),
    "an object that is not closed": (b'{"a":{"b":1', False),
    "an object that closes too often": (b'{"a":1}}', False),
}


@pytest.mark.parametrize("line, whole", LINES.values(), ids=list(LINES))
def test_a_line_is_whole_when_it_is_json_or_ends_in_a_whole_object(line, whole):
    assert audit_trail._holds_a_whole(line) is whole


def the_line_read_from_every_brace(line: bytes) -> bool:
    """What the check says of *line*, by trying every start: slow, and plainly right."""
    at = 0
    while at != -1:
        try:
            json.loads(line[at:])
            return True
        except (ValueError, RecursionError):
            at = line.find(b"{", at + 1)
    return False


def test_the_check_says_what_trying_every_brace_says_of_every_short_line():
    pieces = [b"{", b"}", b'"', b"\\", b":", b"a", b"[", b"]", b"1", b","]
    for size in range(1, 6):
        for line in map(b"".join, itertools.product(pieces, repeat=size)):
            assert audit_trail._holds_a_whole(line) is the_line_read_from_every_brace(line), line


def test_the_check_says_what_trying_every_brace_says_of_longer_lines():
    pieces = [b'{"a":', b'"', b"\\", b"}", b"1", b'"x"', b"{", b",", b"]", b"["]
    chance = random.Random(7)
    for _ in range(20_000):
        line = b"".join(chance.choice(pieces) for _ in range(chance.randint(1, 14)))
        assert audit_trail._holds_a_whole(line) is the_line_read_from_every_brace(line), line


@pytest.mark.parametrize("make", [
    lambda: b"{" * 8000,
    lambda: b"{" * 8000 + RECORD,
    lambda: RECORD + b"{" * 8000,
    lambda: b'{"a":' * 8000 + b"}",
    lambda: b'{"a":' * 8000 + b"}" * 8000,
    lambda: CUT + b'{"a":' * 8000,
], ids=["braces", "braces and a record", "a record and braces", "an object opened 8000 times",
        "opened and closed 8000 times", "a torn start and 8000 objects opened"])
def test_a_line_of_eight_thousand_braces_is_read_a_bounded_number_of_times(monkeypatch, make):
    line = make()
    read = []
    real = audit_trail._json
    monkeypatch.setattr(audit_trail, "_json", lambda part: read.append(len(part)) or real(part))

    audit_trail._holds_a_whole(line)

    assert len(read) <= 2, "the line was read again for each brace"
    assert sum(read) <= 2 * len(line)
