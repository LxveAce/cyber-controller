"""The survey database opens: what it asks of SQLite, its file and its lock, schema 1, and the
verbs that make and change a drive. Everything lies in the test's own folder."""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from src.core.field import survey_schema, surveydb
from src.core.field.drive import DriveSession
from src.core.field.source import FileKind, SourceFile, SourceRef
from src.core.field.surveydb import SurveyReadOnly, SurveyUnavailable, open_survey
from src.security import file_lock, win_acl

ROOT = Path(__file__).resolve().parents[1]
IN_USE = "Another Cyber Controller is using this drive folder."
FOLDER_READ_ONLY = "The drive folder is read-only."
SLOW = "This drive folder cannot use fast saving. Pages may pause while a drive records."
NOT_PRIVATE = ("This drive folder could not be kept to your account. "
               "Other accounts on this computer may be able to read recordings.")
_run_icacls = win_acl._run_icacls
windows = pytest.mark.skipif(os.name != "nt", reason="Windows access lists")


@pytest.fixture(autouse=True)
def quick_protection(monkeypatch):
    # Making a folder owner-only starts a program each time.
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture
def folder(tmp_path):
    place = tmp_path / "drive"
    place.mkdir()
    return place


@pytest.fixture
def survey(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        yield store


def database(folder):
    return folder / "survey" / "survey.db"


def make(store, name="Harbour", **values):
    return store.create(**dict(dict(name=name, origin="live", sources=[
        SourceRef("host_wifi", "wlan0")], row_policy="representative"), **values))


def a_file(name="walk.csv", size=12):
    return SourceFile(
        name=name, kind=FileKind.WIGLE, sha256="ab" * 32, bytes=size, schema="WigleWifi-1.6",
        preamble={"brand": "test"}, imported_at=1700000000.0, origin="upload", host_label="",
        rows_ok=3, rows_bad=1, notes=("one line skipped",))


def raw(folder):
    connection = sqlite3.connect(database(folder), isolation_level=None)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


# What SQLite must be able to do.


def refusing(monkeypatch, test):
    class Refuses(sqlite3.Connection):
        def execute(self, sql, *args):
            if test(" ".join(sql.split())):
                raise sqlite3.OperationalError("near this: syntax error")
            return super().execute(sql, *args)

    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *args, **options: real(*args, factory=Refuses, **options))


def test_this_python_can_hold_the_schema():
    assert survey_schema.prove() == survey_schema.Proof(sqlite3.sqlite_version, ())


LIMITS = {
    "SQLite 3.24.0 or newer":
        lambda patch: patch.setattr(sqlite3, "sqlite_version_info", (3, 23, 1)),
    "thread support": lambda patch: patch.setattr(sqlite3, "threadsafety", 0),
    "upsert": lambda patch: refusing(patch, lambda sql: "ON CONFLICT" in sql),
    "partial index":
        lambda patch: refusing(patch, lambda sql: re.match("CREATE INDEX .* WHERE", sql)),
    "trigger": lambda patch: refusing(patch, lambda sql: sql.startswith("CREATE TRIGGER")),
    "table without a row id": lambda patch: refusing(patch, lambda sql: "WITHOUT ROWID" in sql),
}


@pytest.mark.parametrize("name", LIMITS)
def test_what_a_library_lacks_is_named_and_nothing_is_made(name, folder, monkeypatch):
    LIMITS[name](monkeypatch)

    assert survey_schema.prove().missing == (name,)
    with pytest.raises(SurveyUnavailable) as refused:
        open_survey(folder, app_version="2.1.0")

    assert refused.value.reason == "library"
    assert refused.value.say == str(refused.value) == (
        f"This build's database library ({sqlite3.sqlite_version}) cannot hold recordings. "
        f"Missing: {name}.")
    assert list(folder.iterdir()) == []


def test_two_missing_things_are_both_named(folder, monkeypatch):
    LIMITS["thread support"](monkeypatch)
    LIMITS["upsert"](monkeypatch)
    with pytest.raises(SurveyUnavailable, match=r"Missing: thread support, upsert\.$"):
        open_survey(folder, app_version="2.1.0")


