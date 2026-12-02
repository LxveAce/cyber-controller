"""A whole damaged tail remains evidence when the audit chain starts again."""

import json
from pathlib import Path

import pytest

from src.security.audit_trail import AuditTrail


@pytest.fixture
def path(tmp_path, monkeypatch):
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl"


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


@pytest.mark.parametrize("after_start", [False, True])
def test_whole_invalid_tail_starts_a_named_segment(path, after_start):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    if not after_start:
        del trail
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)
    trail = AuditTrail(path, max_bytes=4096) if not after_start else trail

    event = trail.record("next")

    older = path.with_name("audit-trail.1.jsonl")
    assert older.read_bytes() == damaged
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]
    assert lines(path)[0]["details"]["file_before"] == older.name
    assert lines(path)[0]["prev_hash"] == "0" * 64
    assert event.prev_hash == lines(path)[0]["entry_hash"]
    assert trail.verify_integrity() == (False, 1)
    assert AuditTrail(path).verify_integrity() == (False, 1)
    assert AuditTrail(path).tail(2)[-1].action == "next"
    assert AuditTrail(path).described_files()[0]["name"] == older.name

