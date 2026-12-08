"""Preserve unreadable records, including fields written by a newer version. Startup may
trim trailing NULs after a complete record but must keep invalid JSON and unterminated
lines.
"""
from __future__ import annotations

import contextlib
import errno
import itertools
import json
import os
import random
from dataclasses import dataclass
from pathlib import Path

import pytest

from src.security import audit_trail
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


def test_a_record_cut_in_the_middle_is_kept_at_a_start(path):
    whole = records(path)
    append(path, CUT)

    AuditTrail(path)

    assert path.read_bytes() == whole + CUT


def test_after_records_this_version_cannot_read_the_cut_record_is_kept(path):
    whole = three_with_two_later(path)
    append(path, CUT)

    AuditTrail(path)

    assert path.read_bytes() == whole + CUT


def test_a_record_cut_by_another_process_is_set_aside_when_a_record_is_written(path):
    whole = three_with_two_later(path)
    trail = AuditTrail(path)
    append(path, CUT)

    trail.record("app_start")

    assert older(path, 1).read_bytes() == whole + CUT
    assert [row["action"] for row in rows(path)] == ["log_chain_restarted", "app_start"]


def test_a_last_line_that_has_a_line_end_and_is_not_json_is_kept(path):
    whole = records(path)
    append(path, b"not json at all\n")

    AuditTrail(path)

    assert path.read_bytes() == whole + b"not json at all\n"


def test_of_two_last_lines_that_are_not_json_none_goes_at_a_start(path):
    whole = records(path)
    append(path, b"not json, the first\nnot json, the second\n")

    AuditTrail(path)

    assert path.read_bytes() == whole + b"not json, the first\nnot json, the second\n"
    AuditTrail(path)
    assert path.read_bytes() == whole + b"not json, the first\nnot json, the second\n", (
        "the next start, with nothing written since")


def test_a_line_that_is_not_json_with_a_record_after_it_stays_where_the_check_finds_it(path):
    whole = records(path)
    append(path, b"not json, the first\nnot json, the second\n")
    AuditTrail(path).record("app_start")    # as the app does once it has started

    again = AuditTrail(path)

    assert older(path, 1).read_bytes().startswith(whole + b"not json, the first\n")
    assert [row["action"] for row in rows(path)] == ["log_chain_restarted", "app_start"]
    assert again.verify_integrity() == (False, 3)


def test_the_records_a_later_version_wrote_are_kept_byte_for_byte_when_the_log_is_opened(path):
    whole = three_with_two_later(path)

    AuditTrail(path)

    assert path.read_bytes() == whole


def without_details(line: bytes) -> bytes:
    row = json.loads(line)
    del row["details"]
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


@pytest.mark.parametrize("last", [
    "without a field", "a list", "a number", "an object that is no record"])
def test_a_whole_line_of_json_at_the_end_is_kept_and_written_after(path, last):
    first, *rest = records(path).splitlines(keepends=True)
    whole = first + b"".join(rest[:-1]) + {
        "without a field": without_details(rest[-1]), "a list": b"[1, 2, 3]\n",
        "a number": b"42\n", "an object that is no record": b'{"action": "x"}\n'}[last]
    path.write_bytes(whole)

    AuditTrail(path).record("app_start")

    if last == "without a field":
        assert path.read_bytes().startswith(whole)
        assert path.read_bytes().count(b"\n") == whole.count(b"\n") + 1
    else:
        assert older(path, 1).read_bytes() == whole
        assert [row["action"] for row in rows(path)] == ["log_chain_restarted", "app_start"]
        assert rows(path)[0]["prev_hash"] == GENESIS
        assert rows(path)[1]["prev_hash"] == rows(path)[0]["entry_hash"]


def small(path) -> AuditTrail:
    """A trail opened again, as the next start opens it, on a small log of two older places."""
    return AuditTrail(path, max_bytes=2000, kept_files=2)


def older(path, number: int):
    return path.with_name(f"audit-trail.{number}.jsonl")


def at_its_size_ending_later(path) -> bytes:
    """Fill the current file to its size, its last record as a later version wrote it, and open
    the log again. The bytes of the current file."""
    trail = small(path)
    for number in range(300):
        if path.stat().st_size >= 2000:
            break
        trail.record("flash", {"n": number})
    data = path.read_bytes()
    body, last = data[:data.rstrip(b"\n").rfind(b"\n") + 1], data[data.rstrip(b"\n").rfind(
        b"\n") + 1:]
    path.write_bytes(body + later(last))
    small(path)
    return path.read_bytes()


