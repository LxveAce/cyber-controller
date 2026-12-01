"""The activity log: one chain written by several processes, a file that stays small, repeats that
are counted, and a clear that leaves its own record."""
from __future__ import annotations

import contextlib
import errno
import json
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from src.security import audit_trail
from src.security.audit_trail import AuditTrail, Refusal
from src.security.file_lock import advisory_lock

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def path(tmp_path, monkeypatch):
    # Making a file owner-only starts a program each time a trail is opened.
    # tests/test_audit_hardening.py covers that. These tests are about what is written.
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl"


def actions(trail) -> list[str]:
    return [entry.action for entry in trail.entries]


def until(done, step) -> None:
    """Take *step* until *done* holds, and fail when it never does: a log that cannot set its
    files aside must not keep a test waiting for good."""
    for number in range(300):
        if done():
            return
        step(number)
    pytest.fail("the log never got there")


def unmarked(counted: dict) -> dict:
    """A count of records not written, without the mark it was given when it began."""
    return {name: value for name, value in counted.items() if name != "mark"}


# -- one chain, whoever writes ------------------------------------------------------------------

def test_two_trails_on_one_file_write_one_chain(path):
    # The app and a gate command in a terminal: neither has seen the other's records.
    app, command = AuditTrail(path), AuditTrail(path)

    app.record("app_start")
    command.record("access_gate_password_set")
    app.record("flash", {"port": "COM7"})
    command.record("access_gate_removed")

    assert actions(AuditTrail(path)) == [
        "app_start", "access_gate_password_set", "flash", "access_gate_removed"]
    assert AuditTrail(path).verify_integrity() == (True, -1)


def test_two_processes_appending_at_once_leave_the_chain_whole(path):
    writer = textwrap.dedent("""
        import sys
        from src.security import win_acl
        win_acl._run_icacls = lambda path, grant_spec: True
        from src.security.audit_trail import AuditTrail
        trail = AuditTrail(sys.argv[1])
        for number in range(60):
            trail.record("from_" + sys.argv[2], {"n": number})
    """)
    running = [subprocess.Popen([sys.executable, "-c", writer, str(path), name], cwd=REPO)
               for name in ("one", "two", "three")]
    assert [process.wait(120) for process in running] == [0, 0, 0]

    trail = AuditTrail(path)
    assert trail.length == 180 and trail.verify_integrity() == (True, -1)
    for name in ("one", "two", "three"):
        mine = [e.details["n"] for e in trail.entries if e.action == "from_" + name]
        assert mine == list(range(60)), f"the records of {name} are not all there, in order"


def test_a_record_waits_while_another_process_holds_the_log(path, tmp_path):
    AuditTrail(path).record("app_start")
    about_to = tmp_path / "about-to-record"
    other = textwrap.dedent("""
        import sys
        from pathlib import Path
        from src.security import win_acl
        win_acl._run_icacls = lambda path, grant_spec: True
        from src.security.audit_trail import AuditTrail
        Path(sys.argv[2]).write_text("now", encoding="utf-8")
        AuditTrail(sys.argv[1]).record("from_the_other")
    """)

    with advisory_lock(path.with_name(path.name + ".lock")):
        running = subprocess.Popen([sys.executable, "-c", other, str(path), str(about_to)],
                                   cwd=REPO)
        waited = time.monotonic() + 60
        while not about_to.exists() and time.monotonic() < waited:
            time.sleep(0.05)
        assert about_to.exists(), "the other process did not get as far as recording"
        time.sleep(0.7)
        assert path.read_bytes().count(b"\n") == 1, "it appended while this process held the log"

    assert running.wait(60) == 0
    assert path.read_bytes().count(b"\n") == 2
    assert AuditTrail(path).verify_integrity() == (True, -1)


def test_nothing_of_the_file_is_kept_in_memory_and_a_start_does_not_read_it(path, monkeypatch):
    first = AuditTrail(path)
    for number in range(50):
        first.record("flash", {"n": number})
    read = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: read.append(self.name) or real(self))
    monkeypatch.setattr(AuditTrail, "_lines", lambda self: pytest.fail("the start read the file"))

    started = AuditTrail(path)
    started.record("app_start")

    assert len(started._memory) == 0
    assert read == [], "a file with a whole last line is not read at the start, or to append"


def test_a_trail_with_no_file_keeps_its_first_records_and_counts_the_rest(monkeypatch):
    monkeypatch.setattr(audit_trail, "_MEMORY_ENTRIES", 5)
    trail = AuditTrail()

    given = [trail.record("event", {"n": number}) for number in range(8)]

    assert [entry.details["n"] for entry in trail.entries] == [0, 1, 2, 3, 4]
    assert trail.length == 5 and trail.files() == [] and trail.size() == 0
    assert unmarked(trail.not_written()) == {"records": 3, "from": given[5].timestamp,
                                             "to": given[7].timestamp}
    assert trail.verify_integrity() == (True, -1)


def test_a_trail_with_no_file_writes_its_count_after_a_clear(monkeypatch):
    monkeypatch.setattr(audit_trail, "_MEMORY_ENTRIES", 5)
    trail = AuditTrail()
    for number in range(8):
        trail.record("event", {"n": number})
    counted = trail.not_written()

    assert trail.clear() == 5

    assert actions(trail) == [audit_trail.UNWRITTEN, audit_trail.CLEARED]
    assert trail.entries[0].details == counted and trail.not_written() is None
    assert trail.verify_integrity() == (True, -1)


def test_the_file_and_its_folder_are_made_owner_only_when_a_trail_is_opened(
        tmp_path, monkeypatch):
    from src.security import win_acl

    made = []
    monkeypatch.setattr(win_acl, "secure_dir", lambda folder: made.append(("folder", folder)))
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda file: made.append(("file", file)))
    file = tmp_path / "data" / "audit-trail.jsonl"

    AuditTrail(file).record("app_start")

    assert ("folder", file.parent) in made and made[-1] == ("file", file)


# -- records from an earlier version ------------------------------------------------------------

def old_record(action: str) -> bytes:
    """A line as a version before this one wrote it: years ago, and with a password in it."""
    entry = audit_trail.AuditEntry("2020-01-01T12:00:00+00:00", action,
                                   {"command": "join -a 3 -p hunter2"}, "0" * 64)
    return json.dumps(audit_trail.asdict(entry), separators=(",", ":")).encode() + b"\n"


def test_a_log_an_earlier_version_wrote_is_said_to_hold_older_records(path):
    path.write_bytes(old_record("serial_command"))

    trail = AuditTrail(path)
    trail.record("app_start")

    assert trail.holds_older_records() is True
    assert trail.verify_integrity() == (True, -1), "the old file is continued, not replaced"
    assert AuditTrail(path).holds_older_records() is True, "the time is kept, not taken again"


def test_a_new_log_holds_no_older_records_and_neither_does_one_that_was_cleared(path):
    fresh = AuditTrail(path)
    assert fresh.holds_older_records() is False, "an empty log"
    fresh.record("app_start")
    assert fresh.holds_older_records() is False
    assert AuditTrail(path).holds_older_records() is False, "the next start took the time again"

    path.write_bytes(old_record("serial_command"))
    assert AuditTrail(path).holds_older_records() is True
    AuditTrail(path).clear()

    assert AuditTrail(path).holds_older_records() is False
    assert AuditTrail().holds_older_records() is False, "a trail in memory"


def test_older_records_are_still_said_to_be_there_when_the_log_is_full(path):
    path.write_bytes(old_record("serial_command"))
    trail = small(path, kept=1)
    assert trail.holds_older_records() is True

    for number in range(60):
        trail.record("flash", {"n": number})

    assert trail.holds_older_records() is True


@pytest.mark.parametrize("since", ["", "not a time", "2030-01-01T00:00:00"],
                         ids=["empty", "no time", "a time with no zone"])
def test_a_time_that_cannot_be_read_says_nothing_about_older_records(path, since):
    path.write_bytes(old_record("serial_command"))
    AuditTrail(path)
    path.with_name(path.name + ".since").write_text(since, encoding="utf-8")

    assert AuditTrail(path).holds_older_records() is False


# -- a file that was cut short ------------------------------------------------------------------

def test_a_record_appended_after_another_process_died_mid_line_starts_on_its_own_line(path):
    trail = AuditTrail(path)
    trail.record("app_start")
    with path.open("ab") as torn:
        torn.write(b'{"timestamp":"2026-01-01T00:00:00+00:00","action":"fla')

    trail.record("web_auth_ok")

    assert actions(AuditTrail(path)) == ["app_start", "web_auth_ok"]
    assert AuditTrail(path).verify_integrity() == (True, -1)


@pytest.mark.parametrize("damage", [b"not json at all\n", b"[1, 2, 3]\n", b'{"action": "x"}\n'],
                         ids=["not JSON", "not an object", "an object that is no record"])
def test_a_last_line_that_is_whole_and_is_no_record_is_dropped_at_the_start(path, damage):
    trail = AuditTrail(path)
    trail.record("app_start")
    with path.open("ab") as out:
        out.write(damage)

    AuditTrail(path).record("flash")

    assert actions(AuditTrail(path)) == ["app_start", "flash"]
    assert AuditTrail(path).verify_integrity() == (True, -1)


def test_a_line_that_is_no_record_breaks_the_chain_wherever_it_is(path):
    # A file that nobody has opened since, so nothing has mended its end.
    trail = AuditTrail(path)
    trail.record("one")
    trail.record("two")
    with path.open("ab") as out:
        out.write(b"not a record\n")

    assert trail.verify_integrity() == (False, 2)


def test_a_line_damaged_in_the_middle_is_kept_and_reported(path):
    # Only the end is mended. A break further up is what the check is there to find.
    trail = AuditTrail(path)
    for name in ("one", "two", "three"):
        trail.record(name)
    lines = path.read_bytes().split(b"\n")
    lines[1] = b"{damaged"
    path.write_bytes(b"\n".join(lines))

    reopened = AuditTrail(path)

    assert reopened.verify_integrity() == (False, 1)
    assert actions(reopened) == ["one", "three"], "the readable records are still shown"
    assert path.read_bytes().split(b"\n")[1] == b"{damaged", "the evidence was rewritten"


# -- a file that stays small --------------------------------------------------------------------

def small(path, kept=2) -> AuditTrail:
    return AuditTrail(path, max_bytes=2000, kept_files=kept)


def test_a_full_file_is_set_aside_and_the_chain_runs_on_into_the_new_one(path):
    trail = small(path)
    for number in range(30):
        trail.record("flash", {"port": "COM7", "n": number})

    names = [file.name for file in trail.files()]
    assert names[-1] == "audit-trail.jsonl" and "audit-trail.1.jsonl" in names
    assert all(file.stat().st_size < 2600 for file in trail.files())
    first_of_newest = json.loads(path.read_bytes().split(b"\n")[0])
    last_of_older = json.loads((path.parent / "audit-trail.1.jsonl").read_bytes().split(b"\n")[-2])
    assert first_of_newest["action"] == audit_trail.CONTINUED
    assert first_of_newest["prev_hash"] == last_of_older["entry_hash"]
    assert trail.verify_integrity() == (True, -1)


def test_a_full_log_deletes_no_file_and_keeps_its_first_record(path):
    trail = small(path, kept=2)
    for number in range(200):
        trail.record("flash", {"n": number})

    assert [file.name for file in trail.files()] == [
        "audit-trail.2.jsonl", "audit-trail.1.jsonl", "audit-trail.jsonl"]
    first = json.loads((path.parent / "audit-trail.2.jsonl").read_bytes().split(b"\n")[0])
    assert first["action"] == "flash" and first["details"] == {"n": 0}
    assert trail.size() < 3 * 2600, "the log went past its limit"
    kept = [entry.details["n"] for entry in trail.entries if entry.action == "flash"]
    assert kept == list(range(len(kept))) and len(kept) < 200, "the first records are the ones kept"
    assert trail.verify_integrity() == (True, -1)
    assert AuditTrail(path, max_bytes=2000, kept_files=2).verify_integrity() == (True, -1)


def full(path, records=200) -> tuple[AuditTrail, list]:
    """A small log written past its limit, and what each record gave back."""
    trail = small(path, kept=2)
    return trail, [trail.record("flash", {"n": number}) for number in range(records)]


