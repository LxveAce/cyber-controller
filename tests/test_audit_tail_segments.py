"""Keep a damaged final line byte for byte in the rotated log. Start the new file with a
record identifying the break.
"""
from __future__ import annotations

import errno
from contextlib import contextmanager
from pathlib import Path

import pytest

from src.security import audit_trail
from src.security.audit_trail import AuditTrail
from tests.test_audit_broken_tail import _refused_lock, counted, kept, lines
from tests.test_audit_trail_keeps_later_records import CUT, NULS

GENESIS = "0" * 64


@pytest.fixture
def path(tmp_path, monkeypatch):
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl"


def older(path: Path, number: int = 1) -> Path:
    return path.with_name(f"audit-trail.{number}.jsonl")


def actions(path: Path) -> list[str]:
    return [row["action"] for row in lines(path)]


def checks_alone(path: Path) -> tuple[bool, int]:
    """The check of a copy of *path* with no file before it."""
    alone = path.parent / "alone" / path.name
    alone.parent.mkdir()
    alone.write_bytes(path.read_bytes())
    return AuditTrail(alone).verify_integrity()


def assert_a_named_segment(path: Path, damaged: bytes, *after: str) -> None:
    """*damaged* stands in ``.1`` byte for byte, and the current file is the record that names
    the break, then *after*, each linked to the one before."""
    assert kept(older(path)) == damaged
    rows = lines(path)
    assert [row["action"] for row in rows] == ["log_chain_restarted", *after]
    assert rows[0]["prev_hash"] == GENESIS
    assert rows[0]["details"]["file_before"] == older(path).name
    for before, row in zip(rows, rows[1:]):
        assert row["prev_hash"] == before["entry_hash"]
    assert checks_alone(path) == (True, -1)


def run_on(line: bytes) -> bytes:
    """A whole record's line with text run on before its line end."""
    return line[:-1] + b"x\n"


AFTER_THE_START = {
    "not JSON": lambda first: b"not json\n",
    "not UTF-8": lambda first: b"\xff\xfe\n",
    "NUL bytes": lambda first: NULS + b"\n",
    "a cut record": lambda first: CUT + b"\n",
    "a record with text run on": run_on,
    "a cut record with no line end": lambda first: CUT,
}


@pytest.mark.parametrize("make", AFTER_THE_START.values(), ids=list(AFTER_THE_START))
def test_after_the_start_a_last_line_that_is_no_record_starts_a_named_segment(path, make):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + make(path.read_bytes())
    path.write_bytes(damaged)

    event = trail.record("next")

    assert_a_named_segment(path, damaged, "next")
    assert all(audit_trail._read(line) for line in path.read_bytes().splitlines())
    assert event.prev_hash == lines(path)[0]["entry_hash"]
    assert trail.verify_integrity() == (False, 1)
    assert [entry.action for entry in trail.entries] == ["first", "log_chain_restarted", "next"]


WITHOUT_THE_LOCK = {"a cut record": CUT, "not JSON": b"not json\n", "NUL bytes": NULS}


@pytest.mark.parametrize("bad", WITHOUT_THE_LOCK.values(), ids=list(WITHOUT_THE_LOCK))
def test_without_the_lock_nothing_is_written_after_a_last_line_that_is_no_record(
        path, monkeypatch, bad):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + bad
    path.write_bytes(damaged)

    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_locked", lambda: _refused_lock())
        trail.record("next")

    assert path.read_bytes() == damaged
    assert not older(path).exists()
    assert counted(trail) == 1
    assert trail.refusal is not None and trail.refusal.held


@pytest.mark.parametrize("bad", [b"not json\n", CUT], ids=["not JSON", "a cut record"])
def test_a_record_refused_by_the_lock_is_said_once_the_lock_is_taken(path, monkeypatch, bad):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + bad
    path.write_bytes(damaged)
    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_locked", lambda: _refused_lock())
        trail.record("next")

    trail.record("later")

    assert_a_named_segment(path, damaged, "log_not_written", "later")
    assert lines(path)[1]["details"]["records"] == 1
    assert trail.not_written() is None and trail.refusal is None


def refuse_the_move(path: Path, monkeypatch) -> None:
    real = audit_trail.os.replace

    def refuse(source, target):
        if Path(source) == path:
            raise OSError(errno.EACCES, "move refused")
        return real(source, target)

    monkeypatch.setattr(audit_trail.os, "replace", refuse)


def refuse_the_marker(trail: AuditTrail, monkeypatch) -> None:
    write = trail._write

    def refuse(target, entry):
        if entry.action == "log_chain_restarted":
            raise OSError(errno.EACCES, "write refused")
        return write(target, entry)

    monkeypatch.setattr(trail, "_write", refuse)


REFUSALS = ["the move", "the marker", "no older place"]