def test_a_later_version_s_records_move_whole_and_stay_when_the_log_is_full(path):
    first = at_its_size_ending_later(path)
    small(path).record("flash")         # the file is set aside, and the next one begun
    assert older(path, 1).read_bytes() == first, "set aside as it was"

    second = at_its_size_ending_later(path)
    small(path).record("flash")
    assert (older(path, 2).read_bytes(), older(path, 1).read_bytes()) == (first, second)

    newest = at_its_size_ending_later(path)
    trail = small(path)
    assert trail.full
    trail.record("flash")
    small(path).record("flash")

    assert (older(path, 2).read_bytes(), older(path, 1).read_bytes(), path.read_bytes()) == (
        first, second, newest), "a full log keeps each file as it was"
    assert trail.not_written()["records"] == 2


GENESIS = "0" * 64


def rows(file) -> list:
    return [json.loads(line) for line in file.read_bytes().splitlines()]


def test_a_record_after_one_of_a_later_version_continues_from_the_hash_it_carries(path):
    three_with_two_later(path)
    carried = rows(path)[-1]["entry_hash"]

    AuditTrail(path).record("app_start")

    assert rows(path)[-1]["action"] == "app_start" and rows(path)[-1]["prev_hash"] == carried


def test_a_record_after_one_without_a_field_continues_from_the_hash_it_carries(path):
    first, *rest = records(path).splitlines(keepends=True)
    path.write_bytes(first + rest[0] + without_details(rest[1]))
    carried = rows(path)[-1]["entry_hash"]

    AuditTrail(path).record("app_start")

    assert rows(path)[-1]["prev_hash"] == carried


@pytest.mark.parametrize("last", [b"[1, 2, 3]\n", b"42\n", b'{"action": "x"}\n',
                                  b'{"action": "x", "entry_hash": 7}\n',
                                  b'{"action": "x", "entry_hash": "' + b"a" * 64 + b'"}\n'],
                         ids=["a list", "a number", "an object with no hash",
                              "an object whose hash is no text", "an object with no link"])
def test_after_a_line_that_carries_no_hash_the_chain_begins_anew(path, last):
    trail = small(path)
    for number in range(300):
        if older(path, 1).exists():
            break
        trail.record("flash", {"n": number})
    append(path, last)

    small(path).record("app_start")

    assert older(path, 1).read_bytes().endswith(last)
    marker, written = rows(path)
    assert (marker["action"], marker["prev_hash"]) == ("log_chain_restarted", GENESIS)
    assert (written["action"], written["prev_hash"]) == ("app_start", marker["entry_hash"])


def test_a_new_file_after_a_later_version_s_record_continues_from_the_hash_it_carries(path):
    at_its_size_ending_later(path)
    carried = rows(path)[-1]["entry_hash"]

    small(path).record("flash")

    assert rows(path)[0]["action"] == "log_continued" and rows(path)[0]["prev_hash"] == carried


def test_the_check_counts_records_this_version_cannot_read_and_finds_the_chain_whole(path):
    three_with_two_later(path)
    trail = AuditTrail(path)
    trail.record("app_start")

    assert trail.verify_integrity() == (True, -1)
    assert trail.unread() == 2


@pytest.mark.parametrize("line", [b"[1, 2, 3]\n", b'{"action": "x"}\n'],
                         ids=["a list", "an object with no hash"])
def test_the_check_is_broken_at_a_line_with_no_hash_with_records_after_it(path, line):
    records(path)
    append(path, line)
    trail = AuditTrail(path)
    trail.record("app_start")
    trail.record("flash")

    assert trail.verify_integrity() == (False, 3)
    assert trail.unread() == 0


def test_a_record_that_does_not_go_on_from_a_later_version_s_hash_breaks_the_chain(path):
    first, second, third = records(path).splitlines(keepends=True)
    path.write_bytes(first + later(second) + later(third, entry_hash="f" * 64))

    trail = AuditTrail(path)
    trail.record("app_start")

    assert rows(path)[-1]["prev_hash"] == "f" * 64
    path.write_bytes(first + later(second) + later(third) + path.read_bytes().splitlines(
        keepends=True)[-1])
    assert trail.verify_integrity() == (False, 3)


def test_the_check_is_whole_from_each_file_with_a_later_version_s_record_at_the_end(path):
    at_its_size_ending_later(path)
    trail = small(path)
    trail.record("flash")
    trail.record("flash")

    assert trail.verify_integrity() == (True, -1)
    path.parent.joinpath("from-1").mkdir()
    copy = path.parent / "from-1" / path.name
    copy.write_bytes(path.read_bytes())
    assert AuditTrail(copy).verify_integrity() == (True, -1)
    assert trail.unread() == 1


