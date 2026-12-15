"""Keep a damaged final line byte for byte in the rotated log. Start the new file with a
record identifying the break.
"""
from __future__ import annotations

import errno
import json
import random
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from src.security import audit_trail
from src.security.audit_trail import AuditTrail
from tests.test_audit_broken_tail import _refused_lock, counted, kept, lines
from tests.test_audit_trail_keeps_later_records import CUT, NULS, not_taken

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


def test_a_last_record_whose_check_is_wrong_is_linked_to_and_the_check_names_it(path):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    trail.record("second")
    *before, last = path.read_bytes().splitlines(keepends=True)
    row = json.loads(last)
    row["entry_hash"] = "f" * 64
    path.write_bytes(b"".join(before) + json.dumps(row, separators=(",", ":")).encode() + b"\n")

    event = trail.record("next")

    assert event.prev_hash == "f" * 64
    assert not older(path).exists()
    assert trail.verify_integrity() == (False, 1)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"], ids=["LF", "CRLF", "CR"])
def test_a_network_name_that_prints_a_line_of_the_log_is_one_record_s_text(
        path, monkeypatch, ending):
    from tests.test_lxveos_a_name_through_the_reader import _scan, through_the_reader

    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    forged = json.dumps({"timestamp": "t", "action": "x", "details": {}, "prev_hash": "0" * 64,
                         "entry_hash": "f" * 64})
    printed = _scan("HomeNet", "\n" + forged + "\n", "Other").replace(b"\n", ending)
    _, _, _, seen = through_the_reader(monkeypatch, printed)
    assert forged in seen
    written = path.read_bytes()

    trail.record("seen", {"name": ending.decode().join(seen)})
    trail.record("next")

    added = path.read_bytes()[len(written):].splitlines()
    assert [json.loads(line)["action"] for line in added] == ["seen", "next"]
    assert not older(path).exists()
    assert trail.verify_integrity() == (True, -1)


def test_two_broken_ends_one_after_the_other_each_take_an_older_place(path):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    first_damaged = path.read_bytes() + CUT
    path.write_bytes(first_damaged)
    trail.record("second")
    second_damaged = path.read_bytes() + b"not json\n"
    path.write_bytes(second_damaged)

    trail.record("third")

    assert (kept(older(path, 2)), kept(older(path, 1))) == (first_damaged, second_damaged)
    assert actions(path) == ["log_chain_restarted", "third"]
    assert [entry.action for entry in trail.entries] == [
        "first", "log_chain_restarted", "second", "log_chain_restarted", "third"]
    assert trail.verify_integrity() == (False, 1)


def a_chain(count: int) -> list[bytes]:
    """The lines of *count* records, as the app writes them, each linked to the one before."""
    made, before = [], GENESIS
    for number in range(count):
        entry = audit_trail.AuditEntry(f"2026-01-01T00:00:{number:02d}+00:00", "flash",
                                       {"n": number}, before)
        made.append(json.dumps(audit_trail.asdict(entry), separators=(",", ":")).encode() + b"\n")
        before = entry.entry_hash
    return made


def stored_hash(line: bytes) -> str:
    return json.loads(line)["entry_hash"]


def cut(chance: random.Random, line: bytes, inside: str) -> bytes:
    """*line*, a record's, cut at a place *inside* it: anywhere before its closing brace, in a
    key, or in its check. The format has no length: a cut in a value is a cut anywhere."""
    if inside == "a key":
        key = chance.choice([b'"timestamp"', b'"action"', b'"details"', b'"prev_hash"',
                             b'"entry_hash"'])
        start = line.index(key)
        return line[:chance.randrange(start + 1, start + len(key))]
    if inside == "its check":
        start = line.index(b'"entry_hash":"') + len(b'"entry_hash":"')
        return line[:chance.randrange(start, start + 64)]
    return line[:chance.randrange(1, len(line) - 1)]


def other_bytes(chance: random.Random) -> bytes:
    """A line that is neither JSON nor a whole object: text, bytes that are not UTF-8, NULs."""
    pool = b"abcdefghijklmnopqrstuvwxyz0123456789 .,:;'-\xff\xfe\x80\x00"
    return b"#" + bytes(chance.choice(pool) for _ in range(chance.randint(0, 30)))


KINDS = ["a cut inside a record", "a cut inside a key", "a cut inside its check",
         "a whole record with a wrong check", "text run on to the last record",
         "a line of other bytes", "NUL bytes alone", "NUL bytes after the last record",
         "a lost line end", "two broken ends in a row", "an empty file",
         "a file that is only a broken record"]