def test_a_trigger_that_is_taken_and_does_nothing_is_missing(monkeypatch):
    class Deaf(sqlite3.Connection):
        def execute(self, sql, *args):
            if "event_is_never_changed" in sql:
                return super().execute("SELECT 1")
            return super().execute(sql, *args)

    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *args, **options: real(*args, factory=Deaf, **options))
    assert survey_schema.prove().missing == ("trigger",)


def test_a_library_that_cannot_open_a_scratch_database_is_reported(monkeypatch):
    def refuse(*_args, **_options):
        raise sqlite3.OperationalError("out of memory")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    assert survey_schema.prove().missing == ("SQLite 3.24.0 or newer",)


# The schema.

TABLES = {"meta", "stream", "session", "part", "head", "removal", "event", "candidate", "state",
          "damaged_line", "import_receipt"}
TRIGGERS = {"session_part_index_only_grows", "head_only_grows", "event_is_never_changed",
            "event_leaves_only_by_removal", "damaged_line_is_never_changed"}
PLACE = ["session", "cell", "layer", "lat", "lon", "my"]
CELL = ["cell", "layer", "session", "lat", "lon", "my"]
INDEXES = {
    "event_key": ["stream", "key", "at"],
    "event_part": ["session", "stream", "part", "ord"],
    "event_place": [*PLACE, "part"],
    "event_cell": [*CELL, "part"],
    "candidate_place": PLACE,
    "candidate_cell": CELL,
    "state_place": PLACE,
    "state_cell": CELL,
}