def test_a_line_that_is_not_json_still_breaks_the_chain_and_is_not_counted(path):
    records(path)
    trail = AuditTrail(path)
    append(path, b"not json\n")     # after the start: nothing mends it
    trail.record("app_start")

    assert trail.verify_integrity() == (False, 3)
    assert trail.unread() == 0


def test_a_log_kept_in_memory_holds_no_record_it_cannot_read():
    trail = AuditTrail()
    trail.record("app_start")

    assert trail.unread() == 0


def said(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records
            if record.name == "src.security.audit_trail"]


@pytest.mark.parametrize("torn", [b'{"action":"flash","details":{"password":"hunter2"',
                                  b'{"password": "hunter2"} and then\n'],
                         ids=["no line end", "not JSON"])
def test_a_torn_line_kept_at_a_start_says_nothing_of_its_text(path, caplog, torn):
    records(path)
    append(path, torn)
    caplog.clear()

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        AuditTrail(path)

    assert said(caplog) == []
    assert "hunter2" not in caplog.text and str(path.parent) not in caplog.text


def test_records_this_version_cannot_read_are_said_by_their_count_and_not_their_text(
        path, caplog):
    first, second, third = records(path).splitlines(keepends=True)
    path.write_bytes(first + later(second, password="hunter2") + later(third))
    trail = AuditTrail(path)
    caplog.clear()

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        trail.unread()

    assert said(caplog) == ["The activity log holds 2 records that this version of the app "
                            "cannot read. They are kept as they are."]
    assert "hunter2" not in caplog.text


def test_a_log_whose_records_this_version_reads_says_nothing_of_them(path, caplog):
    trail = AuditTrail(path)
    trail.record("flash")

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        trail.unread()

    assert said(caplog) == []


@pytest.mark.parametrize("held", [b"", b"\n\n"], ids=["nothing", "blank lines"])
def test_a_log_that_holds_no_line_is_opened_again_and_written_to(path, held):
    AuditTrail(path)
    path.write_bytes(held)

    trail = AuditTrail(path)
    trail.record("app_start")

    assert trail.path == path, "the log went on in memory only"
    assert path.read_bytes().startswith(held) and path.read_bytes().count(b"\n") == (
        held.count(b"\n") + 1)


def test_a_torn_end_of_blanks_with_no_line_end_stays(path):
    whole = records(path)
    append(path, b"   ")

    AuditTrail(path)

    assert path.read_bytes() == whole + b"   "


def test_a_file_set_aside_between_listing_and_counting_leaves_the_others_counted(
        path, monkeypatch):
    three_with_two_later(path)
    trail = AuditTrail(path)
    gone = older(path, 1)   # listed, and moved on by another process before it is read
    monkeypatch.setattr(AuditTrail, "files", lambda self: [gone, path])

    assert trail.unread() == 2


def test_a_last_record_whose_line_end_was_lost_is_kept_and_given_it(path):
    whole = records(path)
    path.write_bytes(whole[:-1])    # as an editor that drops the last line end saves the file

    AuditTrail(path).record("app_start")

    assert path.read_bytes().startswith(whole)
    assert path.read_bytes().count(b"\n") == 4
    assert AuditTrail(path).verify_integrity() == (True, -1)


def test_a_later_version_s_last_record_whose_line_end_was_lost_is_kept(path):
    whole = three_with_two_later(path)
    path.write_bytes(whole[:-1])

    AuditTrail(path)

    assert path.read_bytes() == whole


@pytest.mark.parametrize("ends", [b"\n", b""], ids=["with its line end", "without one"])
def test_a_record_run_on_to_a_torn_one_at_the_end_is_kept(path, ends):
    first, second, third = records(path).splitlines(keepends=True)
    path.write_bytes(first + second + CUT + third.rstrip(b"\n") + ends)

    AuditTrail(path)

    assert path.read_bytes() == first + second + CUT + third


def test_after_a_line_that_is_not_json_the_next_record_begins_anew_in_its_own_file(path):
    trail = small(path)
    for number in range(300):
        if older(path, 1).exists():
            break
        trail.record("flash", {"n": number})
    set_aside = older(path, 1).read_bytes()
    append(path, b"not json\n")     # once the log is open: nothing mends it

    trail.record("app_start")

    assert older(path, 1).read_bytes().endswith(b"not json\n")
    assert older(path, 2).read_bytes() == set_aside
    assert [row["action"] for row in rows(path)] == ["log_chain_restarted", "app_start"]