def test_a_full_log_counts_what_it_did_not_write_and_when(path, caplog):
    trail, given = full(path)
    assert "could not be read" not in caplog.text, "a count that can be read was warned of"

    written = [entry for entry in trail.entries if entry.action == "flash"]
    first, *_, last = given[len(written):]
    assert unmarked(trail.not_written()) == {"records": 200 - len(written),
                                             "from": first.timestamp, "to": last.timestamp}
    assert {entry.prev_hash for entry in given[len(written):]} == {"0" * 64}, (
        "a record that was not written is given back as if it were in the chain")
    assert [entry.details for entry in given] == [{"n": number} for number in range(200)], (
        "a record that was not written is still given back")


def test_the_count_is_kept_in_a_file_of_its_own_and_survives_a_new_start(path, monkeypatch):
    replaced = []
    real = audit_trail._atomic_write_bytes
    monkeypatch.setattr(audit_trail, "_atomic_write_bytes",
                        lambda where, data: replaced.append(where.name) or real(where, data))
    trail, _given = full(path)

    counted = trail.not_written()
    assert json.loads(path.with_name("audit-trail.jsonl.unwritten").read_bytes()) == counted
    assert set(replaced) == {"audit-trail.jsonl.unwritten"}, "written in place"
    assert AuditTrail(path, max_bytes=2000, kept_files=2).not_written() == counted


def test_a_log_with_room_has_counted_nothing(path, caplog):
    trail = small(path)
    trail.record("flash")
    trail.record("flash")

    assert trail.not_written() is None and AuditTrail().not_written() is None
    assert "could not be read" not in caplog.text, "a count that is not there was warned of"
    assert caplog.text.count("Failed to append") == 0 and actions(trail) == ["flash", "flash"]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows keeps no mode bits: the test below reads the file's ACL")
def test_the_count_is_kept_owner_only_as_the_log_is(path):
    full(path)
    count = path.with_name("audit-trail.jsonl.unwritten")

    assert stat.S_IMODE(count.stat().st_mode) == 0o600 == stat.S_IMODE(path.stat().st_mode)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_the_count_is_kept_to_the_account_as_the_log_is(tmp_path, monkeypatch):
    from src.security import win_acl

    icacls = win_acl._icacls_program()
    # A folder other accounts may read, as a folder above the home can be.
    subprocess.run([icacls, str(tmp_path), "/grant", "*S-1-5-32-545:(OI)(CI)R"], check=True,
                   capture_output=True)
    beside = tmp_path / "beside.txt"
    beside.write_text("x", encoding="utf-8")
    assert "BUILTIN\\Users" in subprocess.run([icacls, str(beside)], capture_output=True,
                                              text=True).stdout, "the folder above is not open"
    path = tmp_path / "home" / "audit-trail.jsonl"
    trail = small(path)
    # The folder and the log were made the account's alone as the trail opened. Each record
    # would ask that again of the folder, a program started each time.
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    for number in range(200):
        trail.record("flash", {"n": number})
    count = path.with_name("audit-trail.jsonl.unwritten")
    assert count.exists()

    for kept in (path, count):
        acl = subprocess.run([icacls, str(kept)], capture_output=True, text=True).stdout
        assert "BUILTIN\\Users" not in acl and "SYSTEM" in acl, (kept.name, acl)


def test_a_count_the_system_will_not_let_be_read_is_none_and_is_warned_of(path, caplog):
    trail = small(path)
    trail.record("flash")
    path.with_name("audit-trail.jsonl.unwritten").mkdir()

    assert trail.not_written() is None and "could not be read" in caplog.text


def test_a_file_exactly_at_its_limit_is_set_aside_or_is_full(path):
    AuditTrail(path).record("app_start")
    limit = path.stat().st_size

    at_the_limit = AuditTrail(path, max_bytes=limit, kept_files=1)
    assert at_the_limit.full is False
    at_the_limit.record("flash")
    assert [file.name for file in at_the_limit.files()] == ["audit-trail.1.jsonl",
                                                            "audit-trail.jsonl"]

    path.write_bytes(path.with_name("audit-trail.1.jsonl").read_bytes())
    assert AuditTrail(path, max_bytes=limit, kept_files=1).full is True


def test_a_log_whose_file_was_removed_by_hand_starts_it_again(path):
    trail = small(path)
    trail.record("app_start")
    path.unlink()

    trail.record("flash")

    assert actions(trail) == ["flash"] and trail.verify_integrity() == (True, -1)


def test_a_file_that_goes_while_the_files_are_described_is_left_out(path, monkeypatch):
    trail, _given = full(path)
    real = audit_trail._lines_from_the_end

    def gone(file):
        if file.name == "audit-trail.1.jsonl":
            raise FileNotFoundError(2, "No such file", str(file))
        return real(file)

    monkeypatch.setattr(audit_trail, "_lines_from_the_end", gone)

    assert [file["name"] for file in trail.described_files()] == [
        "audit-trail.2.jsonl", "audit-trail.jsonl"]


@pytest.mark.parametrize("kept", [b"", b"not json", b"[1]",
                                  b'{"records": "3", "from": "a", "to": "b"}',
                                  b'{"records": 0, "from": "a", "to": "b"}',
                                  b'{"records": 3, "from": 1, "to": "b"}',
                                  b'{"records": 3, "from": "a"}',
                                  b'{"records": true, "from": "a", "to": "b"}', b"{}",
                                  b'{"records": 3, "from": "a", "to": "b", "mark": 7}'],
                         ids=["empty", "not JSON", "not an object", "a count that is text",
                              "nothing counted", "a time that is no text", "no last time",
                              "a count that is yes", "nothing in it", "a mark that is no text"])
def test_a_count_that_cannot_be_read_is_not_known_and_is_not_started_again(path, kept, caplog):
    trail, _given = full(path)
    path.with_name("audit-trail.jsonl.unwritten").write_bytes(kept)

    assert trail.not_written() == audit_trail.UNKNOWN and "could not be read" in caplog.text
    trail.record("flash")

    assert unmarked(trail.not_written()) == unmarked(audit_trail.UNKNOWN)
    kept = json.loads(path.with_name("audit-trail.jsonl.unwritten").read_bytes())
    assert unmarked(kept) == {"records": None, "from": None, "to": None}
    assert type(kept["mark"]) is str, "a count not known lost its mark as it grew"


def test_two_processes_that_write_to_a_full_log_count_all_they_did_not_write(path, tmp_path):
    trail, _given = full(path)
    before = trail.not_written()["records"]
    go = tmp_path / "go"
    writer = textwrap.dedent("""
        import sys, time
        from pathlib import Path
        from src.security import win_acl
        win_acl._run_icacls = lambda path, grant_spec: True
        from src.security.audit_trail import AuditTrail
        trail = AuditTrail(sys.argv[1], max_bytes=2000, kept_files=2)
        go = Path(sys.argv[3])
        go.with_name("ready-" + sys.argv[2]).write_text("ready", encoding="utf-8")
        for _ in range(12000):
            if go.exists():
                break
            time.sleep(0.01)
        for number in range(40):
            trail.record("from_" + sys.argv[2], {"n": number})
    """)
    running = [subprocess.Popen([sys.executable, "-c", writer, str(path), name, str(go)],
                                cwd=REPO) for name in ("one", "two")]
    # Both are started and waiting before either writes, so that their writes meet.
    for _ in range(12000):
        if all((tmp_path / f"ready-{name}").exists() for name in ("one", "two")):
            break
        time.sleep(0.01)
    go.write_text("go", encoding="utf-8")
    assert [process.wait(120) for process in running] == [0, 0]

    assert trail.not_written()["records"] == before + 80


@pytest.fixture
def shared(monkeypatch):
    """The lock files that other processes share and that are held at this moment."""
    held = []
    real = audit_trail.advisory_lock

    @contextlib.contextmanager
    def noted(lock_path):
        with real(lock_path):
            held.append(lock_path)
            try:
                yield
            finally:
                held.pop()

    monkeypatch.setattr(audit_trail, "advisory_lock", noted)
    return held


def test_the_count_is_read_and_kept_under_the_lock_other_processes_share(path, shared,
                                                                         monkeypatch):
    trail, _given = full(path)
    read, kept = [], []
    real_read, real_keep = AuditTrail.not_written, audit_trail._atomic_write_bytes
    monkeypatch.setattr(AuditTrail, "not_written",
                        lambda self: read.append(bool(shared)) or real_read(self))
    monkeypatch.setattr(audit_trail, "_atomic_write_bytes",
                        lambda where, data: kept.append(bool(shared)) or real_keep(where, data))

    trail.record("flash")
    trail.record("flash")

    assert read == kept == [True, True]


def test_the_count_is_written_before_the_first_record_once_there_is_room(path):
    trail, _given = full(path)
    counted = trail.not_written()
    (path.parent / "audit-trail.2.jsonl").unlink()

    trail.record("app_start")

    assert actions(trail)[-3:] == [audit_trail.CONTINUED, audit_trail.UNWRITTEN, "app_start"]
    assert trail.entries[-2].details == counted
    assert trail.not_written() is None
    assert not path.with_name("audit-trail.jsonl.unwritten").exists()
    assert trail.verify_integrity() == (True, -1)
    trail.record("flash")
    assert actions(trail).count(audit_trail.UNWRITTEN) == 1, "the count was written twice"


def test_a_count_whose_file_the_system_holds_is_written_once_and_the_records_meanwhile_too(
        path, monkeypatch):
    trail, _given = full(path)
    counted = trail.not_written()
    (path.parent / "audit-trail.2.jsonl").unlink()
    undo = monkeypatch.context()
    with undo as held:
        held_by_another_program(held, "audit-trail.jsonl.unwritten")
        for number in range(3):
            assert written_or_counted(trail, "erase", {"n": number}) == (True, False)

    assert actions(trail)[-4:] == [audit_trail.UNWRITTEN, "erase", "erase", "erase"]
    assert trail.entries[-4].details == counted
    assert trail.not_written() is None
    assert path.with_name("audit-trail.jsonl.unwritten").exists()

    trail.record("app_start")

    assert actions(trail)[-1] == "app_start"
    assert actions(trail).count(audit_trail.UNWRITTEN) == 1 and trail.not_written() is None
    assert not path.with_name("audit-trail.jsonl.unwritten").exists()
    assert trail.verify_integrity() == (True, -1)


def test_a_count_whose_own_record_cannot_be_written_stays_and_counts_the_record(
        path, monkeypatch):
    trail = at_its_size_with_two_older_files(path)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, "audit-trail.1.jsonl")
        given = [trail.record("flash", {"held": number}) for number in range(2)]
    assert unmarked(trail.not_written()) == {"records": 2, "from": given[0].timestamp,
                                             "to": given[1].timestamp}
    real = AuditTrail._write

    def full_disk(self, file, entry):
        if entry.action == audit_trail.UNWRITTEN:
            raise OSError(28, "There is not enough space on the disk")
        return real(self, file, entry)

    with monkeypatch.context() as refusing:
        refusing.setattr(AuditTrail, "_write", full_disk)
        entry = trail.record("erase")

    went = {"records": 3, "from": given[0].timestamp, "to": entry.timestamp}
    assert unmarked(trail.not_written()) == went
    assert "erase" not in actions(trail) and audit_trail.UNWRITTEN not in actions(trail)
    assert trail.verify_integrity() == (True, -1)

    trail.record("app_start")

    assert actions(trail)[-2:] == [audit_trail.UNWRITTEN, "app_start"]
    assert unmarked(trail.entries[-2].details) == went and trail.not_written() is None
    assert trail.verify_integrity() == (True, -1)


def test_a_folder_where_the_count_should_be_leaves_the_count_in_memory_and_the_log_going(
        path, caplog):
    folder = path.with_name("audit-trail.jsonl.unwritten")
    folder.mkdir(parents=True)
    trail, given = full(path)
    written = [entry for entry in trail.entries if entry.action == "flash"]
    counted = {"records": 200 - len(written), "from": given[len(written)].timestamp,
               "to": given[-1].timestamp}

    assert caplog.text.count("Failed to append") == 0
    assert unmarked(trail.not_written()) == counted and trail.count_not_on_disk()

    delete(trail, "audit-trail.2.jsonl")
    trail.record("app_start")

    assert actions(trail)[-4:] == [audit_trail.CONTINUED, audit_trail.UNWRITTEN,
                                   "activity_log_file_deleted", "app_start"]
    assert unmarked(trail.entries[-3].details) == counted
    assert trail.not_written() is None and trail.count_not_on_disk() is None
    assert caplog.text.count("Failed to append") == 0 and folder.is_dir()
    assert trail.verify_integrity() == (True, -1)
    assert trail.clear() > 0 and actions(trail) == [audit_trail.CLEARED]


