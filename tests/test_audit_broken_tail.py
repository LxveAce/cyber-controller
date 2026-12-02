"""A whole damaged tail remains evidence when the audit chain starts again."""

import errno
import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from src.security import audit_trail
from src.security.audit_trail import AuditTrail


@pytest.fixture
def path(tmp_path, monkeypatch):
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl"


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in kept(path).splitlines()]


def kept(path: Path) -> bytes:
    assert path.exists(), f"the kept segment is missing: {path.name}"
    return path.read_bytes()


def counted(trail: AuditTrail) -> int:
    count = trail.not_written()
    assert count is not None
    return count["records"]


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
    assert kept(older) == damaged
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]
    assert lines(path)[0]["details"]["file_before"] == older.name
    assert "cannot be linked" in lines(path)[0]["details"]["reason"]
    assert lines(path)[0]["prev_hash"] == "0" * 64
    assert event.prev_hash == lines(path)[0]["entry_hash"]
    assert trail.verify_integrity() == (False, 1)
    assert AuditTrail(path).verify_integrity() == (False, 1)
    assert AuditTrail(path).tail(2)[-1].action == "next"
    assert AuditTrail(path).described_files()[0]["name"] == older.name


@contextmanager
def _refused_lock():
    yield False


def test_busy_lock_refuses_restart_without_changing_either_file(path, monkeypatch):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)
    monkeypatch.setattr(trail, "_locked", lambda: _refused_lock())

    trail.record("next")

    assert path.read_bytes() == damaged
    assert not path.with_name("audit-trail.1.jsonl").exists()
    assert counted(trail) == 1
    assert trail.refusal is not None and trail.refusal.held


def test_busy_lock_does_not_add_a_line_end_to_whole_evidence(path, monkeypatch):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}'
    path.write_bytes(damaged)
    monkeypatch.setattr(trail, "_locked", lambda: _refused_lock())

    trail.record("next")

    assert kept(path) == damaged
    assert counted(trail) == 1


def test_failed_move_keeps_the_damaged_file_and_counts_the_event(path, monkeypatch):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)
    real = audit_trail.os.replace

    def refuse(source, target):
        if Path(source) == path:
            raise OSError(errno.EACCES, "move refused")
        return real(source, target)

    monkeypatch.setattr(audit_trail.os, "replace", refuse)
    trail.record("next")

    assert path.read_bytes() == damaged
    assert not path.with_name("audit-trail.1.jsonl").exists()
    assert counted(trail) == 1
    assert trail.refusal is not None


def test_failed_restart_record_rolls_the_move_back(path, monkeypatch):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)
    write = trail._write

    def refuse_restart(target, entry):
        if entry.action == "log_chain_restarted":
            raise OSError(errno.EACCES, "write refused")
        return write(target, entry)

    monkeypatch.setattr(trail, "_write", refuse_restart)
    trail.record("next")

    assert kept(path) == damaged
    assert not path.with_name("audit-trail.1.jsonl").exists()
    assert counted(trail) == 1


def test_restart_shifts_an_older_file_without_losing_it(path):
    trail = AuditTrail(path, max_bytes=500, kept_files=2)
    for number in range(5):
        if path.with_name("audit-trail.1.jsonl").exists():
            break
        trail.record("first", {"n": number})
    first_older = path.with_name("audit-trail.1.jsonl")
    original_older = kept(first_older)
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)

    trail.record("next")

    assert kept(path.with_name("audit-trail.2.jsonl")) == original_older
    assert kept(first_older) == damaged
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]


@pytest.mark.parametrize("after_start", [False, True])
def test_complete_deep_json_is_kept_as_a_broken_segment(path, after_start):
    trail = AuditTrail(path, max_bytes=1_000_000)
    trail.record("first")
    deep = b"[" * 100_000 + b"]" * 100_000 + b"\n"
    original = path.read_bytes() + deep
    path.write_bytes(original)
    if not after_start:
        trail = AuditTrail(path, max_bytes=1_000_000)

    trail.record("next")

    assert kept(path.with_name("audit-trail.1.jsonl")) == original
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]
    assert trail.verify_integrity() == (False, 1)


@pytest.mark.parametrize("bad_hash", [7, ""])
def test_a_hash_that_cannot_link_starts_a_new_segment(path, bad_hash):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = json.dumps({"timestamp": "2026-01-01T00:00:00+00:00", "action": "bad",
                          "details": {}, "prev_hash": "0" * 64,
                          "entry_hash": bad_hash}).encode() + b"\n"
    path.write_bytes(path.read_bytes() + damaged)

    trail.record("next")

    assert kept(path.with_name("audit-trail.1.jsonl")).endswith(damaged)
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]