def test_a_later_version_s_record_whose_record_before_was_taken_out_breaks_the_chain(path):
    first, second, third = records(path).splitlines(keepends=True)
    path.write_bytes(later(second) + third)

    assert AuditTrail(path).verify_integrity() == (False, 0)


def test_a_record_taken_out_before_a_later_version_s_in_the_middle_breaks_the_chain(path):
    lines = records(path, 4).splitlines(keepends=True)
    path.write_bytes(lines[0] + later(lines[2]) + lines[3])

    assert AuditTrail(path).verify_integrity() == (False, 1)


def test_an_oldest_file_that_begins_with_a_later_version_s_continued_record_checks(path):
    trail = small(path)
    for number in range(300):
        if older(path, 1).exists():
            break
        trail.record("flash", {"n": number})
    first, *rest = path.read_bytes().splitlines(keepends=True)
    assert json.loads(first)["action"] == "log_continued"
    path.write_bytes(later(first) + b"".join(rest))
    older(path, 1).unlink()     # as a person's delete of the oldest file leaves it

    assert small(path).verify_integrity() == (True, -1)


NO_HASHES = [b'{"action": "x"}\n', b"[1, 2, 3]\n", b"42\n",
             b'{"action": "x", "entry_hash": "' + b"a" * 64 + b'"}\n',
             b'{"action": "x", "prev_hash": "' + b"a" * 64 + b'", "entry_hash": 7}\n']
NO_HASHES_IDS = ["an object with no hash", "a list", "a number", "an object with no link",
                 "an object whose hash is no text"]


@pytest.mark.parametrize("line", NO_HASHES, ids=NO_HASHES_IDS)
def test_a_line_of_json_with_no_hashes_is_kept_and_the_check_is_broken_at_it(path, line):
    first, second, third = records(path).splitlines(keepends=True)
    whole = first + line + second + third
    path.write_bytes(whole)

    trail = AuditTrail(path)
    trail.record("app_start")

    assert path.read_bytes().startswith(whole)
    assert path.read_bytes().count(b"\n") == 5
    assert trail.verify_integrity() == (False, 1)
    assert trail.unread() == 0


def middle_later(path, **changed) -> AuditTrail:
    """Three records, the middle one as a later version wrote it, with *changed* fields put in
    after its hashes were made. The log opened on them."""
    first, second, third = records(path).splitlines(keepends=True)
    row = json.loads(later(second))
    row.update(changed)
    for name in [name for name, value in changed.items() if value is None]:
        del row[name]
    path.write_bytes(first + json.dumps(row).encode() + b"\n" + third)
    return AuditTrail(path)


def test_a_later_version_s_record_with_its_own_hash_is_checked(path):
    trail = middle_later(path)

    assert trail.verify_integrity() == (True, -1)
    assert (trail.unread(), trail.unchecked()) == (1, 0)


@pytest.mark.parametrize("changed", [{"details": {"n": 7}}, {"action": "erase"},
                                     {"timestamp": "2020-01-01T00:00:00+00:00"},
                                     {"details": None}],
                         ids=["its details changed", "its action changed",
                              "its time changed", "without details"])
def test_a_later_version_s_record_whose_hash_is_not_this_version_s_is_not_checked(
        path, changed):
    trail = middle_later(path, **changed)

    assert trail.verify_integrity() == (True, -1), "the links hold"
    assert (trail.unread(), trail.unchecked()) == (1, 1)


def test_a_log_kept_in_memory_has_nothing_it_could_not_check():
    trail = AuditTrail()
    trail.record("app_start")

    assert trail.unchecked() == 0


def opened(monkeypatch) -> list:
    """The files the log opens from now on."""
    seen, real = [], open
    monkeypatch.setattr(audit_trail, "open", lambda name, *args, **kwargs: (
        seen.append(Path(name).name), real(name, *args, **kwargs))[1], raising=False)
    return seen


def test_the_count_reads_no_file_again_until_another_process_writes_a_record(
        path, monkeypatch):
    at_its_size_ending_later(path)
    trail = small(path)
    trail.record("flash")           # the file is set aside, and the next one begun
    append(path, later(path.read_bytes().splitlines(keepends=True)[-1]))
    assert (trail.unread(), trail.unchecked()) == (2, 0)
    reads = opened(monkeypatch)

    assert (trail.unread(), trail.unchecked()) == (2, 0)
    assert reads == [], "nothing was written"

    last = json.loads(path.read_bytes().splitlines()[-1])
    entry = audit_trail.AuditEntry("2026-01-01T00:00:00+00:00", "flash", {"n": 1},
                                   last["entry_hash"])
    other = json.dumps(audit_trail.asdict(entry), separators=(",", ":")).encode() + b"\n"
    append(path, later(other))      # as a later version in another process appends it

    assert (trail.unread(), trail.unchecked()) == (3, 0)
    assert reads == [path.name], "only the file that changed is read again"