def test_a_count_goes_back_to_its_file_once_the_file_can_be_written(path):
    folder = path.with_name("audit-trail.jsonl.unwritten")
    folder.mkdir(parents=True)
    trail, _given = full(path)
    in_memory = trail.not_written()
    folder.rmdir()

    entry = trail.record("flash")

    on_disk = {"records": in_memory["records"] + 1, "from": in_memory["from"],
               "to": entry.timestamp}
    assert unmarked(json.loads(folder.read_bytes())) == on_disk
    assert unmarked(trail.not_written()) == on_disk and trail.count_not_on_disk() is None


def test_a_count_file_that_holds_no_count_and_is_held_stops_no_record(path, monkeypatch,
                                                                      caplog):
    trail = small(path)
    trail.record("app_start")
    path.with_name("audit-trail.jsonl.unwritten").write_bytes(b"not json")
    held_by_another_program(monkeypatch, "audit-trail.jsonl.unwritten")

    trail.record("flash")
    trail.record("flash")

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "flash", "flash"]
    assert caplog.text.count("Failed to append") == 0 and trail.not_written() is None


def test_a_count_that_cannot_be_read_goes_once_a_record_says_it_is_not_known(path):
    trail = small(path)
    trail.record("app_start")
    path.with_name("audit-trail.jsonl.unwritten").write_bytes(b"not json")

    trail.record("flash")

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "flash"]
    assert trail.entries[1].details == {"records": None, "from": None, "to": None,
                                        "mark": None}
    assert not path.with_name("audit-trail.jsonl.unwritten").exists()
    assert trail.verify_integrity() == (True, -1)


def lines_of(file) -> int:
    return sum(1 for line in file.read_bytes().split(b"\n") if line.strip())


def delete(trail, name) -> dict:
    """Delete *name*, saying which file was seen as the oldest, as the list gives it."""
    return trail.delete_oldest(name, trail.described_files()[0]["first"])


def test_the_oldest_file_is_deleted_by_hand_and_the_rest_still_checks(path):
    trail, _given = full(path)
    counted = trail.not_written()
    oldest = path.parent / "audit-trail.2.jsonl"
    held = lines_of(oldest)

    assert delete(trail, "audit-trail.2.jsonl") == {"records": held}

    assert actions(trail)[-3:] == [audit_trail.CONTINUED, audit_trail.UNWRITTEN,
                                   "activity_log_file_deleted"]
    assert trail.entries[-2].details == counted
    assert trail.entries[-1].details == {"name": "audit-trail.2.jsonl", "records": held}
    assert json.loads(oldest.read_bytes().split(b"\n")[0])["action"] == audit_trail.CONTINUED
    assert trail.verify_integrity() == (True, -1)


def test_a_blank_line_of_a_deleted_file_is_not_counted_as_a_record(path):
    trail, _given = full(path)
    oldest = path.parent / "audit-trail.2.jsonl"
    held = lines_of(oldest)
    oldest.write_bytes(oldest.read_bytes().replace(b"\n", b"\n\n", 1))

    assert delete(trail, "audit-trail.2.jsonl") == {"records": held}


def test_only_the_oldest_older_file_is_deleted(path):
    trail, _given = full(path)
    before = {file.name: file.read_bytes() for file in trail.files()}

    with pytest.raises(audit_trail.NotTheOldest) as refused:
        delete(trail, "audit-trail.1.jsonl")
    assert refused.value.oldest == "audit-trail.2.jsonl"
    with pytest.raises(audit_trail.TheCurrentFile):
        delete(trail, "audit-trail.jsonl")
    for name in ("audit-trail.3.jsonl", "../audit-trail.2.jsonl", "e7/audit-trail.2.jsonl",
                 "audit-trail.jsonl.unwritten", "audit-trail.jsonl.since", ""):
        with pytest.raises(audit_trail.NoSuchFile):
            delete(trail, name)

    assert {file.name: file.read_bytes() for file in trail.files()} == before


def test_a_delete_names_the_file_that_was_seen_and_a_repeat_deletes_nothing_more(path):
    trail, _given = full(path)
    seen = trail.described_files()[0]

    trail.delete_oldest(seen["name"], seen["first"])
    assert trail.described_files()[0]["name"] == seen["name"], "the next file took its name"
    after = {file.name: file.read_bytes() for file in trail.files()}

    with pytest.raises(audit_trail.NoLongerTheOldest):
        trail.delete_oldest(seen["name"], seen["first"])
    with pytest.raises(audit_trail.NoLongerTheOldest):
        trail.delete_oldest(seen["name"], "")

    assert {file.name: file.read_bytes() for file in trail.files()} == after
    assert actions(trail).count("activity_log_file_deleted") == 1
    assert trail.verify_integrity() == (True, -1)


def test_an_oldest_file_with_no_record_is_not_the_one_that_was_seen(path):
    trail, _given = full(path)
    oldest = path.parent / "audit-trail.2.jsonl"
    oldest.write_bytes(b"{damaged\n")

    with pytest.raises(audit_trail.NoLongerTheOldest):
        trail.delete_oldest("audit-trail.2.jsonl", "0" * 64)

    assert oldest.read_bytes() == b"{damaged\n"


def test_a_file_the_system_will_not_let_go_is_kept_and_not_said_to_be_deleted(path, monkeypatch):
    trail, _given = full(path)
    counted = trail.not_written()
    before = {file.name: file.read_bytes() for file in trail.files()}
    held_by_another_program(monkeypatch, "audit-trail.2.jsonl")

    with pytest.raises(OSError):
        delete(trail, "audit-trail.2.jsonl")

    assert {file.name: file.read_bytes() for file in trail.files()} == before
    assert "activity_log_file_deleted" not in actions(trail)
    assert trail.not_written() == counted, "a record of the delete was counted"


def test_the_oldest_file_is_deleted_under_the_lock_other_processes_share(path, shared,
                                                                         monkeypatch):
    trail, _given = full(path)
    real = Path.unlink
    deleted_while = []

    def unlink(self, missing_ok=False):
        if self.name == "audit-trail.2.jsonl":
            deleted_while.append(bool(shared))
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    delete(trail, "audit-trail.2.jsonl")

    assert deleted_while == [True]


def test_the_current_file_alone_is_not_deleted_this_way(path):
    trail = small(path)
    trail.record("app_start")

    with pytest.raises(audit_trail.TheCurrentFile):
        delete(trail, "audit-trail.jsonl")
    with pytest.raises(audit_trail.NoSuchFile):
        AuditTrail().delete_oldest("audit-trail.jsonl", "0" * 64)

    assert actions(trail) == ["app_start"]


def test_older_records_are_no_longer_said_to_be_there_once_their_file_is_deleted(path):
    path.write_bytes(old_record("serial_command"))
    trail = small(path, kept=1)
    for number in range(60):
        trail.record("flash", {"n": number})

    delete(trail, "audit-trail.1.jsonl")

    assert trail.holds_older_records() is False


def test_a_log_says_whether_it_is_full(path, monkeypatch):
    trail = small(path)
    for _ in range(500):
        if trail.full:
            break
        assert trail.not_written() is None, "a record was not written while there was room"
        trail.record("flash")
    assert trail.full, "500 records did not fill the log"
    assert trail.not_written() is None and len(trail.files()) == 3
    trail.record("flash")
    assert trail.not_written()["records"] == 1 and trail.full is True

    delete(trail, "audit-trail.2.jsonl")
    assert trail.full is False
    monkeypatch.setattr(audit_trail, "_MEMORY_ENTRIES", 2)
    memory = AuditTrail()
    memory.record("one")
    assert memory.full is False
    memory.record("two")
    assert memory.full is True


def test_each_file_is_described_by_its_size_and_the_times_at_its_two_ends(path, monkeypatch):
    trail, _given = full(path)
    whole = {file.name: [_entry_of(line) for line in file.read_bytes().split(b"\n") if line]
             for file in trail.files()}
    monkeypatch.setattr(AuditTrail, "_lines", lambda self: pytest.fail("the files were read whole"))

    described = trail.described_files()

    assert described == [{"name": file.name, "bytes": file.stat().st_size,
                          "from": whole[file.name][0].timestamp,
                          "to": whole[file.name][-1].timestamp,
                          "first": whole[file.name][0].entry_hash} for file in trail.files()]
    assert [file["name"] for file in described] == [
        "audit-trail.2.jsonl", "audit-trail.1.jsonl", "audit-trail.jsonl"]
    assert AuditTrail().described_files() == []


def test_a_file_s_times_leave_out_its_lines_that_are_no_record(path):
    trail = AuditTrail(path)
    given = [trail.record(name) for name in ("one", "two", "three")]
    lines = path.read_bytes().split(b"\n")
    path.write_bytes(b"\n".join([b"{damaged", *lines[1:-2], b"{damaged", b""]))

    (described,) = trail.described_files()

    assert (described["from"], described["to"]) == (given[1].timestamp, given[1].timestamp)
    assert described["first"] == given[1].entry_hash
    path.write_bytes(b"")
    assert trail.described_files() == [{"name": path.name, "bytes": 0, "from": None, "to": None,
                                        "first": None}]


def _entry_of(line: bytes):
    return audit_trail.AuditEntry(**json.loads(line))


def test_a_first_file_that_does_not_start_the_chain_is_a_break(path):
    # Lines cut off the front of a trail that was never set aside.
    trail = AuditTrail(path)
    for name in ("one", "two", "three"):
        trail.record(name)
    path.write_bytes(b"\n".join(path.read_bytes().split(b"\n")[1:]))

    assert AuditTrail(path).verify_integrity() == (False, 0)


def test_a_break_in_an_old_file_is_found_and_counted_from_the_oldest_record(path):
    trail = small(path)
    for number in range(30):
        trail.record("flash", {"n": number})
    older = path.parent / "audit-trail.1.jsonl"
    lines = older.read_bytes().split(b"\n")
    record = json.loads(lines[2])
    record["details"]["n"] = 999
    lines[2] = json.dumps(record, separators=(",", ":")).encode()
    older.write_bytes(b"\n".join(lines))

    ok, at = trail.verify_integrity()

    oldest_first = [file for file in trail.files()]
    before = sum(len(file.read_bytes().split(b"\n")) - 1 for file in oldest_first
                 if file.name not in ("audit-trail.1.jsonl", "audit-trail.jsonl"))
    assert ok is False and at == before + 2


class Board:
    """Something of the app's own that has no form in JSON."""


def holds_itself() -> list:
    looped: list = []
    looped.append(looped)
    return looped


@pytest.mark.parametrize("kept", [True, False], ids=["in a file", "in memory"])
def test_a_record_whose_details_json_cannot_hold_is_written_with_the_ones_it_can(
        path, kept, caplog):
    trail = small(path) if kept else AuditTrail()
    trail.record("app_start")

    entry = trail.record("flash", {"port": "COM7", "ports": {"COM7"}, "board": Board(),
                                   "by_place": {1: "a", "b": 2}, "loop": holds_itself()})

    assert (trail.entries[-1].action, trail.entries[-1].details) == (
        "flash", {"port": "COM7", "left_out": ["ports", "board", "by_place", "loop"]})
    assert entry.entry_hash == trail.entries[-1].entry_hash
    assert trail.not_written() is None and "Failed to append" not in caplog.text
    assert trail.verify_integrity() == (True, -1)


def test_a_text_too_long_for_a_line_is_cut_and_said_to_be(path):
    trail = AuditTrail(path)

    trail.record("serial_command", {"command": "x" * 5000, "port": "COM7", "n": 3})

    (entry,) = trail.entries
    assert len(entry.details["command"]) < 2100 and entry.details["command"].endswith("[cut]")
    assert entry.details["port"] == "COM7" and entry.details["n"] == 3


# -- the last page ------------------------------------------------------------------------------

def test_the_last_records_are_read_from_the_end_and_across_the_files(path, monkeypatch):
    monkeypatch.setattr(audit_trail, "_TAIL_BYTES", 300)    # several pieces to a file
    trail = small(path)
    for number in range(60):
        trail.record("flash", {"n": number})
    whole = trail.entries
    assert len(trail.files()) == 3
    monkeypatch.setattr(AuditTrail, "_lines", lambda self: pytest.fail("the files were read whole"))

    assert trail.tail(1) == whole[-1:]
    assert trail.tail(25) == whole[-25:], "a page that reaches back into an older file"
    assert trail.tail(10 ** 6) == whole and trail.tail(0) == []


