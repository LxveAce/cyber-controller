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


# -- what a later version wrote stays -----------------------------------------------------------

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

    assert path.read_bytes().startswith(whole)
    assert path.read_bytes().count(b"\n") == whole.count(b"\n") + 1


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


# -- the chain goes on after it -----------------------------------------------------------------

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
                                  b'{"action": "x", "entry_hash": 7}\n'],
                         ids=["a list", "a number", "an object with no hash",
                              "an object whose hash is no text"])
def test_after_a_line_that_carries_no_hash_the_chain_begins_anew(path, last):
    trail = small(path)
    for number in range(300):
        if older(path, 1).exists():
            break
        trail.record("flash", {"n": number})
    append(path, last)

    small(path).record("app_start")

    *_, before, written = path.read_bytes().splitlines(keepends=True)
    assert before == last, "nothing is written between, as when a file begins again"
    assert (json.loads(written)["action"], json.loads(written)["prev_hash"]) == (
        "app_start", GENESIS)


def test_a_new_file_after_a_later_version_s_record_continues_from_the_hash_it_carries(path):
    at_its_size_ending_later(path)
    carried = rows(path)[-1]["entry_hash"]

    small(path).record("flash")

    assert rows(path)[0]["action"] == "log_continued" and rows(path)[0]["prev_hash"] == carried