def test_the_count_is_said_in_the_app_s_log_once_while_it_stands(path, caplog):
    three_with_two_later(path)
    trail = AuditTrail(path)

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        trail.unread()
        trail.record("app_start")
        trail.unread()

    assert len(said(caplog)) == 1


def test_a_line_end_given_back_is_not_said_as_a_line_taken_off(path, caplog):
    whole = records(path)
    path.write_bytes(whole[:-1])

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        AuditTrail(path)

    assert said(caplog) == []


def counted_once(path) -> tuple[AuditTrail, os.stat_result]:
    """A log of three records, the middle one a later version's and checked, counted once. The
    trail, and what the system said of its file then."""
    trail = middle_later(path)
    assert (trail.unread(), trail.unchecked()) == (1, 0)
    return trail, path.stat()


def changed(path) -> bytes:
    """The file with the later version's details changed, at the same size."""
    data = path.read_bytes()
    assert data.count(b'"n": 1') == 1
    return data.replace(b'"n": 1', b'"n": 7')


def test_the_count_is_read_again_when_only_the_size_of_a_file_changed(path):
    trail, seen = counted_once(path)
    append(path, later(path.read_bytes().splitlines(keepends=True)[-1]))
    os.utime(path, ns=(seen.st_atime_ns, seen.st_mtime_ns))

    assert (trail.unread(), trail.unchecked()) == (2, 0)


def test_the_count_is_read_again_when_only_the_id_of_a_file_changed(path):
    trail, seen = counted_once(path)
    other = path.with_name("other")
    other.write_bytes(changed(path))
    os.replace(other, path)     # as a mend or another process replaces the file
    os.utime(path, ns=(seen.st_atime_ns, seen.st_mtime_ns))
    assert path.stat().st_size == seen.st_size

    assert (trail.unread(), trail.unchecked()) == (1, 1)


def test_the_count_is_read_again_when_only_the_time_of_a_file_changed(path):
    trail, seen = counted_once(path)
    data = changed(path)
    with path.open("r+b") as out:   # as a person's editor that writes the file in place
        out.write(data)
    os.utime(path, ns=(seen.st_atime_ns, seen.st_mtime_ns + 10**9))
    assert (path.stat().st_ino, path.stat().st_size) == (seen.st_ino, seen.st_size)

    assert (trail.unread(), trail.unchecked()) == (1, 1)


#: A power loss can leave the file size on disk before the last bytes, which then read as NULs.
NULS = b"\0" * 37


@pytest.mark.parametrize("ends", [b"\n", b""], ids=["with a line end", "without one"])
def test_a_last_record_followed_by_nul_bytes_is_kept_and_the_bytes_go(path, ends):
    whole = records(path)
    path.write_bytes(whole[:-1] + NULS + ends)

    AuditTrail(path)

    assert path.read_bytes() == whole


@pytest.mark.parametrize("ends", [b"\n", b""], ids=["with a line end", "without one"])
def test_a_later_version_s_last_record_followed_by_nul_bytes_is_kept(path, ends):
    whole = three_with_two_later(path)
    path.write_bytes(whole[:-1] + NULS + ends)

    AuditTrail(path)

    assert path.read_bytes() == whole


@pytest.mark.parametrize("ends", [b"\n", b""], ids=["with a line end", "without one"])
def test_a_last_line_of_nul_bytes_alone_is_kept(path, ends):
    whole = records(path)
    append(path, NULS + ends)

    AuditTrail(path)

    assert path.read_bytes() == whole + NULS + ends


def test_nul_bytes_taken_off_after_a_record_are_said_by_their_count(path, caplog):
    whole = records(path)
    path.write_bytes(whole[:-1] + NULS)

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        AuditTrail(path).record("app_start")

    assert said(caplog) == [
        f"{len(NULS)} NUL bytes after the last record of audit-trail.jsonl were taken off"]
    assert path.read_bytes().startswith(whole)
    assert AuditTrail(path).verify_integrity() == (True, -1)