def a_refused_restart(path, monkeypatch, refused: str, bad: bytes) -> tuple[AuditTrail, bytes]:
    """A trail whose current file ends in *bad* after the start, and whose next restart is
    *refused*. The trail, and the bytes of its file."""
    trail = AuditTrail(path, max_bytes=4096, kept_files=0 if refused == "no older place" else 3)
    trail.record("first")
    damaged = path.read_bytes() + bad
    path.write_bytes(damaged)
    if refused == "the move":
        refuse_the_move(path, monkeypatch)
    elif refused == "the marker":
        refuse_the_marker(trail, monkeypatch)
    return trail, damaged


#: A last line that is no record, with and without its line end.
BAD_ENDS = {"a line of text": b"not json\n", "a cut record": CUT}


@pytest.mark.parametrize("bad", BAD_ENDS.values(), ids=list(BAD_ENDS))
@pytest.mark.parametrize("refused", REFUSALS)
def test_a_refused_restart_keeps_every_byte_and_counts_the_record(
        path, monkeypatch, refused, bad):
    trail, damaged = a_refused_restart(path, monkeypatch, refused, bad)

    trail.record("next")

    assert path.read_bytes() == damaged
    assert not older(path).exists()
    assert counted(trail) == 1
    assert trail.refusal is not None
    if refused == "no older place":
        assert "No older file place" in trail.refusal.said


def a_winner(first: AuditTrail, second: AuditTrail, monkeypatch) -> None:
    """*second* takes the lock and writes a record before *first* takes it."""
    locked = first._locked

    @contextmanager
    def after_second():
        second.record("other")
        with locked() as held:
            yield held

    monkeypatch.setattr(first, "_locked", after_second)


@pytest.mark.parametrize("bad", BAD_ENDS.values(), ids=list(BAD_ENDS))
def test_an_appender_that_wins_the_lock_after_a_broken_end_is_not_overwritten(
        path, monkeypatch, bad):
    first, second = AuditTrail(path, max_bytes=4096), AuditTrail(path, max_bytes=4096)
    first.record("first")
    damaged = path.read_bytes() + bad
    path.write_bytes(damaged)
    a_winner(first, second, monkeypatch)

    first.record("next")

    assert_a_named_segment(path, damaged, "other", "next")


def test_an_empty_current_file_names_an_older_file_that_ends_in_a_line_of_text(path):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    damaged = path.read_bytes() + b"not json\n"
    older(path).write_bytes(damaged)
    path.write_bytes(b"")

    trail.record("next")

    assert kept(older(path)) == damaged
    assert actions(path) == ["log_chain_restarted", "next"]
    assert trail.verify_integrity() == (False, 1)


def three_records(path: Path) -> bytes:
    """Three records written by a trail that is closed again. The bytes of the file."""
    trail = AuditTrail(path, max_bytes=4096)
    for number in range(3):
        trail.record("flash", {"n": number})
    return path.read_bytes()


#: How the file ends when the log is opened, and how many records stand before the break.
AT_THE_START = {
    "a cut record": (lambda whole: whole + CUT, 3),
    "a cut record with its line end": (lambda whole: whole + CUT + b"\n", 3),
    "not JSON": (lambda whole: whole + b"not json\n", 3),
    "not UTF-8": (lambda whole: whole + b"\xff\xfe\n", 3),
    "NUL bytes": (lambda whole: whole + NULS, 3),
    "NUL bytes with a line end": (lambda whole: whole + NULS + b"\n", 3),
    "a line of text and blanks": (lambda whole: whole + b"not json\n   ", 3),
    "a record run into a cut one": (lambda whole: whole[:-1] + CUT, 2),
    "a cut record alone": (lambda whole: CUT, 0),
}


@pytest.mark.parametrize("make, before", AT_THE_START.values(), ids=list(AT_THE_START))
def test_the_start_keeps_a_last_line_that_is_no_record_and_the_next_names_a_segment(
        path, make, before):
    damaged = make(three_records(path))
    path.write_bytes(damaged)

    trail = AuditTrail(path, max_bytes=4096)
    assert path.read_bytes() == damaged, "the start took bytes off"
    trail.record("next")

    assert_a_named_segment(path, damaged, "next")
    files = (older(path).read_bytes(), path.read_bytes())
    AuditTrail(path, max_bytes=4096)
    assert (older(path).read_bytes(), path.read_bytes()) == files, "a second start changed them"
    assert [entry.action for entry in trail.entries] == (
        ["flash"] * before + ["log_chain_restarted", "next"])


def test_blanks_with_no_line_end_at_the_start_stay_and_the_next_record_reads_after_them(path):
    whole = three_records(path)
    path.write_bytes(whole + b"   ")

    trail = AuditTrail(path, max_bytes=4096)
    assert path.read_bytes() == whole + b"   "
    trail.record("next")

    assert path.read_bytes().startswith(whole + b"   ")
    assert path.read_bytes().count(b"\n") == 4
    assert not older(path).exists()
    assert [entry.action for entry in trail.entries] == ["flash"] * 3 + ["next"]
    assert trail.verify_integrity() == (True, -1)