def test_a_first_open_makes_the_whole_schema(folder, survey):
    assert sorted(path.name for path in folder.iterdir()) == ["survey"]
    assert {"survey.db", "owner.lock"} <= {path.name for path in (folder / "survey").iterdir()}
    assert survey.folder == folder
    assert survey.opened == surveydb.Opened("wal", sqlite3.sqlite_version, "", True, ())
    with closing(raw(folder)) as db:
        assert db.execute("PRAGMA application_id").fetchone()[0].to_bytes(4) == b"CCSV"
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        made = {kind: {name for name, in db.execute(
            "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (kind,))}
            for kind in ("table", "index", "trigger")}
        assert made == {"table": TABLES, "index": set(INDEXES), "trigger": TRIGGERS}
        for name, columns in INDEXES.items():
            assert [row[2] for row in db.execute(f"PRAGMA index_info({name})")] == columns, name
            assert db.execute("SELECT partial FROM pragma_index_list(?) WHERE name = ?",
                              (name.split("_")[0], name)).fetchone() == (1,)


def test_every_connection_has_the_settings(survey):
    def settings(connection):
        return {name: connection.execute(f"PRAGMA {name}").fetchone()[0] for name in (
            "foreign_keys", "synchronous", "fullfsync", "secure_delete", "busy_timeout",
            "query_only", "journal_mode")}

    want = dict(foreign_keys=1, synchronous=2, fullfsync=1, secure_delete=1, busy_timeout=5000,
                query_only=0, journal_mode="wal")
    with survey._write() as connection:
        assert settings(connection) == want
    with survey._read() as connection:
        assert settings(connection) == {**want, "query_only": 1}
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM meta")


@pytest.fixture
def rows(survey, folder):
    """Two drives with a stream and a part each, and SQL of the test's own."""
    make(survey, "one")
    make(survey, "two")
    with closing(raw(folder)) as db:
        db.execute("INSERT INTO stream VALUES (1, 'observations', 'event')")
        for drive in (1, 2):
            db.execute("INSERT INTO head VALUES (?, 1, 5)", (drive,))
            for part in (1, 2):
                db.execute("INSERT INTO part (session, idx, kind, state, created_at, filename,"
                           " rows, bytes) VALUES (?, ?, 'cc_json', 'active', 0, 'p', 1, 1)",
                           (drive, part))
                db.execute("INSERT INTO event (session, stream, ord, part, body)"
                           " VALUES (?, 1, ?, ?, '{}')", (drive, part, part))
        yield db


def test_a_kept_row_is_never_changed(rows):
    with pytest.raises(sqlite3.IntegrityError, match="a kept row is never changed"):
        rows.execute("UPDATE event SET body = 'x' WHERE id = 1")
    rows.execute("INSERT INTO damaged_line VALUES (1, 1, 9, x'00', 1)")
    with pytest.raises(sqlite3.IntegrityError, match="a kept line is never changed"):
        rows.execute("UPDATE damaged_line SET raw = x'01'")


def test_a_kept_row_leaves_only_through_an_open_removal_of_its_drive_and_part(rows):
    def left():
        return rows.execute("SELECT session, part FROM event ORDER BY id").fetchall()

    def removal(drive, part, open):
        rows.execute("DELETE FROM removal")
        rows.execute("INSERT INTO removal (session, part, kind, at, open)"
                     " SELECT id, ?, 'removed', 0, ? FROM session WHERE n = ?", (part, open, drive))

    every = left()
    for drive, part, open in ((None, None, 0), (1, 1, 0), (1, 2, 1), (2, None, 1)):
        removal(drive, part, open)
        with pytest.raises(sqlite3.IntegrityError, match="only through a removal"):
            rows.execute("DELETE FROM event WHERE session = 1 AND part = 1")
    assert left() == every

    removal(1, 1, 1)
    rows.execute("DELETE FROM event WHERE session = 1 AND part = 1")
    removal(2, None, 1)
    rows.execute("DELETE FROM event WHERE session = 2")
    assert left() == [(1, 2)]


def test_numbers_that_were_given_never_fall(rows):
    rows.execute("UPDATE head SET last_ord = 6 WHERE session = 1")
    with pytest.raises(sqlite3.IntegrityError, match="a row number is never given twice"):
        rows.execute("UPDATE head SET last_ord = 5 WHERE session = 1")
    rows.execute("UPDATE session SET next_part = 3 WHERE n = 1")
    with pytest.raises(sqlite3.IntegrityError, match="a part index is never given twice"):
        rows.execute("UPDATE session SET next_part = 2 WHERE n = 1")


def test_a_state_row_has_a_body_or_points_at_a_kept_row(rows):
    def put(key, body, ref):
        rows.execute("INSERT INTO state (session, stream, key, pos, body, ref)"
                     " VALUES (1, 1, ?, ?, ?, ?)", (key, ord(key), body, ref))

    put("a", "{}", None)
    put("b", None, 1)
    for body, ref in (("{}", 1), (None, None)):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            put("c", body, ref)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        put("c", None, 999)


@pytest.mark.parametrize("table", ["event", "candidate", "state"])
def test_a_place_is_whole_or_absent(rows, table):
    rest = {"event": "ord", "candidate": "part, key, slot, rank, at", "state": "key, pos"}[table]
    values = {"event": "9", "candidate": "1, 'k', 0, 0, 0", "state": "'k', 1"}[table]
    whole = dict(lat=1.0, lon=2.0, my=0.5, cell=7)
    for lost in whole:
        place = {**whole, lost: None}
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            rows.execute(f"INSERT INTO {table} (session, stream, body, {rest}, lat, lon, my, cell)"
                         f" VALUES (1, 1, '{{}}', {values}, ?, ?, ?, ?)", tuple(place.values()))
    rows.execute(f"INSERT INTO {table} (session, stream, body, {rest}, lat, lon, my, cell)"
                 f" VALUES (1, 1, '{{}}', {values}, ?, ?, ?, ?)", tuple(whole.values()))


def test_a_removal_and_a_receipt_take_only_their_own_words(rows):
    rows.execute("INSERT INTO removal (session, kind, at, open) VALUES ('d', 'sent_back', 0, 0)")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        rows.execute("INSERT INTO removal (session, kind, at, open) VALUES ('d', 'lost', 0, 0)")
    receipt = "INSERT INTO import_receipt (session, folder, state, imported_at, files, revision)" \
              " VALUES (?, 'f', ?, 0, '[]', 4)"
    for state in ("admitted", "refused", "returned", "retired"):
        rows.execute(receipt, (state, state))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        rows.execute(receipt, ("other", "waiting"))


# What opening finds.


def write_database(path, *statements, journal="delete"):
    path.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute(f"PRAGMA journal_mode = {journal}")
        for statement in statements:
            db.execute(statement)


def not_a_database(path):
    path.parent.mkdir()
    path.write_bytes(b"a letter to somebody, kept under this name\n" * 40)


def another_program(path):
    write_database(path, "CREATE TABLE notes (words)", "PRAGMA application_id = 77")


def another_program_without_an_id(path):
    write_database(path, "CREATE TABLE notes (words)", journal="wal")


def another_program_cut_short(path):
    """The other program's last save is still in the log beside its file, where a connection that
    may write would bring it in."""
    path.parent.mkdir()
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode = wal")
        db.execute("CREATE TABLE notes (words)")
        kept = {name: path.with_name(name).read_bytes() for name in (path.name, "survey.db-wal")}
    for name, data in kept.items():
        path.with_name(name).write_bytes(data)


def newer(path):
    write_database(path, "CREATE TABLE meta (key)", "PRAGMA user_version = 2",
                   f"PRAGMA application_id = {survey_schema.APPLICATION_ID}")


def malformed(path):
    write_database(path, "CREATE TABLE meta (key)",
                   f"PRAGMA application_id = {survey_schema.APPLICATION_ID}")
    data = bytearray(path.read_bytes())
    data[100:108] = b"\xff" * 8   # the head of the page that lists the tables
    path.write_bytes(data)


@pytest.mark.parametrize(("build", "reason", "say"), [
    (not_a_database, "not_a_survey", "The file survey.db in the drive folder is not this app's "
                                     "database. It was not changed."),
    (another_program, "not_a_survey", "The file survey.db in the drive folder is not this app's "
                                      "database. It was not changed."),
    (another_program_without_an_id, "not_a_survey",
     "The file survey.db in the drive folder is not this app's database. It was not changed."),
    (another_program_cut_short, "not_a_survey",
     "The file survey.db in the drive folder is not this app's database. It was not changed."),
    (newer, "newer_schema", "This drive folder's database was made by a newer Cyber Controller. "
                            "Update the app to open it."),
    (malformed, "damaged", "The drive folder's database is damaged and was not opened. "
                           "It was not changed."),
])
def test_a_file_that_is_not_this_stores_is_left_as_it_is(folder, build, reason, say):
    build(database(folder))
    before = {path: path.read_bytes() for path in database(folder).parent.iterdir()}

    for _ in range(2):   # the first refusal gave the lock back
        with pytest.raises(SurveyUnavailable) as refused:
            open_survey(folder, app_version="2.1.0")
        assert (refused.value.reason, refused.value.say) == (reason, say)

    assert {path: path.read_bytes() for path in before} == before
    file_lock.release(file_lock.hold(folder / "survey" / "owner.lock"))


def test_a_missing_drive_folder_is_said_and_not_made(tmp_path):
    with pytest.raises(SurveyUnavailable) as refused:
        open_survey(tmp_path / "away" / "drive", app_version="2.1.0")
    assert (refused.value.reason, refused.value.say) == (
        "missing_folder", "Drive storage is unavailable.")
    assert list(tmp_path.iterdir()) == []


def test_an_empty_file_becomes_the_database(folder):
    database(folder).parent.mkdir()
    database(folder).touch()
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.session(make(store).id).name == "Harbour"


def test_a_folder_name_with_marks_an_address_would_read(tmp_path):
    folder = tmp_path / "my drive #2 50% é"
    folder.mkdir()
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        make(store)
    assert database(folder).is_file()


# One writer.


def reads_and_refuses(store, drive, sentence):
    assert store.opened.read_only == sentence
    assert store.session(drive.id) == drive
    assert store.sessions() == [drive]
    assert store.revision(drive.id) == 0
    for write in (lambda: make(store), lambda: store.rename(drive.id, "x"),
                  lambda: store.attach(drive.id, a_file()),
                  lambda: store.detach(drive.id, "walk.csv")):
        with pytest.raises(SurveyReadOnly) as refused:
            write()
        assert str(refused.value) == sentence
    assert store.sessions() == [drive]


CHILD = """
import json, sys
from pathlib import Path
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.security import win_acl
win_acl._run_icacls = lambda path, grant_spec: True
store = open_survey(Path(sys.argv[1]), app_version="2.1.0")
drives = store.sessions()
try:
    store.rename(drives[0].id, "taken")
    refused = ""
except SurveyReadOnly as exc:
    refused = str(exc)
print(json.dumps([store.opened.read_only, [d.name for d in drives], refused]))
store.close()
"""


def child(folder):
    done = subprocess.run([sys.executable, "-c", CHILD, str(folder)], cwd=ROOT, check=True,
                          capture_output=True, text=True, timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(done.stdout)


def test_a_second_store_reads_and_the_next_writes_once_the_first_is_closed(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as first:
        drive = make(first)
        with closing(open_survey(folder, app_version="2.1.0")) as second:
            reads_and_refuses(second, drive, IN_USE)
        assert child(folder) == [IN_USE, ["Harbour"], IN_USE]
        # A reader that came and went took neither the lock nor the file from the owner.
        assert first.rename(drive.id, "Pier").name == "Pier"

    assert child(folder) == ["", ["Pier"], ""]
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.read_only == ""
        assert store.sessions()[0].name == "taken"


def test_a_store_that_opened_before_the_database_was_made_reads_it_once_it_is(folder):
    (folder / "survey").mkdir()
    held = file_lock.hold(folder / "survey" / "owner.lock")
    try:
        second = open_survey(folder, app_version="2.1.0")
    finally:
        file_lock.release(held)
    with closing(second):
        assert second.opened.read_only == IN_USE
        assert second.sessions() == []
        with pytest.raises(FileNotFoundError, match="^unknown session$"):
            second.session("20260101-000000")
        assert not database(folder).exists()

        with closing(open_survey(folder, app_version="2.1.0")) as owner:
            drive = make(owner)
            assert second.sessions() == [drive]


def test_a_read_only_file_opens_for_reading(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
    database(folder).chmod(0o444)
    try:
        with closing(open_survey(folder, app_version="2.1.0")) as store:
            reads_and_refuses(store, drive, FOLDER_READ_ONLY)
    finally:
        database(folder).chmod(0o644)


@pytest.fixture
def closed_to_writing(monkeypatch):
    """Make a folder refuse new and changed files, as a drive mounted read-only does."""
    undo = []

    def close(place):
        if os.name == "nt":
            def refuse(path, grant_spec):
                raise win_acl.AclNotApplied("icacls refused to change the permissions")

            monkeypatch.setattr(win_acl, "_run_icacls", refuse)
            who = f"*{win_acl._current_user_sid()}"
            program = win_acl._icacls_program()
            quiet = dict(check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            subprocess.run([program, str(place), "/deny", f"{who}:(OI)(CI)(WD,AD,WEA,WA)"], **quiet)
            undo.append(lambda: subprocess.run([program, str(place), "/remove:d", who], **quiet))
        else:
            if os.geteuid() == 0:
                pytest.skip("root writes anywhere")
            place.chmod(0o500)
            undo.append(lambda: place.chmod(0o700))

    yield close
    for step in undo:
        step()


def test_a_folder_that_refuses_writes_opens_for_reading(folder, closed_to_writing):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
    assert [path.name for path in (folder / "survey").iterdir()
            if path.name not in ("survey.db", "owner.lock")] == []
    closed_to_writing(folder / "survey")

    with closing(open_survey(folder, app_version="2.1.0")) as store:
        reads_and_refuses(store, drive, FOLDER_READ_ONLY)
        assert SLOW not in store.opened.say


def test_a_save_left_beside_a_folder_that_refuses_writes_is_not_passed_over(
        folder, closed_to_writing):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        make(store)
        log = database(folder).with_name("survey.db-wal").read_bytes()
        kept = database(folder).read_bytes()
    database(folder).write_bytes(kept)
    database(folder).with_name("survey.db-wal").write_bytes(log)
    closed_to_writing(folder / "survey")

    try:
        store = open_survey(folder, app_version="2.1.0")
    except OSError:
        return
    # Where SQLite can read the log as it lies, the drive in it is there.
    with closing(store):
        assert [drive.name for drive in store.sessions()] == ["Harbour"]


def test_a_folder_that_never_had_a_database_and_refuses_writes_is_empty(folder, closed_to_writing):
    closed_to_writing(folder)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.read_only == FOLDER_READ_ONLY
        assert store.sessions() == []
        with pytest.raises(SurveyReadOnly):
            make(store)
    assert list(folder.iterdir()) == []


def test_a_full_disk_at_opening_is_not_called_read_only(folder, monkeypatch):
    def full(path):
        raise OSError(errno.ENOSPC, "No space left on device", str(path))

    monkeypatch.setattr(file_lock, "hold", full)
    with pytest.raises(OSError, match="No space left"):
        open_survey(folder, app_version="2.1.0")


# The verbs.


@pytest.fixture
def clock(monkeypatch):
    """The start time a new drive takes, held still until a test moves it."""
    now = [1766900000.25]
    monkeypatch.setattr(surveydb.time, "time", lambda: now[0])
    return now


def test_a_made_drive_is_what_its_own_json_says(survey, clock):
    drive = make(survey, name='Größe "7"', files=[a_file()], sources=[
        SourceRef("host_wifi", "wlan0"), SourceRef("host_ble", "hci0", via="usb", hops=1)])

    assert drive.id == time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock[0]))
    assert (drive.state, drive.started_at, drive.stopped_at, drive.app_version, drive.parts) == (
        "waiting", clock[0], None, "2.1.0", ())
    assert drive == DriveSession.from_json(json.loads(json.dumps(drive.to_json())))
    assert survey.session(drive.id) == drive
    assert survey.sessions() == [drive]
    assert survey.revision(drive.id) == 0


@pytest.mark.parametrize("wrong", [
    dict(origin="elsewhere"), dict(state="paused"), dict(row_policy="some"), dict(name="x" * 65)])
def test_a_drive_that_could_not_be_read_back_is_not_made(survey, wrong):
    with pytest.raises(ValueError):
        make(survey, **wrong)
    assert survey.sessions() == []


def test_an_id_is_never_given_twice(folder, survey, clock):
    first, second = make(survey), make(survey)
    assert second.id == f"{first.id}-1"

    (folder / "sessions" / f"{first.id}-2").mkdir(parents=True)
    with closing(raw(folder)) as db:
        db.execute("INSERT INTO removal (session, kind, at, open) VALUES (?, 'removed', 0, 0)",
                   (f"{first.id}-3",))
    assert make(survey).id == f"{first.id}-4"


def test_drives_are_listed_newest_first_without_an_unfinished_import(survey, clock):
    old = make(survey, "old")
    clock[0] += 60
    unfinished = make(survey, "unfinished", origin="import")
    finished = make(survey, "finished", origin="import", state="stopped")
    clock[0] += 60
    new = make(survey, "new")
    clock[0] -= 600
    earlier = make(survey, "earlier")

    assert survey.sessions() == [new, finished, old, earlier]
    assert survey.session(unfinished.id) == unfinished


def test_a_drive_of_a_source_this_app_does_not_know_does_not_hide_the_others(
        folder, survey, clock, caplog):
    kept = make(survey, "kept")
    clock[0] += 1
    other = make(survey, "other")
    with closing(raw(folder)) as db:
        db.execute("UPDATE session SET manifest = replace(manifest, 'host_wifi', 'later_radio')"
                   " WHERE id = ?", (other.id,))

    assert survey.sessions() == [kept]
    assert other.id in caplog.text
    with pytest.raises(ValueError):
        survey.session(other.id)


def test_each_change_raises_the_revision_by_one_and_is_kept(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive, other = make(store), make(store, "other")
        steps = [
            store.rename(drive.id, "Pier"),
            store.attach(drive.id, a_file("a.csv")),
            store.attach(drive.id, a_file("b.csv")),
            store.attach(drive.id, a_file("a.csv", size=99)),
            store.detach(drive.id, "b.csv"),
        ]
        assert [[(f.name, f.bytes) for f in step.files] for step in steps] == [
            [], [("a.csv", 12)], [("a.csv", 12), ("b.csv", 12)], [("a.csv", 99), ("b.csv", 12)],
            [("a.csv", 99)]]
        assert store.revision(drive.id) == len(steps)
        assert store.session(drive.id) == steps[-1]
        assert store.revision(other.id) == 0

    with closing(open_survey(folder, app_version="2.2.0")) as store:
        assert store.session(drive.id) == steps[-1]
        assert store.revision(drive.id) == len(steps)
        assert store.session(drive.id).app_version == "2.1.0"


def test_what_is_not_there_is_said_and_changes_nothing(survey):
    drive = make(survey)
    for ask in (survey.session, survey.revision, lambda id: survey.rename(id, "x"),
                lambda id: survey.attach(id, a_file()), lambda id: survey.detach(id, "a")):
        with pytest.raises(FileNotFoundError, match="^unknown session$"):
            ask("20200101-000000")
    with pytest.raises(FileNotFoundError, match="^unknown session file$"):
        survey.detach(drive.id, "walk.csv")
    with pytest.raises(ValueError):
        survey.rename(drive.id, "x" * 65)
    assert survey.session(drive.id) == drive
    assert survey.revision(drive.id) == 0


def on_a_thread(ask):
    answer = []
    thread = threading.Thread(target=lambda: answer.append(ask()))
    thread.start()
    thread.join(30)
    return answer[0]


def test_threads_read_side_by_side_and_leave_no_connection_behind(survey):
    drive = make(survey)
    seen = on_a_thread(lambda: (survey.session(drive.id), id(survey._mine.reader)))
    survey.session(drive.id)

    assert seen[0] == drive
    assert seen[1] != id(survey._mine.reader)
    for _ in range(20):
        assert on_a_thread(lambda: survey.revision(drive.id)) == 0
    assert list(survey._readers) == [survey._mine.reader]


def test_writers_on_many_threads_each_keep_their_change(survey):
    drive = make(survey)
    threads = [threading.Thread(target=survey.attach, args=(drive.id, a_file(f"{n}.csv")))
               for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert {file.name for file in survey.session(drive.id).files} == {f"{n}.csv" for n in range(8)}
    assert survey.revision(drive.id) == 8


def test_a_closed_store_answers_with_an_os_error_and_leaves_one_file(folder):
    store = open_survey(folder, app_version="2.1.0")
    drive = make(store)
    store.session(drive.id)
    store.close()
    store.close()

    for ask in (store.sessions, lambda: on_a_thread_raises(store.sessions),
                lambda: store.rename(drive.id, "x")):
        with pytest.raises(OSError):
            ask()
    assert {path.name for path in (folder / "survey").iterdir()} == {"survey.db", "owner.lock"}


def on_a_thread_raises(ask):
    def caught():
        try:
            return ask()
        except Exception as exc:
            return exc

    answer = on_a_thread(caught)
    if isinstance(answer, Exception):
        raise answer
    return answer


# Kept to this account.


@windows
def test_the_database_and_the_files_beside_it_are_for_this_account_alone(
        folder, tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", _run_icacls)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        make(store)
        assert store.opened.private is True
        assert store.opened.say == ()
        kept = folder / "survey"
        names = {"survey.db", "survey.db-wal", "survey.db-shm", "owner.lock"}
        assert {path.name for path in kept.iterdir()} == names
        for path in (kept, *kept.iterdir()):
            saved = tmp_path / "acl.txt"
            subprocess.run([win_acl._icacls_program(), str(path), "/save", str(saved)], check=True,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            who = re.findall(r"\(A;[^)]*;([^;)]+)\)", saved.read_text("utf-16-le"))
            assert set(who) == {win_acl._current_user_sid(), "SY"}, path.name


@pytest.mark.skipif(os.name == "nt", reason="mode bits")
def test_the_folder_of_the_database_has_an_owner_only_mode(folder):
    (folder / "survey").mkdir(mode=0o755)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.private is True
        assert (folder / "survey").stat().st_mode & 0o777 == 0o700


def test_a_folder_that_cannot_be_protected_still_opens_and_says_so(folder, monkeypatch):
    if os.name == "nt":
        def refuse(path, grant_spec):
            raise win_acl.AclNotApplied("icacls refused to change the permissions")

        monkeypatch.setattr(win_acl, "_run_icacls", refuse)
    else:
        (folder / "survey").mkdir(mode=0o755)
        monkeypatch.setattr(Path, "chmod", lambda self, mode: None)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.private is False
        assert store.opened.say == (NOT_PRIVATE,)
        assert store.opened.read_only == ""
        drive = make(store)
        assert store.sessions() == [drive]


# A folder without a write-ahead log, and a disk that refuses.


class WithoutWal(sqlite3.Connection):
    def execute(self, sql, *args):
        return super().execute(sql.replace("journal_mode = WAL", "journal_mode"), *args)


class RefusesWal(sqlite3.Connection):
    def execute(self, sql, *args):
        if sql == "PRAGMA journal_mode = WAL":
            raise sqlite3.OperationalError("disk I/O error")
        return super().execute(sql, *args)


def connect_with(monkeypatch, factory):
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *args, **options: real(*args, factory=factory, **options))


@pytest.mark.parametrize("factory", [WithoutWal, RefusesWal])
def test_a_folder_without_a_write_ahead_log_still_keeps_drives(folder, monkeypatch, factory):
    connect_with(monkeypatch, factory)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.journal == "rollback"
        assert store.opened.say == (SLOW,)
        drive = make(store)
        assert store.rename(drive.id, "Pier") == store.session(drive.id)


def test_a_save_cut_short_without_a_write_ahead_log_is_taken_back(folder, tmp_path, monkeypatch):
    connect_with(monkeypatch, WithoutWal)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
        with closing(raw(folder)) as db:
            # A small cache writes to the file before the commit, as a long save would.
            db.execute("PRAGMA cache_size = 1")
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE session SET name = 'half'")
            for n in range(400):
                db.execute("INSERT INTO meta VALUES (?, ?)", (str(n), "x" * 500))
            after = tmp_path / "after"
            shutil.copytree(folder / "survey", after / "survey",
                            ignore=shutil.ignore_patterns("owner.lock"))
            db.execute("ROLLBACK")
    assert (after / "survey" / "survey.db-journal").stat().st_size

    with closing(open_survey(after, app_version="2.1.0")) as store:
        assert store.sessions() == [drive]
        with store._read() as connection:
            assert connection.execute("SELECT count(*) FROM meta").fetchone() == (0,)


class Refusing:
    """The writing connection of a disk that takes nothing at one step."""

    def __init__(self, connection, step):
        self._connection, self._step = connection, step

    def execute(self, sql, *args):
        if sql.startswith(self._step):
            raise sqlite3.OperationalError("disk I/O error")
        return self._connection.execute(sql, *args)

    def close(self):
        self._connection.close()


@pytest.mark.parametrize("step", ["BEGIN", "UPDATE", "COMMIT"])
def test_a_disk_that_refuses_is_an_os_error_and_the_drive_is_as_it_was(survey, step):
    drive = make(survey)
    survey._writer = Refusing(survey._writer, step)

    with pytest.raises(OSError, match="disk I/O error") as refused:
        survey.rename(drive.id, "Pier")

    assert not isinstance(refused.value, FileNotFoundError)
    assert survey.session(drive.id) == drive
    assert survey.revision(drive.id) == 0
    # The next change starts afresh, as it must after a drive was pulled and put back.
    assert survey.rename(drive.id, "Pier").name == "Pier"
    assert survey.revision(drive.id) == 1


def test_a_reader_that_fails_is_an_os_error_and_the_next_question_starts_afresh(survey):
    drive = make(survey)
    survey.session(drive.id)
    survey._mine.reader.connection = Refusing(survey._mine.reader.connection, "SELECT")

    with pytest.raises(OSError, match="disk I/O error"):
        survey.session(drive.id)
    assert survey.session(drive.id) == drive