@pytest.mark.parametrize("damage, left", [
    (b"\0 \n", b" \n"), (b"\0\t\r\n", b"\t\r\n"), (b"\0\n\n", b"\n\n"),
    (b" \t\0\0\n", b" \t\n"), (b" \t\0\0", b" \t\n"), (b" \0\0\n", b" \n")],
    ids=["a blank", "a tab and a carriage return", "a second line end", "blanks before",
         "blanks before and no line end", "a blank just before"])
def test_a_start_takes_off_the_nul_bytes_after_a_record_and_no_other_byte(path, damage, left):
    whole = records(path)
    path.write_bytes(whole[:-1] + damage)

    AuditTrail(path)

    assert path.read_bytes() == whole[:-1] + left
    assert [entry.action for entry in AuditTrail(path).entries] == ["flash"] * 3


#: What follows the NUL bytes after a record: every run of up to three bytes drawn from a blank,
#: a tab, a carriage return, a line end and a letter.
AFTER_THE_NULS = [bytes(drawn) for size in range(4)
                  for drawn in itertools.product(b" \t\r\nx", repeat=size)]


@dataclass
class Padded:
    """Append *after* to a NUL-padded record. Track the repaired bytes, whether the
    record retains its own line and its hash.
    """
    trail: AuditTrail
    path: Path
    after: bytes
    left: bytes
    shown: bool
    hashed: str


def padded(folder: Path, chance: random.Random, after: bytes) -> Padded:
    folder.mkdir()
    path = folder / "audit-trail.jsonl"
    trail = AuditTrail(path)
    trail.record("flash", {"n": 0})
    hashed = trail.record("flash", {"n": 1}).entry_hash
    whole = path.read_bytes()
    path.write_bytes(whole[:-1] + b"\0" * chance.randint(1, 16) + after)
    left = whole[:-1] + after
    # A last line that holds the record and blanks alone is given back its line end.
    last = left.rsplit(b"\n", 1)[-1]
    if last.strip() and b"x" not in last:
        left += b"\n"
    return Padded(trail, path, after, left, b"x" not in after.split(b"\n")[0], hashed)


@pytest.mark.parametrize("seed", [0, 1])
def test_a_start_takes_off_only_the_nul_bytes_whatever_follows_them(path, seed):
    chance = random.Random(seed)
    for number, after in enumerate(AFTER_THE_NULS):
        case = padded(path.parent / str(number), chance, after)

        opened = AuditTrail(case.path)

        assert case.path.read_bytes() == case.left, after
        assert [entry.entry_hash for entry in opened.entries].count(case.hashed) == case.shown, (
            after)


def test_a_record_nul_bytes_follow_while_the_log_is_open_is_still_shown(path):
    trail = AuditTrail(path)
    trail.record("before")
    whole = trail.record("whole")
    path.write_bytes(path.read_bytes()[:-1] + b"\0\n")

    for number in range(3):
        trail.record("after", {"n": number})

    assert [entry.action for entry in trail.entries] == ["before", "whole"] + ["after"] * 3
    assert [entry.entry_hash for entry in trail.entries].count(whole.entry_hash) == 1
    assert not older(path, 1).exists()


@pytest.mark.parametrize("seed", [0, 1])
def test_the_open_log_takes_off_the_nul_bytes_as_a_start_does(path, seed):
    chance = random.Random(seed)
    for number, after in enumerate(AFTER_THE_NULS):
        case = padded(path.parent / str(number), chance, after)

        later = case.trail.record("later")

        hashes = [entry.entry_hash for entry in case.trail.entries]
        assert hashes.count(case.hashed) == case.shown and hashes[-1] == later.entry_hash, after
        assert hashes.count(later.entry_hash) == 1, after
        # Only a line that is no record takes an older place: the letter's.
        assert older(case.path, 1).exists() is (b"x" in after), after
        kept = older(case.path, 1) if b"x" in after else case.path
        assert kept.read_bytes().startswith(case.left), after
        assert b"\0" not in b"".join(file.read_bytes() for file in case.trail.files()), after


def test_an_ordinary_record_reads_the_end_of_the_file_twice_and_never_all_of_it(
        path, monkeypatch):
    trail = AuditTrail(path)
    trail.record("flash")
    real_open, real_read_bytes = open, Path.read_bytes
    ends, wholes = [], []

    def counted_open(file, mode="r", *args, **kwargs):
        if Path(file) == path and "r" in mode:
            ends.append(mode)
        return real_open(file, mode, *args, **kwargs)

    def counted_read_bytes(self):
        if self == path:
            wholes.append(self)
        return real_read_bytes(self)

    monkeypatch.setattr(audit_trail, "open", counted_open, raising=False)
    monkeypatch.setattr(Path, "read_bytes", counted_read_bytes)
    trail.record("flash")
    monkeypatch.undo()

    assert (ends, wholes) == (["rb", "rb"], [])
    assert [entry.action for entry in trail.entries] == ["flash", "flash"]


