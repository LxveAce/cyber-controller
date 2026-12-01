"""The activity log keeps a record it cannot read, as one that a later version of the app wrote
with a field this version does not know. Opening the log takes off only what a crash in the
middle of a write leaves: a last line with no line end, or one that is not JSON."""
from __future__ import annotations

import json

import pytest

from src.security.audit_trail import AuditTrail


@pytest.fixture
def path(tmp_path, monkeypatch):
    # Making a file owner-only starts a program each time a trail is opened.
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl"


#: What an append that a crash cut off leaves: half a record, and no line end.
CUT = b'{"timestamp":"2026-01-01T00:00:00+00:00","action":"fla'


def later(line: bytes, **more) -> bytes:
    """*line* as a later version would write its record: with a field this version does not
    know, and the hashes it had."""
    row = json.loads(line)
    row.update(more or {"source": "a later version"})
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def records(path, count: int = 3) -> bytes:
    """*count* records written by this version. The bytes of the file."""
    trail = AuditTrail(path)
    for number in range(count):
        trail.record("flash", {"n": number})
    return path.read_bytes()


def three_with_two_later(path) -> bytes:
    """Three records, the last two as a later version wrote them. The bytes of the file."""
    first, *rest = records(path).splitlines(keepends=True)
    data = first + b"".join(later(line) for line in rest)
    path.write_bytes(data)
    return data


def append(path, data: bytes) -> None:
    with path.open("ab") as out:
        out.write(data)


# -- what a crash tore --------------------------------------------------------------------------

def test_a_record_cut_in_the_middle_is_taken_off_and_nothing_else(path):
    whole = records(path)
    append(path, CUT)

    AuditTrail(path)

    assert path.read_bytes() == whole


def test_after_records_this_version_cannot_read_only_the_cut_record_goes(path):
    whole = three_with_two_later(path)
    append(path, CUT)

    AuditTrail(path)

    assert path.read_bytes() == whole


def test_a_record_cut_by_another_process_goes_alone_when_a_record_is_written(path):
    whole = three_with_two_later(path)
    trail = AuditTrail(path)
    append(path, CUT)

    trail.record("app_start")

    assert path.read_bytes().startswith(whole)
    assert path.read_bytes().count(b"\n") == 4


def test_a_last_line_that_has_a_line_end_and_is_not_json_is_taken_off(path):
    whole = records(path)
    append(path, b"not json at all\n")

    AuditTrail(path)

    assert path.read_bytes() == whole


def test_of_two_last_lines_that_are_not_json_one_goes_at_a_start(path):
    whole = records(path)
    append(path, b"not json, the first\nnot json, the second\n")

    AuditTrail(path)

    assert path.read_bytes() == whole + b"not json, the first\n"
    AuditTrail(path)
    assert path.read_bytes() == whole, "the next start, with nothing written since"


def test_a_line_that_is_not_json_with_a_record_after_it_stays_where_the_check_finds_it(path):
    whole = records(path)
    append(path, b"not json, the first\nnot json, the second\n")
    AuditTrail(path).record("app_start")    # as the app does once it has started

    again = AuditTrail(path)

    assert path.read_bytes().startswith(whole + b"not json, the first\n")
    assert again.verify_integrity() == (False, 3)