def test_the_last_page_leaves_out_a_file_another_process_set_aside_meanwhile(path, monkeypatch):
    trail, _given = full(path)
    kept = [_entry_of(line) for name in ("audit-trail.2.jsonl", "audit-trail.jsonl")
            for line in (path.parent / name).read_bytes().split(b"\n") if line]
    real = audit_trail._lines_from_the_end

    def gone(file):
        if file.name == "audit-trail.1.jsonl":
            raise FileNotFoundError(2, "No such file", str(file))
        return real(file)

    monkeypatch.setattr(audit_trail, "_lines_from_the_end", gone)

    assert trail.tail(10 ** 6) == kept


def test_a_log_whose_file_is_being_set_aside_is_not_full(path, monkeypatch):
    trail, _given = full(path)
    # Another process has moved the file to .1 and not yet begun the next one. It was there
    # when it was looked for, and is gone when its size is asked.
    path.replace(path.with_name("set-aside"))
    real = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self, **how: self == path or real(self, **how))

    assert trail.full is False


def test_a_record_longer_than_one_piece_is_still_found_whole(path, monkeypatch):
    monkeypatch.setattr(audit_trail, "_TAIL_BYTES", 200)
    trail = AuditTrail(path)
    trail.record("flash", {"profile": "p" * 900})

    trail.record("flash", {"n": 2})

    assert trail.verify_integrity() == (True, -1), "the long record's hash was not read"
    assert [entry.details for entry in trail.tail(2)] == [{"profile": "p" * 900}, {"n": 2}]


def test_the_last_page_leaves_out_a_line_that_is_no_record(path):
    trail = AuditTrail(path)
    for name in ("one", "two", "three"):
        trail.record(name)
    lines = path.read_bytes().split(b"\n")
    lines[1] = b"{damaged"
    path.write_bytes(b"\n".join(lines))

    assert [entry.action for entry in trail.tail(3)] == ["one", "three"]


def test_a_trail_says_where_it_is_and_how_large_it_may_get(path):
    assert AuditTrail(path, max_bytes=1000, kept_files=3).limit_bytes == 4000
    assert AuditTrail(path).path == path and AuditTrail().path is None


# -- repeats are counted ------------------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(audit_trail.time, "monotonic", lambda: now[0])
    return now


def test_a_flood_of_one_refusal_costs_a_line_a_minute(path, clock):
    trail = AuditTrail(path)

    for _ in range(1000):
        trail.record_repeat("web_auth_ratelimited", {"ip": "10.0.0.9"}, source="10.0.0.9")
    assert trail.length == 1

    clock[0] += 61
    trail.record_repeat("web_auth_ratelimited", {"ip": "10.0.0.9"}, source="10.0.0.9")

    first, second = trail.entries
    assert "repeats" not in first.details
    assert second.details == {"ip": "10.0.0.9", "repeats": 999}


def test_each_source_and_each_kind_is_counted_apart(path, clock):
    trail = AuditTrail(path)

    for source in ("10.0.0.9", "10.0.0.10"):
        for action in ("web_auth_fail", "ws_reject_unauth"):
            for _ in range(3):
                trail.record_repeat(action, {"ip": source}, source=source)

    assert trail.length == 4


def test_the_counts_still_held_are_written_when_the_app_closes(path, clock):
    trail = AuditTrail(path)
    for _ in range(5):
        trail.record_repeat("web_auth_fail", {"ip": "10.0.0.9", "user": "admin"}, source="10.0.0.9")
    trail.record_repeat("ws_reject_unauth", {"ip": "10.0.0.9"}, source="10.0.0.9")

    trail.flush()
    trail.flush()

    last = trail.entries[-1]
    assert trail.length == 3 and last.action == "web_auth_fail"
    assert last.details == {"repeats": 4, "source": "10.0.0.9", "summary": True}


def test_a_flood_from_more_addresses_than_are_tracked_shares_one_count(path, clock, monkeypatch):
    monkeypatch.setattr(audit_trail, "_MAX_REPEAT_KEYS", 4)
    trail = AuditTrail(path)

    for number in range(500):
        trail.record_repeat("web_auth_fail", {"ip": f"10.0.{number}.1"}, source=f"10.0.{number}.1")

    assert trail.length <= 5 and len(trail._repeats) <= 5


def test_a_count_is_written_once_its_minute_is_over_and_anything_else_is_refused(path, clock):
    trail = AuditTrail(path)
    for _ in range(7):
        trail.record_repeat("web_auth_fail", {"ip": "10.0.0.9"}, source="10.0.0.9")

    clock[0] += 61
    trail.record_repeat("ws_reject_unauth", {"ip": "10.0.0.10"}, source="10.0.0.10")

    first, count, other = trail.entries
    assert first.action == count.action == "web_auth_fail" and other.action == "ws_reject_unauth"
    assert count.details == {"repeats": 6, "source": "10.0.0.9", "summary": True}
    assert list(trail._repeats) == [("ws_reject_unauth", "10.0.0.10")]


def test_sources_that_went_quiet_leave_their_places_to_new_ones(path, clock, monkeypatch):
    monkeypatch.setattr(audit_trail, "_MAX_REPEAT_KEYS", 4)
    trail = AuditTrail(path)
    for number in range(20):
        trail.record_repeat("web_auth_fail", {"ip": f"10.0.{number}.1"}, source=f"10.0.{number}.1")
    clock[0] += 61

    for _ in range(3):
        trail.record_repeat("web_auth_fail", {"ip": "10.9.9.9"}, source="10.9.9.9")
    trail.flush()

    assert trail.entries[-1].details == {"repeats": 2, "source": "10.9.9.9", "summary": True}


# -- the app's own trail ------------------------------------------------------------------------

@pytest.fixture
def app_path(path, monkeypatch):
    monkeypatch.setattr(audit_trail, "default_path", lambda: path)
    return path


def test_a_note_goes_into_the_apps_trail_from_anywhere_in_the_process(app_path):
    audit_trail.note("access_gate_unlocked", {"by": "password"})
    audit_trail.note("access_gate_password_set")

    assert audit_trail.app_trail() is audit_trail.app_trail()
    assert actions(AuditTrail(app_path)) == ["access_gate_unlocked", "access_gate_password_set"]
    assert AuditTrail(app_path).entries[0].details == {"by": "password"}


def test_a_note_that_can_be_caused_at_will_is_counted(app_path, clock):
    for _ in range(50):
        audit_trail.note("access_gate_locked", {"remaining_secs": 30}, counted_for="gate")
    audit_trail.app_trail().flush()

    first, count = AuditTrail(app_path).entries
    assert first.details == {"remaining_secs": 30}
    assert count.details == {"repeats": 49, "source": "gate", "summary": True}


def test_a_note_never_raises(app_path, monkeypatch, caplog):
    def broken():
        raise RuntimeError("no home folder")

    monkeypatch.setattr(audit_trail, "default_path", broken)

    audit_trail.note("access_gate_unlocked", {"by": "key"})

    assert "could not be written" in caplog.text


# -- clearing -----------------------------------------------------------------------------------

def test_clearing_removes_every_file_and_leaves_one_record_that_says_so(path):
    trail = small(path)
    for number in range(20):
        trail.record("flash", {"n": number})
    there = trail.length
    assert len(trail.files()) == 3 and trail.not_written() is None

    assert trail.clear() == there

    assert [file.name for file in trail.files()] == ["audit-trail.jsonl"]
    (left,) = trail.entries
    assert left.action == audit_trail.CLEARED and left.details == {"records_removed": there}
    assert trail.verify_integrity() == (True, -1)
    trail.record("flash")
    assert trail.verify_integrity() == (True, -1) and trail.length == 2


def test_clearing_a_full_log_removes_its_count_too(path):
    trail, _given = full(path)
    there = trail.length
    assert trail.not_written() is not None

    assert trail.clear() == there

    (left,) = trail.entries
    assert left.action == audit_trail.CLEARED and left.details == {"records_removed": there}
    assert trail.not_written() is None
    assert not path.with_name("audit-trail.jsonl.unwritten").exists()
    assert trail.verify_integrity() == (True, -1)


def a_hold(file) -> OSError:
    """What the system gives when another program holds *file*: on Windows its number of a
    sharing violation, elsewhere EBUSY."""
    if sys.platform == "win32":
        return OSError(errno.EACCES, "The file is open in another program", str(file), 32)
    return OSError(errno.EBUSY, "The file is open in another program", str(file))


def held_by_another_program(monkeypatch, name):
    """The system will not let the file called *name* go, nor be moved or replaced, as Windows
    does while another program has it open: a move away from it and its removal are refused
    as held, a move onto it as "Access is denied"."""
    real, real_replace = Path.unlink, audit_trail.os.replace

    def unlink(self, missing_ok=False):
        if self.name == name:
            raise a_hold(self)
        return real(self, missing_ok=missing_ok)

    def replace(source, target):
        if Path(source).name == name:
            raise a_hold(source)
        if Path(target).name == name:
            raise OSError(errno.EACCES, "Access is denied", str(target), 5)
        return real_replace(source, target)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(audit_trail.os, "replace", replace)


def test_a_clear_whose_count_the_system_holds_removes_nothing(path, monkeypatch):
    trail, _given = full(path)
    counted = trail.not_written()
    before = {file.name: file.read_bytes() for file in trail.files()}
    held_by_another_program(monkeypatch, "audit-trail.jsonl.unwritten")

    with pytest.raises(audit_trail.NotCleared) as refused:
        trail.clear()

    assert str(refused.value) == "The file is open in another program"
    assert {file.name: file.read_bytes() for file in trail.files()} == before
    assert trail.not_written() == counted and audit_trail.CLEARED not in actions(trail)
    assert "log_cleared_in_part" not in actions(trail)
    assert trail.verify_integrity() == (True, -1)


def a_copy_another_run_left(path, monkeypatch) -> Path:
    """The copy of the log that a mend of a run that has ended since made, when the system
    refused both its move over the log and its removal: it holds the log's records."""
    trail = small(path)
    for number in range(3):
        trail.record("flash", {"n": number})
    with path.open("ab") as fh:
        fh.write(b'{"timestamp": "torn')
    real_replace, real_unlink = audit_trail.os.replace, audit_trail.os.unlink

    def replace(source, target):
        if ".tmp." in Path(source).name:
            raise PermissionError(errno.EACCES, "Access is denied", str(source))
        return real_replace(source, target)

    def unlink(file):
        if ".tmp." in Path(file).name:
            raise PermissionError(errno.EACCES, "Access is denied", str(file))
        return real_unlink(file)

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail.os, "replace", replace)
        refusing.setattr(audit_trail.os, "unlink", unlink)
        refusing.setattr(audit_trail.os, "getpid", lambda: 4242)
        trail.record("erase")
    copy = path.with_name("audit-trail.jsonl.tmp.4242")
    assert b'"n":2' in copy.read_bytes()
    return copy


def test_a_copy_of_the_log_that_a_mend_left_is_removed_by_the_next_mend(path, monkeypatch):
    copy = a_copy_another_run_left(path, monkeypatch)

    trail = small(path)     # the start mends the torn line

    assert not copy.exists()
    assert actions(trail) == ["flash", "flash", "flash"]
    assert trail.verify_integrity() == (True, -1)


def held_copy(monkeypatch, copy: Path) -> None:
    """Another program holds *copy*: the system does not let it go."""
    real = Path.unlink

    def held(self, missing_ok=False):
        if self.name == copy.name:
            raise a_hold(self)
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)


def test_a_copy_of_the_log_that_a_mend_left_is_removed_by_a_clear(path, monkeypatch):
    copy = a_copy_another_run_left(path, monkeypatch)
    with monkeypatch.context() as holding:
        held_copy(holding, copy)
        trail = small(path)     # the start's mend cannot remove it
    trail.record("app_start")
    assert copy.exists()

    trail.clear()

    assert not copy.exists() and trail.copies() == []


def test_a_copy_of_the_log_the_system_does_not_let_go_is_named(path, monkeypatch):
    copy = a_copy_another_run_left(path, monkeypatch)
    with monkeypatch.context() as holding:
        held_copy(holding, copy)
        trail = small(path)
        trail.clear()

        assert trail.copies() == [copy.name]


def test_a_trail_that_cannot_be_written_does_not_stop_the_app(path, monkeypatch, caplog):
    trail = AuditTrail(path)

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditTrail, "_write", full)

    entry = trail.record("flash", {"port": "COM7"})

    assert entry.action == "flash" and trail.not_written()["records"] == 1
    assert "Failed to append" not in caplog.text


# -- an oldest file with no record ----------------------------------------------------------------