#: Ends of the current file that the mend reads whole and leaves as they are.
LEFT_AS_THEY_ARE = {"a cut record": CUT, "NUL bytes alone": NULS,
                    "a NUL byte inside a record": None}


@pytest.mark.parametrize("when", ["at a start", "before a record"])
@pytest.mark.parametrize("end", LEFT_AS_THEY_ARE.values(), ids=list(LEFT_AS_THEY_ARE))
def test_an_end_the_mend_leaves_as_it_is_is_not_written_again(path, monkeypatch, when, end):
    whole = records(path)
    last = whole.splitlines(keepends=True)[-1]
    damaged = whole + end if end is not None else whole[:-len(last)] + last[:9] + b"\0" + last[9:]
    path.write_bytes(damaged)
    opened = AuditTrail(path) if when == "before a record" else None
    rewritten = []
    monkeypatch.setattr(audit_trail, "_atomic_write_bytes",
                        lambda where, data: rewritten.append(Path(where).name))

    if opened is None:
        AuditTrail(path)
    else:
        opened.record("next")

    assert rewritten == []
    assert (path if opened is None else older(path, 1)).read_bytes() == damaged


@contextlib.contextmanager
def not_taken(lock_path):
    """The lock that other processes share, when it cannot be taken: the body runs without it."""
    yield False


def a_record_line(action: str) -> bytes:
    entry = audit_trail.AuditEntry("2026-01-01T00:00:00+00:00", action, {}, GENESIS)
    return json.dumps(audit_trail.asdict(entry), separators=(",", ":")).encode() + b"\n"


def test_without_the_lock_the_torn_line_stays_and_no_record_appended_meanwhile_is_lost(
        path, monkeypatch):
    whole = records(path)
    append(path, CUT)
    other, appended = a_record_line("from_the_other"), []
    real = audit_trail._atomic_write_bytes

    def meanwhile(target, data):    # another process appends between a read and a replace
        if Path(target) == path:
            append(path, other)
            appended.append(other)
        real(target, data)

    monkeypatch.setattr(audit_trail, "advisory_lock", not_taken)
    monkeypatch.setattr(audit_trail, "_atomic_write_bytes", meanwhile)

    trail = AuditTrail(path)
    trail.record("app_start")

    assert path.read_bytes() == whole + CUT, "the file was written without the lock"
    assert trail.not_written()["records"] == 1
    assert AuditTrail(path).verify_integrity() == (False, 3)


def test_without_the_lock_a_torn_line_left_is_not_said_mended_and_each_record_is_counted(
        path, monkeypatch, caplog):
    whole = records(path)
    append(path, CUT)
    monkeypatch.setattr(audit_trail, "advisory_lock", not_taken)

    with caplog.at_level("WARNING", logger="src.security.audit_trail"):
        trail = AuditTrail(path)
        trail.record("app_start")
        trail.record("flash")

    assert not [line for line in said(caplog) if "mended" in line or "taken off" in line]
    assert trail.not_written()["records"] == 2
    assert path.read_bytes() == whole + CUT


def test_without_the_lock_a_record_that_lost_only_its_line_end_is_kept_and_continued(
        path, monkeypatch):
    whole = records(path)
    path.write_bytes(whole[:-1])
    monkeypatch.setattr(audit_trail, "advisory_lock", not_taken)

    AuditTrail(path).record("app_start")

    assert path.read_bytes().startswith(whole)
    assert AuditTrail(path).verify_integrity() == (True, -1)


#: JSON nested deeper than the parser goes: it raises RecursionError for it, not ValueError.
DEEP = b"[" * 100_000 + b"]" * 100_000 + b"\n"


def test_a_line_nested_too_deep_in_the_middle_is_kept_and_breaks_the_chain(path):
    first, second, third = records(path).splitlines(keepends=True)
    whole = first + DEEP + second + third
    path.write_bytes(whole)

    trail = AuditTrail(path)
    trail.record("app_start")

    assert trail.path == path, "the log went on in memory only"
    assert path.read_bytes().startswith(whole) and path.read_bytes().count(b"\n") == 5
    assert trail.verify_integrity() == (False, 1)
    assert [entry.action for entry in trail.entries] == ["flash"] * 3 + ["app_start"]
    assert [entry.action for entry in trail.tail(2)] == ["flash", "app_start"]
    assert (trail.unread(), trail.unchecked()) == (0, 0)
    assert trail.described_files()[0]["to"] == trail.entries[-1].timestamp