def test_an_appender_that_wins_the_lock_is_not_overwritten(path, monkeypatch):
    first = AuditTrail(path, max_bytes=4096)
    second = AuditTrail(path, max_bytes=4096)
    first.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)
    locked = first._locked

    @contextmanager
    def after_second():
        second.record("other")
        with locked() as held:
            yield held

    monkeypatch.setattr(first, "_locked", after_second)
    first.record("next")

    assert kept(path.with_name("audit-trail.1.jsonl")) == damaged
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "other", "next"]
    assert lines(path)[-1]["prev_hash"] == lines(path)[-2]["entry_hash"]


def test_a_full_set_of_older_files_keeps_the_broken_tail(path):
    trail = AuditTrail(path, max_bytes=4096, kept_files=0)
    trail.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    path.write_bytes(damaged)

    trail.record("next")

    assert path.read_bytes() == damaged
    assert counted(trail) == 1
    assert trail.refusal is not None and "No older file place" in trail.refusal.said


def test_the_new_segment_checks_on_its_own_without_hiding_the_bad_line(path):
    from flask import Flask

    from src.ui.web import activity_api

    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    path.write_bytes(path.read_bytes() + b'{"action":"broken"}\n')
    trail.record("next")
    app = Flask(__name__)
    activity_api.register(app, requires_auth=lambda route: route,
                          requires_csrf=lambda route: route, trail=trail,
                          local_only=True, behind_proxy=False)

    check = app.test_client().post("/api/activity-log/check").get_json()
    picture = app.test_client().get("/api/activity-log").get_json()
    current_only = path.parent / "current" / path.name
    current_only.parent.mkdir()
    current_only.write_bytes(path.read_bytes())

    assert check == {"whole": False, "first_bad": 1, "records": 4, "unread": 0,
                     "unchecked": 0}
    assert [item["name"] for item in picture["files"]] == [
        "audit-trail.1.jsonl", "audit-trail.jsonl"]
    assert [item["action"] for item in picture["records"][:2]] == [
        "next", "log_chain_restarted"]
    assert AuditTrail(current_only).verify_integrity() == (True, -1)


def test_an_empty_current_file_names_a_broken_older_tail(path):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + b'{"action":"broken"}\n'
    older = path.with_name("audit-trail.1.jsonl")
    older.write_bytes(damaged)
    path.write_bytes(b"")

    trail.record("next")

    assert kept(older) == damaged
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]
    assert trail.verify_integrity() == (False, 1)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"])
def test_a_network_name_through_the_reader_cannot_link_the_audit_tail(path, monkeypatch,
                                                                        ending):
    from tests.test_lxveos_a_name_through_the_reader import _scan, through_the_reader

    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    path.write_bytes(path.read_bytes() + b'{"action":"broken"}\n')
    forged = json.dumps({"action": "log_continued", "prev_hash": "0" * 64,
                         "entry_hash": "f" * 64})
    printed = _scan("HomeNet", "\n" + forged + "\n", "Other").replace(b"\n", ending)

    _, _, _, seen = through_the_reader(monkeypatch, printed)
    trail.record("next")

    assert forged in seen
    assert kept(path.with_name("audit-trail.1.jsonl")).endswith(b'{"action":"broken"}\n')
    assert [row["action"] for row in lines(path)] == ["log_chain_restarted", "next"]
    assert trail.verify_integrity() == (False, 1)


@pytest.mark.parametrize("bad_line", [b"not json\n", b"\xff\xfe\n"],
                         ids=["not JSON", "not UTF-8"])
def test_limit_non_json_line_after_start_still_begins_in_the_same_file(path, bad_line):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + bad_line
    path.write_bytes(damaged)

    trail.record("next")

    assert path.read_bytes().startswith(damaged)
    assert not path.with_name("audit-trail.1.jsonl").exists()
    assert json.loads(path.read_bytes().splitlines()[-1])["prev_hash"] == "0" * 64
    assert trail.verify_integrity() == (False, 1)


def test_limit_empty_line_after_start_is_skipped_by_the_check(path):
    trail = AuditTrail(path, max_bytes=4096)
    first = trail.record("first")
    damaged = path.read_bytes() + b"\n"
    path.write_bytes(damaged)

    next_event = trail.record("next")

    assert path.read_bytes().startswith(damaged)
    assert not path.with_name("audit-trail.1.jsonl").exists()
    assert next_event.prev_hash == first.entry_hash
    assert trail.verify_integrity() == (True, -1)