@pytest.mark.parametrize("held", [b"{damaged\n", b""], ids=["damaged", "empty"])
def test_an_oldest_file_with_no_record_is_deleted_when_none_was_seen_and_the_rest_checks(
        path, held):
    trail, _given = full(path)
    (path.parent / "audit-trail.2.jsonl").write_bytes(held)
    assert trail.described_files()[0]["first"] is None
    lines = held.count(b"\n")

    assert trail.delete_oldest("audit-trail.2.jsonl", None) == {"records": 0, "lines": lines}

    assert trail.entries[-1].action == "activity_log_file_deleted"
    assert trail.entries[-1].details == {"name": "audit-trail.2.jsonl", "records": 0,
                                         "lines": lines}
    assert trail.verify_integrity() == (True, -1)


def test_an_oldest_file_with_damaged_lines_among_its_records_counts_only_its_records(path):
    trail, _given = full(path)
    oldest = path.parent / "audit-trail.2.jsonl"
    oldest.write_bytes(oldest.read_bytes().split(b"\n")[0] + b"\n{damaged\n\n{damaged\n")

    assert delete(trail, "audit-trail.2.jsonl") == {"records": 1, "lines": 3}

    assert trail.entries[-1].details == {"name": "audit-trail.2.jsonl", "records": 1,
                                         "lines": 3}
    assert trail.verify_integrity() == (True, -1)


def test_none_for_an_oldest_file_whose_first_line_is_damaged_and_holds_records_deletes_nothing(
        path):
    trail, _given = full(path)
    oldest = path.parent / "audit-trail.2.jsonl"
    oldest.write_bytes(b"{damaged\n" + oldest.read_bytes())
    before = {file.name: file.read_bytes() for file in trail.files()}
    assert trail.described_files()[0]["first"] is not None

    with pytest.raises(audit_trail.NoLongerTheOldest):
        trail.delete_oldest("audit-trail.2.jsonl", None)

    assert {file.name: file.read_bytes() for file in trail.files()} == before
    assert "activity_log_file_deleted" not in actions(trail)


def test_none_for_an_oldest_file_that_begins_with_a_record_deletes_nothing(path):
    trail, _given = full(path)
    before = {file.name: file.read_bytes() for file in trail.files()}

    with pytest.raises(audit_trail.NoLongerTheOldest):
        trail.delete_oldest("audit-trail.2.jsonl", None)

    assert {file.name: file.read_bytes() for file in trail.files()} == before
    assert "activity_log_file_deleted" not in actions(trail)
    assert trail.verify_integrity() == (True, -1)


# -- a clear that stops part way ------------------------------------------------------------------

@pytest.mark.parametrize("stopped_at, went_with", [
    ("audit-trail.1.jsonl", ["audit-trail.2.jsonl"]),
    ("audit-trail.jsonl", ["audit-trail.2.jsonl", "audit-trail.1.jsonl"]),
], ids=["at an older file", "at the current file"])
def test_a_clear_the_system_stops_says_in_the_log_how_many_records_went(
        path, monkeypatch, stopped_at, went_with):
    trail, _given = full(path)
    went = sum(lines_of(path.parent / name) for name in went_with)
    left = [entry.entry_hash for entry in trail.entries][went:]
    held_by_another_program(monkeypatch, stopped_at)

    with pytest.raises(PermissionError):
        trail.clear()

    last = trail.entries[-1]
    assert (last.action, last.details) == ("log_cleared_in_part", {"records_removed": went})
    assert [entry.entry_hash for entry in trail.entries][:-1] == left
    assert audit_trail.CLEARED not in actions(trail)
    assert trail.not_written() is None, "the count stays when the files it was kept for went"
    assert trail.verify_integrity() == (True, -1)


@pytest.mark.parametrize("records", [20, 200], ids=["a log with room", "a full log"])
def test_a_clear_the_system_stops_at_the_first_file_says_no_record_went(
        path, monkeypatch, records):
    trail, _given = full(path, records)
    there = [entry.entry_hash for entry in trail.entries]
    counted = trail.not_written()
    held_by_another_program(monkeypatch, trail.files()[0].name)

    with pytest.raises(PermissionError):
        trail.clear()

    *kept, last = trail.entries
    assert [entry.entry_hash for entry in kept] == there
    assert (last.action, last.details) == ("log_cleared_in_part", {"records_removed": 0})
    assert trail.not_written() == counted, "a clear that removed nothing let the count go"
    assert (records == 200) is (counted is not None)
    assert trail.verify_integrity() == (True, -1)


def test_a_clear_whose_record_the_system_refuses_too_says_so_and_tries_nothing_more(
        path, monkeypatch, caplog):
    trail, _given = full(path)
    there = trail.length - lines_of(path.parent / "audit-trail.2.jsonl")
    held_by_another_program(monkeypatch, "audit-trail.1.jsonl")
    written = []

    def refused(self, file, entry):
        written.append(entry.action)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditTrail, "_write", refused)

    with pytest.raises(audit_trail.NotRecorded) as unsaid:
        trail.clear()

    assert str(unsaid.value) == "The file is open in another program"
    assert written == ["log_cleared_in_part"]
    assert trail.length == there and "log_cleared_in_part" not in actions(trail)
    assert "Failed to append" not in caplog.text
    assert trail.verify_integrity() == (True, -1)


def test_a_file_gone_before_the_clear_reached_it_does_not_stop_the_clear(path, monkeypatch):
    trail, _given = full(path, 20)
    there = trail.length
    real = AuditTrail.files
    monkeypatch.setattr(AuditTrail, "files", lambda self: [
        path.with_name("audit-trail.2.jsonl"), *real(self)])

    assert trail.clear() == there

    monkeypatch.setattr(AuditTrail, "files", real)
    (left,) = trail.entries
    assert (left.action, left.details) == (audit_trail.CLEARED, {"records_removed": there})
    assert trail.verify_integrity() == (True, -1)


def test_a_clear_that_cannot_take_the_lock_removes_nothing_and_says_nothing_of_a_part(
        path, monkeypatch):
    trail, _given = full(path, 20)
    before = {file.name: file.read_bytes() for file in trail.files()}
    real, asked = AuditTrail._locked, []

    def refused_once(self):
        asked.append(None)
        if len(asked) == 1:
            raise PermissionError(13, "The lock is held")
        return real(self)

    monkeypatch.setattr(AuditTrail, "_locked", refused_once)

    with pytest.raises(PermissionError):
        trail.clear()

    assert {file.name: file.read_bytes() for file in trail.files()} == before
    assert "log_cleared_in_part" not in actions(trail)


def test_a_blank_line_of_a_file_a_clear_removed_is_not_counted_as_a_record(path, monkeypatch):
    trail, _given = full(path)
    oldest = path.parent / "audit-trail.2.jsonl"
    went = lines_of(oldest)
    oldest.write_bytes(oldest.read_bytes().replace(b"\n", b"\n\n", 1))
    held_by_another_program(monkeypatch, "audit-trail.1.jsonl")

    with pytest.raises(PermissionError):
        trail.clear()

    assert trail.entries[-1].details == {"records_removed": went}


def test_a_blank_line_is_not_counted_among_the_records_a_clear_removed(path):
    trail, _given = full(path)
    there = trail.length
    path.write_bytes(path.read_bytes().replace(b"\n", b"\n\n", 1))

    assert trail.clear() == there


# -- a file of the log that another program holds -------------------------------------------------

HELD = Refusal(True, "The file is open in another program")


def written_or_counted(trail, action, details) -> tuple[bool, bool]:
    """Record, and say whether the record was written and whether it was counted."""
    before = (trail.not_written() or {"records": 0})["records"]
    entry = trail.record(action, details)
    written = trail.entries[-1].entry_hash == entry.entry_hash
    return written, (trail.not_written() or {"records": 0})["records"] == before + 1


@pytest.mark.parametrize("held", ["audit-trail.2.jsonl", "audit-trail.1.jsonl",
                                  "audit-trail.jsonl"],
                         ids=["the oldest file", "an older file", "the current file"])
def test_no_record_goes_uncounted_after_a_clear_stopped_at_a_held_file(path, monkeypatch, held,
                                                                      caplog):
    trail, _given = full(path)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, held)
        with pytest.raises(PermissionError):
            trail.clear()
        stopped = [entry.entry_hash for entry in trail.entries]

        for number in range(3):
            assert written_or_counted(trail, "flash", {"after": number}) == (False, True)
            assert trail.full or trail.refusal == HELD, (
                "a record went and nothing says the log stopped")
        assert [entry.entry_hash for entry in trail.entries] == stopped
        assert trail.verify_integrity() == (True, -1)
        counted = trail.not_written()

    if trail.full:
        delete(trail, trail.files()[0].name)
    trail.record("app_start")

    assert [entry.details for entry in trail.entries if entry.action == audit_trail.UNWRITTEN
            ] == [counted]
    assert actions(trail)[-1] == "app_start" and trail.refusal is None
    assert trail.not_written() is None
    assert caplog.text.count("Failed to append") == 0
    assert trail.verify_integrity() == (True, -1)


@pytest.mark.parametrize("held", ["audit-trail.1.jsonl", "audit-trail.jsonl"],
                         ids=["an older file", "the current file"])
def test_no_record_goes_uncounted_while_a_held_file_cannot_be_moved_to_make_room(
        path, monkeypatch, held, caplog):
    trail = AuditTrail(path, max_bytes=2000, kept_files=3)
    for number in range(20):
        trail.record("flash", {"n": number})
    assert not trail.full and path.with_name("audit-trail.1.jsonl").exists()
    with monkeypatch.context() as holding:
        held_by_another_program(holding, held)
        seen = []
        for number in range(40):
            seen.append(written_or_counted(trail, "flash", {"held": number}))
            assert seen[-1][0] or trail.refusal == HELD, number
            assert not trail.full, number
        assert trail.verify_integrity() == (True, -1)

    assert all(written != counted for written, counted in seen), seen
    went = sum(counted for _written, counted in seen)
    assert went > 0 and trail.not_written()["records"] == went
    trail.record("app_start")

    assert [entry.details["records"] for entry in trail.entries
            if entry.action == audit_trail.UNWRITTEN] == [went]
    assert actions(trail)[-1] == "app_start" and trail.refusal is None
    assert caplog.text.count("Failed to append") == 0
    assert trail.verify_integrity() == (True, -1)


def at_its_size_with_two_older_files(path) -> AuditTrail:
    """A log of three older places whose current file is at its size, with ``.1`` and ``.2``:
    the next record moves every file."""
    trail = AuditTrail(path, max_bytes=2000, kept_files=3)
    until(lambda: path.with_name("audit-trail.2.jsonl").exists() and path.stat().st_size >= 2000,
          lambda number: trail.record("flash", {"n": number}))
    return trail


@pytest.mark.parametrize("held", ["audit-trail.jsonl", "audit-trail.1.jsonl",
                                  "audit-trail.2.jsonl"],
                         ids=["the current file", "an older file", "the oldest file"])
def test_a_move_refused_to_make_room_leaves_every_file_where_it_stood(path, monkeypatch, held):
    trail = at_its_size_with_two_older_files(path)
    kept = {file.name: file.read_bytes() for file in trail.files()}
    with monkeypatch.context() as holding:
        held_by_another_program(holding, held)
        for number in range(3):
            assert written_or_counted(trail, "flash", {"held": number}) == (False, True)
            assert {file.name: file.read_bytes() for file in trail.files()} == kept
            assert (trail.full, trail.refusal) == (False, HELD)

        # A delete of the oldest file while the hold lasts pulls no file into the last place.
        if held != "audit-trail.2.jsonl":
            delete(trail, "audit-trail.2.jsonl")
            del kept["audit-trail.2.jsonl"]
            assert {file.name: file.read_bytes() for file in trail.files()} == kept
            assert written_or_counted(trail, "flash", {"held": "after"}) == (False, True)
            assert {file.name: file.read_bytes() for file in trail.files()} == kept
            assert (trail.full, trail.refusal) == (False, HELD)
        assert trail.verify_integrity() == (True, -1)

    trail.record("app_start")

    assert path.with_name("audit-trail.1.jsonl").read_bytes() == kept["audit-trail.jsonl"]
    assert actions(trail)[-2:] == [audit_trail.UNWRITTEN, "app_start"]
    assert trail.verify_integrity() == (True, -1)


def test_a_first_record_of_a_new_file_that_cannot_be_written_moves_every_file_back(
        path, monkeypatch):
    trail = at_its_size_with_two_older_files(path)
    kept = {file.name: file.read_bytes() for file in trail.files()}
    real = AuditTrail._write

    def full_disk(self, file, entry):
        if entry.action == audit_trail.CONTINUED:
            raise OSError(28, "There is not enough space on the disk")
        return real(self, file, entry)

    monkeypatch.setattr(AuditTrail, "_write", full_disk)

    assert written_or_counted(trail, "flash", {}) == (False, True)

    assert {file.name: file.read_bytes() for file in trail.files()} == kept
    assert trail.verify_integrity() == (True, -1)