def test_after_a_line_nested_too_deep_the_next_record_has_a_named_restart(path):
    whole = records(path)
    trail = AuditTrail(path)
    append(path, DEEP)      # once the log is open: nothing mends it

    trail.record("app_start")

    assert older(path, 1).read_bytes() == whole + DEEP
    marker, written = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert (marker["action"], marker["prev_hash"]) == ("log_chain_restarted", GENESIS)
    assert (written["action"], written["prev_hash"]) == ("app_start", marker["entry_hash"])
    assert trail.verify_integrity() == (False, 3)
    assert trail.not_written() is None


@pytest.mark.parametrize("ends", [b"\n", b""], ids=["with a line end", "without one"])
def test_a_last_line_nested_too_deep_is_kept_at_a_start(path, ends):
    whole = records(path)
    append(path, DEEP.rstrip(b"\n") + ends)

    trail = AuditTrail(path)

    assert trail.path == path, "the log went on in memory only"
    assert path.read_bytes() == whole + DEEP
    trail.record("app_start")
    assert older(path, 1).read_bytes() == whole + DEEP
    assert trail.verify_integrity() == (False, 3)


def with_an_older_file_and_a_torn_end(path) -> AuditTrail:
    """A log of one older file and a current one, which another process left torn once the log
    was open."""
    trail = small(path)
    for number in range(300):
        if older(path, 1).exists():
            break
        trail.record("flash", {"n": number})
    trail.record("flash")
    append(path, CUT)
    return trail


def refused_to_go(monkeypatch, name):
    """The system does not let the file called *name* be removed or replaced, as while another
    program has it open."""
    real_unlink, real_replace = Path.unlink, audit_trail.os.replace

    def unlink(self, missing_ok=False):
        if self.name == name:
            raise PermissionError(errno.EACCES, "The file is open in another program", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    def replace(source, target):
        if Path(target).name == name:
            raise PermissionError(errno.EACCES, "Access is denied", str(target))
        return real_replace(source, target)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(audit_trail.os, "replace", replace)


@pytest.mark.parametrize("lock", ["taken", "not taken"])
def test_the_record_of_a_clear_stopped_part_way_is_not_joined_to_a_torn_line(
        path, monkeypatch, lock):
    trail = with_an_older_file_and_a_torn_end(path)
    refused_to_go(monkeypatch, older(path, 1).name)
    if lock == "not taken":
        monkeypatch.setattr(audit_trail, "advisory_lock", not_taken)
        before = path.read_bytes()
        with pytest.raises(audit_trail.LogBusy):
            trail.clear()
        assert path.read_bytes() == before, "a refused lock leaves the torn line alone"
        return

    before, set_aside = path.read_bytes(), older(path, 1).read_bytes()

    with pytest.raises(audit_trail.NotRecorded):
        trail.clear()

    assert path.read_bytes() == before, "a record was joined to the torn line"
    assert older(path, 2).read_bytes() == set_aside, "the move back onto .1 was refused too"


def test_a_clear_stopped_at_a_held_current_file_with_a_torn_end_joins_nothing_to_it(
        path, monkeypatch):
    trail = with_an_older_file_and_a_torn_end(path)
    before = path.read_bytes()
    refused_to_go(monkeypatch, path.name)

    with pytest.raises(PermissionError):
        trail.clear()

    assert older(path, 1).read_bytes() == before
    assert [row["action"] for row in rows(path)] == [
        "log_chain_restarted", audit_trail.CLEARED_IN_PART]


@pytest.mark.parametrize("after", [b"", b"\n\n"], ids=["at its end", "with blank lines after it"])
def test_a_log_whose_last_record_is_whole_is_not_rewritten_at_a_start(path, monkeypatch, after):
    whole = records(path) + after
    path.write_bytes(whole)
    rewritten = []
    monkeypatch.setattr(audit_trail, "_atomic_write_bytes",
                        lambda where, data: rewritten.append(Path(where).name))

    AuditTrail(path)

    assert rewritten == [], "the whole file was read and written again"
    assert path.read_bytes() == whole


def test_a_line_before_a_torn_end_of_blanks_stays_though_it_is_not_json(path):
    whole = records(path)
    append(path, b"not json\n   ")

    AuditTrail(path)

    assert path.read_bytes() == whole + b"not json\n   "
