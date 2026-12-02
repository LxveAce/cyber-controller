"""Destructive activity-log actions report both removal and recording."""

import contextlib

import pytest

from src.security import audit_trail


def test_clear_reports_when_its_record_could_not_be_written(tmp_path, monkeypatch):
    trail = audit_trail.AuditTrail(tmp_path / "audit.jsonl")
    trail.record("before")

    def refused(_path, _entry):
        raise OSError(28, "disk full")

    monkeypatch.setattr(trail, "_write", refused)
    outcome = trail.clear()
    assert (outcome.removed, outcome.recorded) == (1, "not_written")
    assert trail.tail() == []


def test_oldest_delete_reports_when_its_record_could_not_be_written(tmp_path, monkeypatch):
    trail = audit_trail.AuditTrail(tmp_path / "audit.jsonl", max_bytes=1, kept_files=2)
    trail.record("first")
    trail.record("second")
    oldest = trail.described_files()[0]

    def refused(_path, _entry):
        raise OSError(28, "disk full")

    monkeypatch.setattr(trail, "_write", refused)
    outcome = trail.delete_oldest(oldest["name"], oldest["first"])
    assert outcome.recorded == "not_written"
    assert outcome.removed == 1


@pytest.mark.parametrize("action", ["clear", "delete"])
def test_destructive_action_requires_the_shared_lock(tmp_path, monkeypatch, action):
    trail = audit_trail.AuditTrail(tmp_path / "audit.jsonl", max_bytes=1, kept_files=2)
    trail.record("first")
    trail.record("second")
    before = {path.name: path.read_bytes() for path in trail.files()}

    @contextlib.contextmanager
    def not_taken(_path):
        yield False

    monkeypatch.setattr(audit_trail, "advisory_lock", not_taken)
    with pytest.raises(audit_trail.LogBusy):
        if action == "clear":
            trail.clear()
        else:
            oldest = trail.described_files()[0]
            trail.delete_oldest(oldest["name"], oldest["first"])
    assert {path.name: path.read_bytes() for path in trail.files()} == before


def test_a_memory_count_is_added_to_a_second_process_count(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    first = audit_trail.AuditTrail(path, max_bytes=1, kept_files=0)
    first.record("initial")
    real_write = audit_trail._atomic_write_bytes
    refused_once = True

    def count_file_refused_once(target, data):
        nonlocal refused_once
        if refused_once and target.name.endswith(".unwritten"):
            refused_once = False
            raise OSError(28, "disk full")
        real_write(target, data)

    monkeypatch.setattr(audit_trail, "_atomic_write_bytes", count_file_refused_once)
    first.record("from_first")
    second = audit_trail.AuditTrail(path, max_bytes=1, kept_files=0)
    second.record("from_second")
    first.record("again_from_first")
    assert first.not_written()["records"] == 3


def test_a_failed_count_update_does_not_count_the_disk_baseline_twice(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    first = audit_trail.AuditTrail(path, max_bytes=1, kept_files=0)
    first.record("initial")
    first.record("on_disk")
    real_write = audit_trail._atomic_write_bytes
    refused_once = True

    def refuse_one_count(target, data):
        nonlocal refused_once
        if refused_once and target.name.endswith(".unwritten"):
            refused_once = False
            raise OSError(28, "disk full")
        real_write(target, data)

    monkeypatch.setattr(audit_trail, "_atomic_write_bytes", refuse_one_count)
    first.record("memory_only")
    assert first.not_written()["records"] == 2
    second = audit_trail.AuditTrail(path, max_bytes=1, kept_files=0)
    second.record("other_process")
    first.record("after_other_process")
    assert first.not_written()["records"] == 4