def test_a_torn_last_line_of_a_held_current_file_counts_the_record(path, monkeypatch, caplog):
    trail = small(path)
    trail.record("app_start")
    with path.open("ab") as fh:
        fh.write(b'{"timestamp": "torn')
    with monkeypatch.context() as holding:
        held_by_another_program(holding, "audit-trail.jsonl")
        assert written_or_counted(trail, "flash", {"n": 1}) == (False, True)
        # Mending replaces the file: a move onto a held file is "Access is denied", as
        # onto a file that cannot be written.
        assert trail.refusal == Refusal(False, "Access is denied")

    trail.record("flash", {"n": 2})

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "flash"]
    assert caplog.text.count("Failed to append") == 0
    assert trail.verify_integrity() == (True, -1)


# -- a record the system refuses on its way -------------------------------------------------------

def refused_to_open(monkeypatch, *names, error=None):
    """The system refuses to open the files called *names* for writing."""
    real = audit_trail.os.open

    def refuse(file, flags, mode=0o777):
        if Path(file).name.split(".tmp.")[0] in names:
            raise error or PermissionError(13, "Permission denied", str(file))
        return real(file, flags, mode)

    monkeypatch.setattr(audit_trail.os, "open", refuse)


def test_a_record_whose_append_the_system_refuses_is_counted(path, monkeypatch, caplog):
    trail = small(path)
    trail.record("app_start")
    with monkeypatch.context() as refusing:
        refused_to_open(refusing, "audit-trail.jsonl")
        for number in range(2):
            assert written_or_counted(trail, "flash", {"n": number}) == (False, True)
            assert trail.refusal == Refusal(False, "Permission denied")
    assert trail.not_written()["records"] == 2 and trail.count_not_on_disk() is None

    trail.record("app_start")

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "app_start"]
    assert trail.refusal is None and trail.not_written() is None
    assert caplog.text.count("Failed to append") == 0
    assert trail.verify_integrity() == (True, -1)


def test_a_refused_append_whose_count_cannot_be_kept_on_disk_keeps_it_for_the_run(
        path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    with monkeypatch.context() as refusing:
        refused_to_open(refusing, "audit-trail.jsonl", "audit-trail.jsonl.unwritten")
        given = [trail.record("flash", {"n": number}) for number in range(2)]

    assert unmarked(trail.not_written()) == {"records": 2, "from": given[0].timestamp,
                                             "to": given[1].timestamp}
    assert trail.count_not_on_disk() == "Permission denied"
    assert not path.with_name("audit-trail.jsonl.unwritten").exists()

    trail.record("app_start")

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "app_start"]
    assert trail.not_written() is None and trail.count_not_on_disk() is None


def test_a_record_the_system_took_and_did_not_put_on_the_disk_is_written_and_not_counted(
        path, monkeypatch, caplog):
    trail = small(path)
    trail.record("app_start")

    def unsure(fd):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(audit_trail.os, "fsync", unsure)

    assert written_or_counted(trail, "flash", {}) == (True, False)
    assert trail.refusal is None and trail.not_written() is None
    assert "did not say that it is on the disk: Input/output error" in caplog.text


def test_a_record_the_system_did_not_confirm_is_said_until_a_later_one_is(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")

    def unsure(fd):
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail.os, "fsync", unsure)
        trail.record("flash")
        assert trail.unconfirmed == "Input/output error"
        trail.record("flash")
    assert trail.unconfirmed == "Input/output error"

    trail.record("app_start")

    assert trail.unconfirmed is None and trail.not_written() is None


# -- what is said of a refusal --------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Windows's own numbers of an error")
@pytest.mark.parametrize("number, held", [(32, True), (33, True), (5, False), (112, False),
                                          (None, False)],
                         ids=["a sharing violation", "a lock violation", "access denied",
                              "a full disk", "no number of Windows's"])
def test_on_windows_only_a_sharing_or_a_lock_violation_is_said_to_be_held(number, held):
    refused = (OSError(errno.EACCES, "said", "f") if number is None
               else OSError(errno.EACCES, "said", "f", number))

    assert audit_trail._a_hold(refused) is held


def test_elsewhere_only_a_busy_file_is_said_to_be_held(monkeypatch):
    monkeypatch.setattr(audit_trail.sys, "platform", "linux")

    assert audit_trail._a_hold(OSError(errno.EBUSY, "Device or resource busy")) is True
    assert audit_trail._a_hold(OSError(errno.EACCES, "Permission denied")) is False


def test_a_torn_line_a_full_disk_keeps_from_being_mended_is_not_said_to_be_held(
        path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    with path.open("ab") as fh:
        fh.write(b'{"timestamp": "torn')

    def full_disk(where, data):
        raise OSError(errno.ENOSPC, "There is not enough space on the disk", str(where))

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail, "_atomic_write_bytes", full_disk)
        assert written_or_counted(trail, "flash", {}) == (False, True)
        assert trail.refusal == Refusal(False, "There is not enough space on the disk")

    trail.record("app_start")

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "app_start"]
    assert trail.refusal is None and trail.verify_integrity() == (True, -1)


def test_a_count_that_cannot_be_read_while_a_file_is_held_is_not_started_again(
        path, monkeypatch):
    trail = at_its_size_with_two_older_files(path)
    path.with_name("audit-trail.jsonl.unwritten").write_bytes(b"{bad")
    with monkeypatch.context() as holding:
        held_by_another_program(holding, "audit-trail.1.jsonl")
        for number in range(2):
            trail.record("flash", {"held": number})
            assert trail.not_written()["records"] is None and trail.refusal == HELD

    trail.record("app_start")

    assert actions(trail)[-2:] == [audit_trail.UNWRITTEN, "app_start"]
    assert unmarked(trail.entries[-2].details) == {"records": None, "from": None, "to": None}
    assert trail.not_written() is None and trail.verify_integrity() == (True, -1)


def test_a_count_not_known_keeps_its_mark_and_the_record_of_it_carries_it(path):
    trail = small(path)
    trail.record("app_start")
    kept = {"records": None, "from": None, "to": None, "mark": "0a1b2c3d4e5f6071"}
    path.with_name("audit-trail.jsonl.unwritten").write_text(json.dumps(kept), encoding="utf-8")

    assert trail.not_written() == kept
    trail.record("flash")

    assert trail.entries[-2].details == kept


@pytest.mark.parametrize("then", ["a new count kept", "the file let go"])
def test_a_count_that_cannot_be_read_after_one_that_stood_in_the_log_went_is_said(
        path, monkeypatch, then):
    trail = small(path)
    trail.record("app_start")
    count = path.with_name("audit-trail.jsonl.unwritten")
    count.write_bytes(b"not json")
    with monkeypatch.context() as holding:
        held_by_another_program(holding, count.name)
        trail.record("flash")       # says it as not known; its file cannot go
    if then == "a new count kept":

        def refused():
            raise PermissionError(errno.EACCES, "Permission denied")

        with monkeypatch.context() as refusing:
            refusing.setattr(trail, "_room", refused)   # before the count's file is let go
            trail.record("flash")
        assert trail.not_written()["records"] == 1
    else:
        trail.record("flash")
        assert not count.exists()
    count.write_bytes(b"not json")  # another count, which cannot be read either

    assert trail.not_written() == audit_trail.UNKNOWN


def test_a_count_an_older_version_kept_is_given_a_mark_when_it_grows(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = a_count_of_two(path)
    with monkeypatch.context() as refusing:
        refused_to_open(refusing, path.name)
        trail.record("flash")

    kept = json.loads(count.read_bytes())
    assert kept["records"] == 3 and type(kept["mark"]) is str


def test_a_count_kept_as_not_known_is_not_said_to_be_damaged_each_time_it_is_read(
        path, caplog):
    trail = small(path)
    trail.record("app_start")
    path.with_name("audit-trail.jsonl.unwritten").write_text(json.dumps(audit_trail.UNKNOWN),
                                                             encoding="utf-8")

    assert trail.not_written() == audit_trail.UNKNOWN
    assert "could not be read" not in caplog.text


def a_count_of_two(path) -> Path:
    count = path.with_name("audit-trail.jsonl.unwritten")
    count.write_text(json.dumps({"records": 2, "from": "2026-11-24T00:00:00+00:00",
                                 "to": "2026-11-24T00:01:00+00:00"}), encoding="utf-8")
    return count


def test_a_record_counted_while_a_count_that_stands_in_the_log_is_kept_is_counted(
        path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = a_count_of_two(path)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, count.name)
        trail.record("flash")
    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "flash"] and count.exists()
    with path.open("ab") as fh:
        fh.write(b'{"timestamp": "torn')
    real = audit_trail._atomic_write_bytes

    def full_disk(where, data):
        if where == path:
            raise OSError(errno.ENOSPC, "There is not enough space on the disk", str(where))
        return real(where, data)

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail, "_atomic_write_bytes", full_disk)
        entry = trail.record("erase")

    assert unmarked(trail.not_written()) == {"records": 1, "from": entry.timestamp,
                                             "to": entry.timestamp}


def test_a_count_another_process_keeps_after_a_held_count_went_is_read(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = a_count_of_two(path)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, count.name)
        trail.record("flash")
    trail.record("flash")
    assert not count.exists()
    # A gate command in a terminal is another process with a trail of its own.
    other = small(path)
    with monkeypatch.context() as refusing:
        refused_to_open(refusing, path.name)
        entry = other.record("gate_unlock")

    assert unmarked(trail.not_written()) == {"records": 1, "from": entry.timestamp,
                                             "to": entry.timestamp}
    trail.record("app_start")
    assert actions(trail)[-2:] == [audit_trail.UNWRITTEN, "app_start"]
    assert trail.entries[-2].details["records"] == 1


def test_a_count_kept_in_memory_is_written_once_while_its_file_cannot_go(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = a_count_of_two(path)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, count.name)
        with monkeypatch.context() as refusing:
            refused_to_open(refusing, path.name)
            trail.record("flash")
        assert trail.not_written()["records"] == 3
        assert trail.count_not_on_disk() == "Access is denied"
        trail.record("erase")
        trail.record("erase")

    assert actions(trail) == ["app_start", audit_trail.UNWRITTEN, "erase", "erase"]
    assert trail.entries[1].details["records"] == 3
    assert trail.not_written() is None and trail.verify_integrity() == (True, -1)


def refused_twice(trail, monkeypatch) -> list:
    """Two records the system refuses: a count of two, made by the log itself."""
    with monkeypatch.context() as refusing:
        refused_to_open(refusing, trail.path.name)
        return [trail.record("flash", {"n": number}) for number in range(2)]


def test_a_count_carries_a_mark_made_when_it_begins_and_the_record_of_it_carries_it_too(
        path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = path.with_name("audit-trail.jsonl.unwritten")
    refused_twice(trail, monkeypatch)
    mark = json.loads(count.read_bytes())["mark"]
    assert type(mark) is str and len(mark) >= 16
    refused_twice(trail, monkeypatch)
    assert json.loads(count.read_bytes())["mark"] == mark, "a count took another mark as it grew"

    trail.record("app_start")

    assert trail.entries[-2].details == {"records": 4, "from": trail.entries[-2].details["from"],
                                         "to": trail.entries[-2].details["to"], "mark": mark}
    refused_twice(trail, monkeypatch)
    assert json.loads(count.read_bytes())["mark"] != mark, "a new count took the mark of the last"


@pytest.mark.parametrize("then", ["written", "refused, then written"])
def test_a_count_another_process_writes_after_a_count_whose_file_could_not_go_is_said(
        path, monkeypatch, then):
    app = small(path)
    app.record("app_start")
    count = path.with_name("audit-trail.jsonl.unwritten")
    refused_twice(app, monkeypatch)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, count.name)
        app.record("erase")
    assert count.exists() and actions(app)[-2:] == [audit_trail.UNWRITTEN, "erase"]
    # A gate command in a terminal is another process with a trail of its own. The other
    # program has let go of the count's file.
    command = small(path)

    def refused():
        raise PermissionError(errno.EACCES, "Permission denied")

    with monkeypatch.context() as refusing:
        refusing.setattr(command, "_room", refused)
        given = [command.record("gate_unlock")]
    if then.startswith("refused"):
        with monkeypatch.context() as refusing:
            refused_to_open(refusing, path.name)
            given.append(app.record("flash"))
    app.record("app_start")

    said = [entry.details for entry in app.entries if entry.action == audit_trail.UNWRITTEN]
    assert [counted["records"] for counted in said] == [2, len(given)]
    assert (said[1]["from"], said[1]["to"]) == (given[0].timestamp, given[-1].timestamp)
    assert said[0]["mark"] != said[1]["mark"]
    assert not count.exists() and app.not_written() is None


