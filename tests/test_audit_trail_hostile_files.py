"""The activity log reads files that anybody can make, and a file made to be hard to read stops
no record: a count nested deeper than the parser goes."""
from __future__ import annotations

import json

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