@dataclass
class Broken:
    """Expected state after damage of *kind*. older holds the rotated bytes, written and
    gone track stored and unreadable hashes, and mended holds the repaired bytes.
    first_bad is -1 for an intact log.
    """
    kind: str
    current: bytes
    written: list[str]
    expect: str
    first_bad: int
    older: bytes | None = None
    gone: list[str] = field(default_factory=list)
    mended: bytes | None = None


def a_broken_end(chance: random.Random, kind: str, when: str) -> Broken:
    count = chance.randint(1, 4)
    made = a_chain(count + 1)
    records, torn, whole = made[:count], made[count], b"".join(made[:count])
    written = [stored_hash(line) for line in records]
    ends = chance.choice([b"\n", b""])
    if kind.startswith("a cut inside"):
        return Broken(kind, whole + cut(chance, torn, kind[len("a cut inside "):]) + ends,
                      written, "a break", count)
    if kind == "a whole record with a wrong check":
        row = json.loads(records[-1])
        row["entry_hash"] = "%064x" % chance.getrandbits(256)
        written[-1] = row["entry_hash"]
        last = json.dumps(row, separators=(",", ":")).encode() + b"\n"
        return Broken(kind, b"".join(records[:-1]) + last, written, "no break", count - 1)
    if kind == "text run on to the last record":
        run_on = bytes(chance.choice(b"abcdefghij0123 ") for _ in range(chance.randint(0, 9)))
        return Broken(kind, whole[:-1] + run_on + b"x" + ends, written, "a break", count - 1,
                      gone=written[-1:])
    if kind == "a line of other bytes":
        return Broken(kind, whole + other_bytes(chance) + ends, written, "a break", count)
    if kind == "NUL bytes alone":
        return Broken(kind, whole + b"\0" * chance.randint(1, 64) + ends, written, "a break",
                      count)
    if kind == "NUL bytes after the last record":
        return Broken(kind, whole[:-1] + b"\0" * chance.randint(1, 64) + ends, written,
                      "a mend", -1, gone=written[-1:], mended=whole)
    if kind == "a lost line end":
        return Broken(kind, whole[:-1], written, "a mend", -1, mended=whole)
    if kind == "two broken ends in a row":
        return Broken(kind, whole + other_bytes(chance) + b"\n" + cut(chance, torn, "a record")
                      + ends, written, "a break", count)
    if kind == "an empty file":
        return Broken(kind, b"", written, "no break", -1, older=whole)
    return Broken(kind, cut(chance, torn, "a record") + ends, written, "a break", count,
                  older=whole)


def judge_reads(files) -> list[str]:
    """The stored hashes of the records on the lines of *files*, as the judge reads them: each
    line that is a JSON object with both hashes as text that is not empty."""
    found = []
    for data in files:
        for line in data.split(b"\n"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (type(row) is dict and all(type(row.get(name)) is str and row[name]
                                          for name in ("prev_hash", "entry_hash"))):
                found.append(row["entry_hash"])
    return found


def as_kept(damaged: bytes) -> bytes:
    """The bytes a break keeps in ``.1``: all of them, and a line end where the last line ends
    in a whole object, as the mend gives one to a whole object a cut ran on to."""
    return damaged + b"\n" if damaged.endswith(b"}") else damaged


def what_the_reader_shows(path: Path, monkeypatch) -> list[str]:
    """The stored hashes of the records this build's reader shows of the files at *path* as
    they are, from a copy that a start with the lock refused does not change."""
    copy = path.parent / "before" / path.name
    copy.parent.mkdir()
    for file in path.parent.glob("audit-trail*.jsonl"):
        (copy.parent / file.name).write_bytes(file.read_bytes())
    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail, "advisory_lock", not_taken)
        return [entry.entry_hash for entry in AuditTrail(copy).entries]