def test_a_full_log_looks_for_the_record_of_its_count_once_while_nothing_is_written(
        path, monkeypatch):
    full(path)
    oldest, read = path.with_name("audit-trail.2.jsonl"), []
    real = audit_trail._lines_from_the_end
    monkeypatch.setattr(audit_trail, "_lines_from_the_end",
                        lambda file: read.append(file.name) or real(file))
    again = small(path)

    for number in range(3):
        again.record("flash", {"more": number})

    assert read.count(oldest.name) == 1
    assert again.not_written()["records"] > 3


def test_a_count_another_process_said_since_a_look_found_no_record_of_it_is_not_said_again(
        path, monkeypatch):
    app = small(path)
    app.record("app_start")
    count = path.with_name("audit-trail.jsonl.unwritten")
    refused_twice(app, monkeypatch)     # the second looked for the count's record, and found none
    command = small(path)
    with monkeypatch.context() as holding:
        held_by_another_program(holding, count.name)
        command.record("gate_unlock")   # writes the count's record; its file cannot go
    assert count.exists() and actions(app).count(audit_trail.UNWRITTEN) == 1

    app.record("app_start")

    assert actions(app).count(audit_trail.UNWRITTEN) == 1, "the count was said twice"
    assert not count.exists()


def test_only_the_record_of_a_count_says_that_count(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = path.with_name("audit-trail.jsonl.unwritten")
    refused_twice(trail, monkeypatch)
    mark = json.loads(count.read_bytes())["mark"]
    last = trail.entries[-1].entry_hash
    # Lines that hold the mark and are not the record of its count.
    for action, details in [("note", {"mark": mark}),
                            (audit_trail.UNWRITTEN, {"records": 1, "from": "a", "to": "b",
                                                     "mark": "another", "said": mark}),
                            (audit_trail.UNWRITTEN, [mark])]:
        entry = audit_trail.AuditEntry("2026-11-30T00:00:00+00:00", action, details, last)
        with path.open("ab") as fh:
            fh.write(json.dumps(audit_trail.asdict(entry)).encode() + b"\n")
        last = entry.entry_hash

    trail.record("app_start")

    said = [entry.details for entry in trail.entries if entry.action == audit_trail.UNWRITTEN
            and type(entry.details) is dict and entry.details.get("mark") == mark]
    assert [counted["records"] for counted in said] == [2] and not count.exists()


def test_a_record_the_system_takes_in_parts_is_written_whole(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    real = audit_trail.os.write
    with monkeypatch.context() as parts:
        parts.setattr(audit_trail.os, "write", lambda fd, data: real(fd, data[:7]))
        assert written_or_counted(trail, "flash", {"n": 1}) == (True, False)

    assert actions(trail) == ["app_start", "flash"]
    assert trail.verify_integrity() == (True, -1)


# -- a run that ends on a record's way ------------------------------------------------------------

class Ended(BaseException):
    """The app ends here, killed or with the power gone: nothing on a record's way catches it."""


def test_a_log_a_run_left_between_two_moves_has_room_and_the_next_record_ends_the_moves(
        path, monkeypatch):
    trail = at_its_size_with_two_older_files(path)
    kept = {file.name: file.read_bytes() for file in trail.files()}
    real, moves = audit_trail.os.replace, []

    def replace(source, target):
        moves.append(Path(source).name)
        if len(moves) == 2:
            raise Ended
        return real(source, target)

    with monkeypatch.context() as ending:
        ending.setattr(audit_trail.os, "replace", replace)
        with pytest.raises(Ended):
            trail.record("flash")
    assert not path.with_name("audit-trail.2.jsonl").exists()

    again = AuditTrail(path, max_bytes=2000, kept_files=3)

    assert again.full is False
    again.record("app_start")
    assert {number: path.with_name(f"audit-trail.{number}.jsonl").read_bytes()
            for number in (1, 2, 3)} == {1: kept["audit-trail.jsonl"],
                                         2: kept["audit-trail.1.jsonl"],
                                         3: kept["audit-trail.2.jsonl"]}
    assert actions(again)[-2:] == [audit_trail.CONTINUED, "app_start"]
    assert again.verify_integrity() == (True, -1)


def test_a_log_is_full_only_when_every_place_holds_a_file(path):
    trail = at_its_size_with_two_older_files(path)
    place = path.with_name("audit-trail.3.jsonl")
    place.write_bytes(path.with_name("audit-trail.2.jsonl").read_bytes())
    assert trail.full is True
    path.with_name("audit-trail.1.jsonl").rename(path.with_name("audit-trail.0.jsonl"))

    assert trail.full is False


def test_a_current_file_a_run_left_without_its_first_record_still_checks_once_it_is_the_oldest(
        path, monkeypatch):
    trail = AuditTrail(path, max_bytes=2000, kept_files=3)
    until(lambda: path.with_name("audit-trail.1.jsonl").exists() and path.stat().st_size >= 2000,
          lambda _number: trail.record("flash"))
    real = AuditTrail._write

    def ended(self, file, entry):
        if entry.action == audit_trail.CONTINUED:
            raise Ended
        return real(self, file, entry)

    with monkeypatch.context() as ending:
        ending.setattr(AuditTrail, "_write", ended)
        with pytest.raises(Ended):
            trail.record("flash")
    assert not path.exists()
    again = AuditTrail(path, max_bytes=2000, kept_files=3)
    again.record("app_start")
    until(path.with_name("audit-trail.3.jsonl").exists, lambda _number: again.record("flash"))
    for name in ("audit-trail.3.jsonl", "audit-trail.2.jsonl"):
        delete(again, name)

    assert again.verify_integrity() == (True, -1)


@pytest.mark.parametrize("emptied", ["removed by hand", "its only line torn"])
def test_the_first_record_of_an_emptied_current_file_says_the_log_goes_on(path, emptied):
    trail = small(path)
    until(path.with_name("audit-trail.1.jsonl").exists, lambda _number: trail.record("flash"))
    if emptied == "removed by hand":
        path.unlink()
    else:
        path.write_bytes(b'{"timestamp": "torn')
    last = trail.entries[-1].entry_hash     # the last record of the file before
    again = small(path)

    again.record("app_start")

    lines = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert [line["action"] for line in lines] == [audit_trail.CONTINUED, "app_start"]
    assert (lines[0]["details"], lines[0]["prev_hash"]) == (
        {"file_before": "audit-trail.1.jsonl"}, last)
    assert lines[1]["prev_hash"] == lines[0]["entry_hash"]
    assert again.verify_integrity() == (True, -1)


def test_a_count_whose_record_a_run_wrote_before_it_ended_is_said_once(path, monkeypatch):
    trail = small(path)
    trail.record("app_start")
    count = path.with_name("audit-trail.jsonl.unwritten")
    refused_twice(trail, monkeypatch)
    real = Path.unlink

    def ended(self, missing_ok=False):
        if self.name == count.name:
            raise Ended
        return real(self, missing_ok=missing_ok)

    with monkeypatch.context() as ending:
        ending.setattr(Path, "unlink", ended)
        with pytest.raises(Ended):
            trail.record("erase")
    assert count.exists() and actions(trail) == ["app_start", audit_trail.UNWRITTEN]
    again = small(path)

    assert again.not_written() is None
    again.record("app_start")

    assert actions(again) == ["app_start", audit_trail.UNWRITTEN, "app_start"]
    assert not count.exists() and again.not_written() is None


# -- every call of the system on a record's way ---------------------------------------------------

#: A count of two records that the log began and has not written yet, with its mark.
TWO = {"records": 2, "from": "2026-11-24T00:00:00+00:00", "to": "2026-11-24T00:01:00+00:00",
       "mark": "5f0c3e2a9b1d4c7e"}


def at_its_size_with_a_count(path) -> AuditTrail:
    """The next record moves every file, looks for the record of a count of two in the log, and
    writes it before itself."""
    trail = at_its_size_with_two_older_files(path)
    path.with_name("audit-trail.jsonl.unwritten").write_text(json.dumps(TWO), encoding="utf-8")
    return trail


def with_a_torn_line(path) -> AuditTrail:
    """The next record mends a line another process left torn."""
    trail = small(path)
    for number in range(3):
        trail.record("flash", {"n": number})
    with path.open("ab") as fh:
        fh.write(b'{"timestamp": "torn')
    return trail


def full_with_a_count(path) -> AuditTrail:
    """A full log with a count, opened again: the next record looks for the count's record."""
    trail = small(path)
    until(lambda: trail.full, lambda _number: trail.record("flash"))
    trail.record("flash")
    return small(path)


C, T = "audit-trail.jsonl", "audit-trail.jsonl.unwritten"
#: Each call of the system on the way of one record, in the order it is made, and what becomes
#: of the record when the system refuses that call: "counted" (and the refusal is said),
#: "written", "written, not confirmed" (and that is said), "written, not known" (the count could
#: not be read, and a record says so), "full" (counted, as a full log counts), "full, not
#: known", "full, in memory" (the count's file could not be written). A look for a count's
#: record that the system refuses finds none: the count is said or counted on.
WAY = {
    "making room with a count to write": (at_its_size_with_a_count, [
        ("stat", C, "counted"), ("stat", C, "counted"),
        ("read", C, "counted"),                            # is its last line torn
        ("stat", C, "counted"),                            # its size
        ("stat", "audit-trail.1.jsonl", "counted"),        # the lowest empty place
        ("stat", "audit-trail.2.jsonl", "counted"), ("stat", "audit-trail.3.jsonl", "counted"),
        ("stat", C, "counted"), ("read", C, "counted"),    # its last record
        ("move", "audit-trail.2.jsonl -> audit-trail.3.jsonl", "counted"),
        ("move", "audit-trail.1.jsonl -> audit-trail.2.jsonl", "counted"),
        ("move", f"{C} -> audit-trail.1.jsonl", "counted"),
        ("open", C, "counted"), ("write", C, "counted"),  # the new file's first record
        ("fsync", C, "written"),
        ("read", T, "written, not known"),                 # the count
        ("stat", C, "written"),                            # a look for its record
        ("stat", "audit-trail.3.jsonl", "written"), ("stat", "audit-trail.2.jsonl", "written"),
        ("stat", "audit-trail.1.jsonl", "written"), ("stat", C, "written"),
        ("read", C, "written"), ("read", "audit-trail.1.jsonl", "written"),
        ("read", "audit-trail.2.jsonl", "written"), ("read", "audit-trail.3.jsonl", "written"),
        ("stat", C, "counted"), ("read", C, "counted"),    # the count's record
        ("open", C, "counted"), ("write", C, "counted"), ("fsync", C, "written"),
        ("stat", T, "written"), ("remove", T, "written"),  # the count let go
        ("stat", C, "counted"), ("read", C, "counted"),    # the record
        ("open", C, "counted"), ("write", C, "counted"),
        ("fsync", C, "written, not confirmed")]),
    "mending a torn line": (with_a_torn_line, [
        ("stat", C, "counted"), ("stat", C, "counted"), ("read", C, "counted"),
        ("read", C, "counted"), ("read whole", C, "counted"),
        ("open", f"{C}.tmp", "counted"), ("fsync", f"{C}.tmp", "counted"),
        ("move", f"{C}.tmp -> {C}", "counted"),
        ("chmod", C, "written"),
        ("stat", C, "counted"),
        ("read", T, "written, not known"),
        ("stat", T, "written"), ("remove", T, "written"),
        ("stat", C, "counted"), ("read", C, "counted"),
        ("open", C, "counted"), ("write", C, "counted"), ("fsync", C, "written, not confirmed")]),
    "a full log": (full_with_a_count, [
        ("stat", C, "counted"), ("stat", C, "counted"), ("read", C, "counted"),
        ("stat", C, "counted"), ("stat", "audit-trail.1.jsonl", "counted"),
        ("stat", "audit-trail.2.jsonl", "counted"),
        ("read", T, "full, not known"),
        ("stat", C, "full"),                               # a look for the count's record
        ("stat", "audit-trail.2.jsonl", "full"), ("stat", "audit-trail.1.jsonl", "full"),
        ("stat", C, "full"), ("read", C, "full"), ("read", "audit-trail.1.jsonl", "full"),
        ("read", "audit-trail.2.jsonl", "full"),
        ("open", f"{T}.tmp", "full, in memory"), ("fsync", f"{T}.tmp", "full, in memory"),
        ("move", f"{T}.tmp -> {T}", "full, in memory")]),
}


def refused(call: str, name: str, kind: str) -> tuple[OSError, bool]:
    """What the system raises for *call* on *name*, and whether that says the file is held.
    Another program's hold, as read on this machine: a move away from a held file and its
    removal carry Windows's number of a sharing violation, a move onto it is "Access is
    denied", and an open, a read or a write goes through the C runtime, which gives errno 13
    and no number of Windows's. Elsewhere a hold is EBUSY. The other error is a full disk."""
    if kind == "other":
        return OSError(errno.ENOSPC, "There is not enough space on the disk", name), False
    if sys.platform != "win32":
        return OSError(errno.EBUSY, "Device or resource busy", name), True
    if call == "move" and ".tmp" in name.split(" -> ")[0]:
        return OSError(errno.EACCES, "Access is denied", name, 5), False
    if call in ("move", "remove", "stat"):
        return OSError(errno.EACCES, "The process cannot access the file because it is being "
                       "used by another process", name, 32), True
    return OSError(errno.EACCES, "Permission denied", name), False


class TheSystem:
    """Stands in for the system under the activity log. It notes, in order, each call made on a
    file of the log, and at *refuse* refuses that call as the system would, or, for "ended",
    ends the app there: before the call is made, but for a write, of which half is made."""

    def __init__(self, patch, refuse: tuple[int, str] | None):
        self.calls: list[tuple[str, str]] = []
        self.refused: tuple[OSError, bool] | None = None
        fds: dict[int, str] = {}
        real_open, real_os_open, real_write = open, audit_trail.os.open, audit_trail.os.write
        real_fsync, real_replace = audit_trail.os.fsync, audit_trail.os.replace
        real_chmod, real_unlink = audit_trail.os.chmod, Path.unlink
        real_read_bytes, real_stat = Path.read_bytes, Path.stat

        def call(kind, name, made_in_part=lambda: None):
            self.calls.append((kind, re.sub(r"\.tmp\.\d+", ".tmp", name)))
            if refuse is None or len(self.calls) - 1 != refuse[0]:
                return
            if refuse[1] == "ended":
                made_in_part()
                raise Ended
            self.refused = refused(*self.calls[-1], refuse[1])
            raise self.refused[0]

        def ours(file) -> bool:
            return Path(file).name.startswith("audit-trail") and Path(file).suffix != ".lock"

        def fake_open(file, *args, **kwargs):
            if ours(file):
                call("read", Path(file).name)
            return real_open(file, *args, **kwargs)

        def fake_os_open(file, flags, mode=0o777):
            if not ours(file):
                return real_os_open(file, flags, mode)
            call("open", Path(file).name)
            fd = real_os_open(file, flags, mode)
            fds[fd] = Path(file).name
            return fd

        def fake_write(fd, data):
            if fd in fds:
                call("write", fds[fd], lambda: real_write(fd, data[:len(data) // 2]))
            return real_write(fd, data)

        def fake_fsync(fd):
            if fd in fds:
                call("fsync", fds[fd])
            return real_fsync(fd)

        def fake_replace(source, target):
            if ours(source):
                call("move", f"{Path(source).name} -> {Path(target).name}")
            return real_replace(source, target)

        def fake_chmod(file, mode):
            if ours(file):
                call("chmod", Path(file).name)
            return real_chmod(file, mode)

        def fake_unlink(self, missing_ok=False):
            if ours(self):
                call("remove", self.name)
            return real_unlink(self, missing_ok=missing_ok)

        def fake_read_bytes(self):
            if ours(self):
                call("read whole", self.name)
            return real_read_bytes(self)

        def fake_stat(self, *, follow_symlinks=True):
            if ours(self):
                call("stat", self.name)
            return real_stat(self, follow_symlinks=follow_symlinks)

        patch.setattr(audit_trail, "open", fake_open, raising=False)
        patch.setattr(audit_trail.os, "open", fake_os_open)
        patch.setattr(audit_trail.os, "write", fake_write)
        patch.setattr(audit_trail.os, "fsync", fake_fsync)
        patch.setattr(audit_trail.os, "replace", fake_replace)
        patch.setattr(audit_trail.os, "chmod", fake_chmod)
        patch.setattr(Path, "unlink", fake_unlink)
        patch.setattr(Path, "read_bytes", fake_read_bytes)
        patch.setattr(Path, "stat", fake_stat)


def accounted(trail) -> tuple[int, bool]:
    """How many records were tried, as the records in the files and the count say, and whether
    some of them are an unknown number."""
    tried, unknown = 0, False
    counts = [entry.details for entry in trail.entries if entry.action == audit_trail.UNWRITTEN]
    tried += sum(1 for entry in trail.entries
                 if entry.action not in (audit_trail.UNWRITTEN, audit_trail.CONTINUED))
    for counted in [*counts, trail.not_written() or {"records": 0}]:
        unknown |= counted["records"] is None
        tried += counted["records"] or 0
    return tried, unknown


def tried_so_far(trail) -> int:
    """How many records were tried before a record: those in the files and the count in its
    file, read as they stand, so that the record makes its own look for the count's record."""
    entries, count = trail.entries, trail.path.with_name(T)
    tried = sum(1 for entry in entries
                if entry.action not in (audit_trail.UNWRITTEN, audit_trail.CONTINUED))
    tried += sum(entry.details["records"] for entry in entries
                 if entry.action == audit_trail.UNWRITTEN)
    return tried + (json.loads(count.read_bytes())["records"] if count.exists() else 0)


def kept_as_they_were(before: dict, now: dict) -> list[str]:
    """What became of the files a person kept: each stands where it stood with its bytes, or
    each moved one place along whole, and the current file lost no whole line."""
    moved = "audit-trail.3.jsonl" in now and "audit-trail.3.jsonl" not in before
    wrong = []
    for name, data in before.items():
        place = ({C: "audit-trail.1.jsonl", "audit-trail.1.jsonl": "audit-trail.2.jsonl",
                  "audit-trail.2.jsonl": "audit-trail.3.jsonl"}[name] if moved else name)
        whole = data[:data.rfind(b"\n") + 1] if place == C else data
        if not now.get(place, b"").startswith(whole) or (place != C and now[place] != data):
            wrong.append(f"{name} is not kept as {place}")
    if not moved and set(now) != set(before):
        wrong.append(f"the files {sorted(before)} became {sorted(now)}")
    return wrong


def checks_from_each_file(trail, folder: Path) -> list[str]:
    """The files of the log from which on the chain does not check: as it would be checked once
    the files before it are deleted."""
    files, broken = trail.files(), []
    for first, file in enumerate(files):
        copy = folder / f"from-{first}"
        copy.mkdir()
        for kept in files[first:]:
            shutil.copyfile(kept, copy / kept.name)
        if AuditTrail(copy / trail.path.name).verify_integrity() != (True, -1):
            broken.append(file.name)
    return broken


def full_with_a_place_empty(trail) -> bool:
    places = [trail.path.with_name(f"audit-trail.{number}.jsonl")
              for number in range(1, trail._kept_files + 1)]
    return trail.full and not all(place.exists() for place in places)


CASES = [(way, at, kind) for way, (_made, calls) in WAY.items()
         for at in [None, *range(len(calls))] for kind in ([None] if at is None
                                                           else ["held", "other"])]


@pytest.mark.parametrize("way, at, kind", CASES, ids=[
    f"{way}, nothing refused" if at is None
    else f"{way}, {at} {WAY[way][1][at][0]} {WAY[way][1][at][1]}, {kind}"
    for way, at, kind in CASES])
def test_a_record_is_written_or_counted_whatever_call_on_its_way_the_system_refuses(
        path, monkeypatch, way, at, kind):
    made, calls = WAY[way]
    trail = made(path)
    before = {file.name: file.read_bytes() for file in trail.files()}
    tried = tried_so_far(trail)

    with monkeypatch.context() as patch:
        system = TheSystem(patch, None if at is None else (at, kind))
        entry = trail.record("flash", {"case": way})

    expected = [(call, name) for call, name, _then in calls]
    if at is None:
        assert system.calls == expected, "a call on the way that the sweep does not refuse"
        return
    assert system.calls[:at + 1] == expected[:at + 1]
    then = calls[at][2]
    error, held = system.refused
    written = entry.entry_hash in [entry.entry_hash for entry in trail.entries]
    now, unknown = accounted(trail)
    assert written is then.startswith("written"), then
    assert trail.refusal == (Refusal(held, error.strerror) if then == "counted" else None)
    assert trail.count_not_on_disk() == (error.strerror if then == "full, in memory" else None)
    assert trail.unconfirmed == (error.strerror if then == "written, not confirmed" else None)
    if then.endswith("not known"):
        # Read or not, the count is there no more as a number: it is said as not known.
        assert unknown and now <= tried + 1
    else:
        assert (now, unknown) == (tried + 1, False), "neither written nor counted, or both"
    assert kept_as_they_were(before, {file.name: file.read_bytes() for file in trail.files()}
                             ) == []
    assert not list(path.parent.glob("*.tmp*")), "a temporary file is left"

    trail.record("app_start")

    assert trail.verify_integrity() == (True, -1)
    again, unknown = accounted(trail)
    assert again == tried + 2 if not unknown else again <= tried + 2


ENDINGS = [(way, at) for way, (_made, calls) in WAY.items() for at in range(len(calls))]


@pytest.mark.parametrize("way, at", ENDINGS, ids=[
    f"{way}, {at} {WAY[way][1][at][0]} {WAY[way][1][at][1]}" for way, at in ENDINGS])
def test_the_log_is_whole_whatever_call_on_a_record_s_way_the_app_ends_at(
        path, tmp_path, monkeypatch, way, at):
    made, calls = WAY[way]
    trail = made(path)
    before = {file.name: file.read_bytes() for file in trail.files()}
    tried = tried_so_far(trail)

    with monkeypatch.context() as patch:
        system = TheSystem(patch, (at, "ended"))
        with pytest.raises(Ended):
            trail.record("flash", {"case": way})
    assert system.calls == [(call, name) for call, name, _then in calls][:at + 1]
    again = AuditTrail(path, max_bytes=2000, kept_files=trail._kept_files)
    assert not full_with_a_place_empty(again)

    entry = again.record("app_start")

    assert not full_with_a_place_empty(again)
    assert kept_as_they_were(before, {file.name: file.read_bytes() for file in again.files()}
                             ) == []
    assert checks_from_each_file(again, tmp_path) == []
    said = [entry.details["mark"] for entry in again.entries
            if entry.action == audit_trail.UNWRITTEN]
    counted = again.not_written()
    assert len(said) == len(set(said)) and (counted is None or counted["mark"] not in said), (
        "a count said twice")
    now, unknown = accounted(again)
    assert not unknown and tried + 1 <= now <= tried + 2, "a count too small, or said twice"
    assert entry.entry_hash in [entry.entry_hash for entry in again.entries] or (
        again.full and counted is not None), "the record just written is in no file"
    assert not list(path.parent.glob("*.tmp*")), "a temporary file is left"


@pytest.mark.parametrize("moved_back", [0, 1, 2], ids=["before the first", "after one",
                                                        "after two"])
def test_a_run_that_ends_while_the_files_are_moved_back_leaves_them_whole(
        path, tmp_path, monkeypatch, moved_back):
    trail = at_its_size_with_two_older_files(path)
    before = {file.name: file.read_bytes() for file in trail.files()}
    real_write, real_replace, moves = AuditTrail._write, audit_trail.os.replace, []

    def full_disk(self, file, entry):
        if entry.action == audit_trail.CONTINUED:
            raise OSError(errno.ENOSPC, "There is not enough space on the disk")
        return real_write(self, file, entry)

    def replace(source, target):
        moves.append(Path(source).name)
        if len(moves) == 3 + moved_back + 1:    # the three moves, then the moves back
            raise Ended
        return real_replace(source, target)

    with monkeypatch.context() as ending:
        ending.setattr(AuditTrail, "_write", full_disk)
        ending.setattr(audit_trail.os, "replace", replace)
        with pytest.raises(Ended):
            trail.record("flash")
    again = AuditTrail(path, max_bytes=2000, kept_files=3)
    assert not full_with_a_place_empty(again)

    again.record("app_start")

    assert kept_as_they_were(before, {file.name: file.read_bytes() for file in again.files()}
                             ) == []
    assert checks_from_each_file(again, tmp_path) == []
    assert actions(again)[-2:] == [audit_trail.CONTINUED, "app_start"]