CASES = [(seed, KINDS[seed % len(KINDS)], ["at the start", "after the start"][seed // 12 % 2],
          ["held", "refused first"][seed // 24 % 2]) for seed in range(len(KINDS) * 8)]


@pytest.mark.parametrize("seed, kind, when, lock", CASES,
                         ids=[f"{seed} {kind}, {when}, lock {lock}" for seed, kind, when, lock
                              in CASES])
def test_no_record_written_before_a_broken_end_is_lost_hidden_or_joined_to_it(
        path, monkeypatch, seed, kind, when, lock):
    case = a_broken_end(random.Random(seed), kind, when)
    trail = AuditTrail(path, max_bytes=1_000_000) if when == "after the start" else None
    if case.older is not None:
        older(path).write_bytes(case.older)
    path.write_bytes(case.current)
    shown = what_the_reader_shows(path, monkeypatch)
    trail = trail or AuditTrail(path, max_bytes=1_000_000)
    counted_first = lock == "refused first" and (
        case.expect == "a break" or (kind == "NUL bytes after the last record"
                                     and when == "after the start"))
    if lock == "refused first":
        files = {file.name: file.read_bytes() for file in trail.files()}
        with monkeypatch.context() as refusing:
            refusing.setattr(trail, "_locked", lambda: _refused_lock())
            trail.record("refused")
        if counted_first:
            assert {file.name: file.read_bytes() for file in trail.files()} == files
            assert counted(trail) == 1

    trail.record("next")

    new = (["log_chain_restarted"] if case.expect == "a break" else []) + (
        ["log_continued"] if kind == "an empty file" else []) + (
        ["log_not_written"] if counted_first else ["refused"] if lock == "refused first"
        else []) + ["next"]
    now = {file.name: file.read_bytes() for file in trail.files()}
    entries = trail.entries
    assert shown == judge_reads([case.older or b"", case.current]), "the reader before"
    assert [entry.entry_hash for entry in entries] == judge_reads(now.values()), "the reader"
    assert [entry.action for entry in entries][len(entries) - len(new):] == new
    before_the_break = [hashed for hashed in case.written
                        if case.expect == "a mend" or hashed not in case.gone]
    assert [entry.entry_hash for entry in entries][:len(entries) - len(new)] == before_the_break
    assert all(hashed in before_the_break for hashed in shown), "a record shown before is lost"
    if case.expect == "a break":
        assert now["audit-trail.1.jsonl"] == as_kept(case.current)
        assert now.get("audit-trail.2.jsonl") == case.older
        assert len(judge_reads([now[path.name]])) == len(now[path.name].splitlines())
    elif case.expect == "a mend":
        assert now[path.name].startswith(case.mended) and "audit-trail.1.jsonl" not in now
    else:
        assert now[path.name].startswith(case.current)
        assert now.get("audit-trail.1.jsonl") == case.older
    assert trail.verify_integrity() == ((True, -1) if case.first_bad < 0
                                        else (False, case.first_bad))


def stopped(path: Path) -> AuditTrail:
    """A log whose one older place is taken and whose current file ends in a cut record: its
    last record was counted, not written."""
    trail = AuditTrail(path, max_bytes=4096, kept_files=1)
    trail.record("first")
    older(path).write_bytes(path.read_bytes())
    path.write_bytes(path.read_bytes() + CUT)
    trail.record("next")
    return trail


def the_routes(trail: AuditTrail):
    """The activity log's routes for *trail*, asked at this computer."""
    from flask import Flask

    from src.ui.web import activity_api

    app = Flask(__name__)
    activity_api.register(app, requires_auth=lambda route: route,
                          requires_csrf=lambda route: route, trail=trail,
                          local_only=True, behind_proxy=False)
    return app.test_client()


def the_log_s_answer(trail: AuditTrail):
    return the_routes(trail).get("/api/activity-log")


def test_a_log_a_broken_end_stopped_says_so_in_its_own_words_and_how_to_make_room(path):
    trail = stopped(path)

    answer = the_log_s_answer(trail)

    shown, whole = answer.get_json(), answer.get_data(as_text=True)
    assert (shown["full"], shown["not_written"]["records"]) == (False, 1)
    assert shown["message"] == (
        "The activity log could not write its last record. No older file place remains to set "
        "aside the activity log's current file, whose last line is no record. Nothing more is "
        "written to the log until its oldest older file is deleted or it is cleared with Clear "
        "on the activity card. 1 record was not written.")
    assert whole.count(audit_trail.NO_PLACE) == 1 and "The system said" not in whole


def test_a_record_the_system_refuses_is_still_said_with_what_the_system_said(
        path, monkeypatch):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")

    def full_disk(target, entry):
        raise OSError(errno.ENOSPC, "There is not enough space on the disk")

    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_write", full_disk)
        trail.record("next")

    assert the_log_s_answer(trail).get_json()["message"] == (
        "The activity log could not write its last record: a file of the log could not be "
        "written. The system said: There is not enough space on the disk. 1 record was not "
        "written.")


#: The words a person reads when a file of the log was held by another program.
HELD = ("The activity log could not write its last record: a file of the log was held by "
        "another program. Closing that program lets the log record again.")
SHARING = "The process cannot access the file because it is being used by another process"


@pytest.mark.parametrize("system", ["win32", "linux"])
def test_a_file_the_system_says_another_program_holds_is_told_in_the_system_s_words(
        path, monkeypatch, system):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    monkeypatch.setattr(audit_trail.sys, "platform", system)

    def held(target, entry):
        if system == "win32":
            raise OSError(errno.EACCES, SHARING, str(target), 32)
        raise OSError(errno.EBUSY, SHARING, str(target))

    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_write", held)
        trail.record("next")

    assert trail.refusal == audit_trail.Refusal(True, SHARING)
    message = the_log_s_answer(trail).get_json()["message"]
    assert message == f"{HELD} The system said: {SHARING}. 1 record was not written."


def test_a_lock_another_program_holds_is_told_without_words_of_the_system(path, monkeypatch):
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")
    path.write_bytes(path.read_bytes() + CUT)

    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_locked", lambda: _refused_lock())
        trail.record("next")

    assert trail.refusal is not None and trail.refusal.held and trail.refusal.ours
    message = the_log_s_answer(trail).get_json()["message"]
    assert message == f"{HELD} 1 record was not written."


@pytest.mark.parametrize("system", ["win32", "linux"])
def test_a_log_a_broken_end_stopped_is_not_said_to_be_held_by_another_program(
        path, monkeypatch, system):
    trail = stopped(path)
    monkeypatch.setattr(audit_trail.sys, "platform", system)

    trail.record("again")

    assert trail.refusal == audit_trail.Refusal(False, audit_trail.NO_PLACE, ours=True)
    assert counted(trail) == 2


def test_without_the_lock_a_record_follows_a_file_of_blanks_with_no_line_end(path, monkeypatch):
    AuditTrail(path, max_bytes=4096)
    path.write_bytes(b"   ")
    trail = AuditTrail(path, max_bytes=4096)

    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_locked", lambda: _refused_lock())
        trail.record("next")

    assert path.read_bytes().startswith(b"   ") and path.read_bytes().count(b"\n") == 1
    assert [entry.action for entry in trail.entries] == ["next"]
    assert trail.not_written() is None


@pytest.mark.parametrize("way", ["Clear", "the delete of the oldest older file"])
def test_each_way_the_words_name_lets_the_log_write_again(path, way):
    trail = stopped(path)
    if way == "Clear":
        trail.clear()
    else:
        oldest = trail.described_files()[0]
        trail.delete_oldest(oldest["name"], oldest["first"])

    trail.record("later")

    assert trail.refusal is None and trail.not_written() is None
    assert [entry.action for entry in trail.entries][-1] == "later"


#: What the card is told of records counted before a restart whose reason the files do not show.
REASON_LOST = ("The activity log did not keep the reason over a restart of the app. The next "
               "record is tried as usual.")


def reopened(path: Path) -> AuditTrail:
    """The log of :func:`stopped` as the app opens it again after a restart."""
    return AuditTrail(path, max_bytes=4096, kept_files=1)


def test_a_stopped_log_says_why_and_how_to_make_room_after_a_restart_too(path):
    before = the_log_s_answer(stopped(path)).get_json()

    after = the_log_s_answer(reopened(path)).get_json()

    assert after["not_written"] == before["not_written"]
    assert after["not_written"]["records"] == 1 and after["full"] is False
    assert after["message"] == before["message"]
    assert after["message"].count(audit_trail.NO_PLACE) == 1
    assert "The system said" not in after["message"] and REASON_LOST not in after["message"]


def make_room(trail: AuditTrail, monkeypatch, way: str):
    """What the route answers to *way* of making room, at this computer, the gate's question
    taken as answered."""
    from src.ui.web import activity_api

    monkeypatch.setattr(activity_api, "proved", lambda asked: None)
    routes = the_routes(trail)
    if way == "Clear":
        return routes.post("/api/activity-log/clear", json={})
    oldest = routes.get("/api/activity-log").get_json()["files"][0]
    return routes.delete(f"/api/activity-log/files/{oldest['name']}",
                         json={"first": oldest["first"]})


@pytest.mark.parametrize("way", ["Clear", "the delete of the oldest older file"])
def test_after_a_restart_each_way_the_words_name_lets_the_log_write_again(
        path, monkeypatch, way):
    stopped(path)
    trail = reopened(path)

    made = make_room(trail, monkeypatch, way)
    trail.record("later")

    assert made.status_code == 200, made.get_json()
    assert made.get_json()["message"] is None
    shown = the_log_s_answer(trail).get_json()
    assert (shown["message"], shown["not_written"]) == (None, None)
    assert shown["records"][0]["action"] == "later"


def refused_twice(path: Path, monkeypatch) -> None:
    """Two records the system refused, as a full disk refuses them, then the app ends."""
    trail = AuditTrail(path, max_bytes=4096)
    trail.record("first")

    def full_disk(target, entry):
        raise OSError(errno.ENOSPC, "There is not enough space on the disk")

    with monkeypatch.context() as refusing:
        refusing.setattr(trail, "_write", full_disk)
        trail.record("next")
        trail.record("again")


def test_records_counted_before_a_restart_whose_reason_is_gone_are_said_with_the_next_tried(
        path, monkeypatch):
    refused_twice(path, monkeypatch)
    trail = AuditTrail(path, max_bytes=4096)

    answer = the_log_s_answer(trail).get_json()
    trail.record("later")

    assert answer["not_written"]["records"] == 2 and answer["full"] is False
    assert answer["message"] == "2 records were not written. " + REASON_LOST
    shown = the_log_s_answer(trail).get_json()
    assert (shown["message"], shown["not_written"]) == (None, None)
    assert [entry.action for entry in trail.entries][-2:] == [audit_trail.UNWRITTEN, "later"]


def no_older_place_free(path: Path) -> None:
    older(path).unlink()


def no_broken_end(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:-len(CUT)])


def the_broken_end_set_aside(path: Path) -> None:
    """As a run leaves it that ended once it had set the broken end aside, before it named the
    break in the new file."""
    older(path).write_bytes(path.read_bytes())
    path.write_bytes(b"")


#: How the files of a stopped log can stand after a restart, changed by a person or by a run that
#: ended, so that the next record is no longer refused.
NO_STOP_SHOWN = {"its older file deleted by hand": no_older_place_free,
                 "its broken end taken off by hand": no_broken_end,
                 "its broken end set aside by a run that ended": the_broken_end_set_aside}


@pytest.mark.parametrize("change", NO_STOP_SHOWN.values(), ids=list(NO_STOP_SHOWN))
def test_a_stopped_log_whose_files_show_no_stop_after_a_restart_is_not_said_to_be_stopped(
        path, change):
    stopped(path)
    change(path)
    trail = reopened(path)

    answer = the_log_s_answer(trail).get_json()
    trail.record("later")

    assert answer["message"] == "1 record was not written. " + REASON_LOST
    assert [entry.action for entry in trail.entries][-1] == "later"


def test_a_log_that_never_stopped_answers_after_a_restart_as_it_did(path):
    from src.ui.web import activity_api

    trail = AuditTrail(path, max_bytes=600, kept_files=1)
    trail.record("first")
    assert the_log_s_answer(AuditTrail(path, max_bytes=600, kept_files=1)).get_json()[
        "message"] is None
    while not trail.full:
        trail.record("flash")
    trail.record("counted")

    full = the_log_s_answer(AuditTrail(path, max_bytes=600, kept_files=1)).get_json()

    assert (full["full"], full["not_written"]["records"]) == (True, 1)
    assert full["message"] == activity_api.FULL


#: Mounts the activity card on each answer read from stdin, and prints what the card says.
CARD = """
const log = require('./src/ui/web/static/activity_log.js');
const { fakeDocument, all } = require('./tests/fake_dom.cjs');
(async () => {
  const answers = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
  const said = {};
  for (const [name, answer] of Object.entries(answers)) {
    const doc = fakeDocument();
    const root = doc.createElement('div');
    log.mount(doc, root, { fetch: async () => ({ status: 200, json: async () => answer }),
                           csrf: 'tok' });
    for (let turn = 0; turn < 30; turn++) await Promise.resolve();
    said[name] = all(root, node => node.className.split(' ').includes('activity-said'))[0]
      .textContent;
  }
  process.stdout.write(JSON.stringify(said));
})();
"""


def test_the_card_says_a_log_is_stopped_after_a_restart_until_a_record_is_written(
        path, monkeypatch):
    answers = {"stopped": the_log_s_answer(stopped(path)).get_json()}
    trail = reopened(path)
    answers["after a restart"] = the_log_s_answer(trail).get_json()
    assert make_room(trail, monkeypatch, "the delete of the oldest older file").status_code == 200
    answers["writing again"] = the_log_s_answer(trail).get_json()

    ran = subprocess.run(["node", "-e", CARD], input=json.dumps(answers), capture_output=True,
                         text=True, check=True, cwd=Path(__file__).parents[1])
    said = json.loads(ran.stdout)

    assert said["after a restart"] == said["stopped"]
    assert "Nothing more is written to the log" in said["after a restart"]
    assert "1 record was not written." in said["after a restart"]
    assert "Nothing more is written" not in said["writing again"]
