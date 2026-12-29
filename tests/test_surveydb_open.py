"""The survey database opens: what it asks of SQLite, its file and its lock, schema 1, and the
verbs that make and change a drive. Everything lies in the test's own folder."""
from __future__ import annotations

import contextlib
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
from tests.support import win_rights

ROOT = Path(__file__).resolve().parents[1]
IN_USE = "Another Cyber Controller is using this drive folder."
FOLDER_READ_ONLY = "The drive folder is read-only."
NO_LOCK = "This drive folder cannot be locked, so it can only be read."
SLOW = "This drive folder cannot use fast saving. Pages may pause while a drive records."
NOT_PRIVATE = ("This drive folder could not be kept to your account. "
               "Other accounts on this computer may be able to read recordings.")
_run_icacls = win_acl._run_icacls
SYSTEM = "S-1-5-18"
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


@pytest.mark.parametrize("statement", survey_schema.STATEMENTS,
                         ids=lambda text: " ".join(text.split()[1:3]))
def test_a_library_that_refuses_any_one_statement_is_not_whole(statement, monkeypatch):
    refusing(monkeypatch, lambda sql: sql == " ".join(statement.split()))
    assert survey_schema.prove().missing


def test_a_library_that_cannot_open_a_scratch_database_is_reported(monkeypatch):
    def refuse(*_args, **_options):
        raise sqlite3.OperationalError("out of memory")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    assert survey_schema.prove().missing == ("SQLite 3.24.0 or newer",)


# The schema.

# Each table's columns, then each set of columns that no two rows share.
TABLES = {
    "meta": ("key value", ["key"]),
    "stream": ("n name shape", ["n", "name"]),
    "session": ("n id name origin state started_at stopped_at row_policy app_version manifest"
                " last_batch next_part revision saved_at", ["n", "id"]),
    "part": ("session idx kind state held held_counts created_at filename rows bytes sha256",
             ["session idx"]),
    "head": ("session stream last_ord", ["session stream"]),
    "removal": ("id session part kind rows at open files_left", ["id"]),
    "event": ("id session stream ord part at key layer lat lon my cell body heard",
              ["id", "session stream ord"]),
    "candidate": ("session stream part key slot rank at layer lat lon my cell body heard",
                  ["session stream part key slot"]),
    "state": ("session stream key pos at layer lat lon my cell body ref",
              ["session stream key", "session stream pos"]),
    "damaged_line": ("session stream ord raw ended", ["session stream ord"]),
    "import_receipt": ("session folder state imported_at checked_at files difference revision",
                       ["session"]),
}
TRIGGERS = {"session_part_index_only_grows", "head_only_grows",
            "removal_is_never_changed", "removal_is_never_deleted", "removal_is_never_replaced",
            "event_is_never_changed", "event_is_never_replaced", "event_leaves_only_by_removal",
            "damaged_line_is_never_changed", "damaged_line_is_never_replaced"}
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
    "state_ref": ["ref"],
}
# The column whose rows alone an index holds.
HOLDS = {"event_key": "key", "event_part": "part", "state_ref": "ref"}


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
        assert made == {"table": set(TABLES), "index": set(INDEXES), "trigger": TRIGGERS}
        for name, columns in INDEXES.items():
            assert [row[2] for row in db.execute(f"PRAGMA index_info({name})")] == columns, name
            assert db.execute("SELECT partial FROM pragma_index_list(?) WHERE name = ?",
                              (name.split("_")[0], name)).fetchone() == (1,)


@pytest.mark.parametrize("table", TABLES)
def test_a_table_has_its_columns_and_its_keys(folder, survey, table):
    columns, keys = TABLES[table]
    with closing(raw(folder)) as db:
        info = db.execute(f"PRAGMA table_info({table})").fetchall()
        assert [row[1] for row in info] == columns.split()
        found = {" ".join(row[1] for row in sorted(info, key=lambda row: row[5]) if row[5])}
        for _, index, unique, *_ in db.execute(f"PRAGMA index_list({table})"):
            if unique:
                found.add(" ".join(row[2] for row in db.execute(f"PRAGMA index_info({index})")))
        assert found == set(keys)


@pytest.mark.parametrize("name", INDEXES)
def test_an_index_answers_for_the_rows_that_have_its_value(folder, survey, name):
    table, column = name.split("_")[0], HOLDS.get(name, "cell")
    with closing(raw(folder)) as db:
        # SQLite refuses the query where the index does not hold every row asked for.
        db.execute(f"SELECT 1 FROM {table} INDEXED BY {name} WHERE {column} IS NOT NULL")
        with pytest.raises(sqlite3.OperationalError, match="no query solution"):
            db.execute(f"SELECT 1 FROM {table} INDEXED BY {name}")


def test_a_deleted_row_is_looked_up_among_the_latest_rows_and_not_searched_for(folder, survey):
    with closing(raw(folder)) as db:
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN DELETE FROM event WHERE id = 1")]
    asked = [step for step in plan if re.search(r"\bstate\b", step)]
    assert asked and all("state_ref" in step and "SCAN" not in step for step in asked), plan


def test_a_write_holds_the_file_before_its_first_statement(folder, survey):
    with closing(raw(folder)) as other:
        other.execute("PRAGMA busy_timeout = 0")
        with survey._write():
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")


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


def replaced(rows, table, key, column):
    """The row that key names, put again with INSERT OR REPLACE and another value in a column."""
    names = [row[1] for row in rows.execute(f"PRAGMA table_info({table})")]
    row = dict(zip(names, rows.execute(f"SELECT * FROM {table} WHERE {key}").fetchone(),
                   strict=True))
    row.update(column)
    return (f"INSERT OR REPLACE INTO {table} VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()))


def test_a_kept_row_is_never_replaced(rows):
    rows.execute("INSERT INTO damaged_line VALUES (1, 1, 9, x'00', 1)")
    # With a removal open as well: that lets rows go, and lets none be put in their place.
    for open in (0, 1):
        rows.execute("INSERT INTO removal (session, kind, at, open)"
                     " SELECT id, 'removed', 0, ? FROM session WHERE n = 1", (open,))
        for table, key, column in (
                ("event", "id = 1", dict(body="x")),
                ("event", "id = 1", dict(body="x", id=None)),
                ("event", "id = 1", dict(body="x", ord=77)),
                ("damaged_line", "ord = 9", dict(raw=b"x"))):
            before = rows.execute(f"SELECT * FROM {table}").fetchall()
            with pytest.raises(sqlite3.IntegrityError, match="is never replaced"):
                rows.execute(*replaced(rows, table, key, column))
            assert rows.execute(f"SELECT * FROM {table}").fetchall() == before


def test_a_removal_is_kept_as_it_was_made(rows):
    rows.execute("INSERT INTO removal (session, part, kind, at, open)"
                 " VALUES ('one', 1, 'removed', 5, 1)")
    kept = rows.execute("SELECT * FROM removal").fetchall()
    for column, value in dict(id=9, session="two", part=2, kind="sent_back", at=6).items():
        with pytest.raises(sqlite3.IntegrityError, match="a removal is kept as it was made"):
            rows.execute(f"UPDATE removal SET {column} = ?", (value,))
    with pytest.raises(sqlite3.IntegrityError, match="a removal is kept as it was made"):
        rows.execute("DELETE FROM removal")
    with pytest.raises(sqlite3.IntegrityError, match="a removal is kept as it was made"):
        rows.execute(*replaced(rows, "removal", "id = 1", dict(session="two")))
    assert rows.execute("SELECT * FROM removal").fetchall() == kept

    rows.execute("UPDATE removal SET open = 0, rows = 3, files_left = '[\"a\"]'")
    assert rows.execute("SELECT open, rows, files_left FROM removal").fetchall() == [
        (0, 3, '["a"]')]


def test_a_kept_row_leaves_only_through_an_open_removal_of_its_drive_and_part(rows):
    def left():
        return rows.execute("SELECT session, part FROM event ORDER BY id").fetchall()

    def removal(drive, part, open):
        rows.execute("UPDATE removal SET open = 0")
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
    for last in (6, 6):   # a save that adds no row gives the number it found
        rows.execute("UPDATE head SET last_ord = ? WHERE session = 1", (last,))
    with pytest.raises(sqlite3.IntegrityError, match="a row number is never given twice"):
        rows.execute("UPDATE head SET last_ord = 5 WHERE session = 1")
    for part in (3, 3):
        rows.execute("UPDATE session SET next_part = ? WHERE n = 1", (part,))
    with pytest.raises(sqlite3.IntegrityError, match="a part index is never given twice"):
        rows.execute("UPDATE session SET next_part = 2 WHERE n = 1")


# For each table that takes upserts, a row as a later save would write it: the counters it does not
# know are left out or start low. Then the question that shows what the row holds after it.
UPSERTS = {
    "INSERT INTO meta VALUES ('k', 'new') ON CONFLICT (key) DO UPDATE SET value = excluded.value":
        ("SELECT value FROM meta", ("new",)),
    "INSERT INTO stream VALUES (1, 'observations', 'state')"
    " ON CONFLICT (name) DO UPDATE SET shape = excluded.shape":
        ("SELECT n, shape FROM stream", (1, "state")),
    "INSERT INTO session (id, name, origin, state, started_at, row_policy, app_version, manifest)"
    " SELECT id, 'new', origin, 'stopped', started_at, row_policy, app_version, manifest"
    " FROM session WHERE n = 1"
    " ON CONFLICT (id) DO UPDATE SET name = excluded.name, state = excluded.state":
        ("SELECT name, state, next_part, revision, saved_at, last_batch FROM session WHERE n = 1",
         ("new", "stopped", 9, 9, 9.0, "token")),
    "INSERT INTO session (n, id, name, origin, state, started_at, row_policy, app_version,"
    " manifest, next_part) SELECT n, id, name, origin, state, started_at, row_policy, app_version,"
    " manifest, 1 FROM session WHERE n = 1"
    " ON CONFLICT (n) DO UPDATE SET next_part = next_part + excluded.next_part":
        ("SELECT next_part FROM session WHERE n = 1", (10,)),
    "INSERT INTO head VALUES (1, 1, 12)"
    " ON CONFLICT (session, stream) DO UPDATE SET last_ord = excluded.last_ord":
        ("SELECT last_ord FROM head WHERE session = 1", (12,)),
    "INSERT INTO head VALUES (1, 1, 1)"
    " ON CONFLICT (session, stream) DO UPDATE SET last_ord = last_ord + excluded.last_ord":
        ("SELECT last_ord FROM head WHERE session = 1", (10,)),
    "INSERT INTO head VALUES (1, 1, 0) ON CONFLICT DO NOTHING":
        ("SELECT last_ord FROM head WHERE session = 1", (9,)),
    "INSERT INTO part (session, idx, kind, state, created_at, filename, rows, bytes)"
    " VALUES (1, 1, 'cc_json', 'complete', 0, 'p', 2, 2)"
    " ON CONFLICT (session, idx) DO UPDATE SET state = excluded.state, rows = excluded.rows":
        ("SELECT state, rows, held FROM part WHERE session = 1 AND idx = 1", ("complete", 2, 1)),
    "INSERT INTO candidate (session, stream, part, key, slot, rank, at, body)"
    " VALUES (1, 1, 1, 'k', 0, 1, 1, 'new') ON CONFLICT (session, stream, part, key, slot)"
    " DO UPDATE SET body = excluded.body, rank = max(rank, excluded.rank)":
        ("SELECT body, rank FROM candidate", ("new", 9)),
    "INSERT INTO state (session, stream, key, pos, body) VALUES (1, 1, 'k', 1, 'new')"
    " ON CONFLICT (session, stream, key) DO UPDATE SET body = excluded.body":
        ("SELECT body, pos FROM state", ("new", 9)),
    "INSERT INTO import_receipt (session, folder, state, imported_at, files)"
    " VALUES ('old', 'f', 'returned', 0, '[]')"
    " ON CONFLICT (session) DO UPDATE SET state = excluded.state":
        ("SELECT state, revision FROM import_receipt", ("returned", 9)),
}


@pytest.mark.parametrize("write", UPSERTS, ids=lambda text: " ".join(text.split()[2:4]))
def test_a_row_is_upserted_after_every_counter_has_advanced(rows, write):
    for advance in (
            "UPDATE session SET next_part = 9, revision = 9, saved_at = 9, last_batch = 'token'",
            "UPDATE head SET last_ord = 9",
            "UPDATE part SET rows = 9, bytes = 9, held = 1",
            "INSERT INTO meta VALUES ('k', 'old')",
            "INSERT INTO candidate (session, stream, part, key, slot, rank, at, body)"
            " VALUES (1, 1, 1, 'k', 0, 9, 9, 'old')",
            "INSERT INTO state (session, stream, key, pos, body) VALUES (1, 1, 'k', 9, 'old')",
            "INSERT INTO import_receipt VALUES ('old', 'f', 'admitted', 0, 0, '[]', NULL, 9)"):
        rows.execute(advance)

    rows.execute(write)

    ask, answer = UPSERTS[write]
    assert rows.execute(ask).fetchall() == [answer]


def test_an_upsert_cannot_take_a_given_number_back(rows):
    rows.execute("UPDATE head SET last_ord = 9")
    rows.execute("UPDATE session SET next_part = 9")
    with pytest.raises(sqlite3.IntegrityError, match="a row number is never given twice"):
        rows.execute("INSERT INTO head VALUES (1, 1, 5)"
                     " ON CONFLICT (session, stream) DO UPDATE SET last_ord = excluded.last_ord")
    with pytest.raises(sqlite3.IntegrityError, match="a part index is never given twice"):
        rows.execute("INSERT INTO session (id, name, origin, state, started_at, row_policy,"
                     " app_version, manifest) SELECT id, '', '', '', 0, '', '', '{}' FROM session"
                     " WHERE n = 1 ON CONFLICT (id) DO UPDATE SET next_part = excluded.next_part")


def test_a_second_row_under_a_kept_number_is_refused_aloud_and_not_passed_over(rows):
    for words in ("INSERT OR IGNORE INTO event", "INSERT INTO event"):
        with pytest.raises(sqlite3.IntegrityError, match="a kept row is never replaced"):
            rows.execute(f"{words} (session, stream, ord, body) VALUES (1, 1, 1, 'other')")
    rows.execute("INSERT INTO event (session, stream, ord, body) VALUES (1, 1, 3, 'next')")
    rows.execute("INSERT INTO damaged_line VALUES (1, 1, 1, x'00', 1)")
    rows.execute("INSERT INTO damaged_line VALUES (1, 1, 2, x'00', 1)")
    for _ in range(2):
        rows.execute("INSERT INTO removal (session, kind, at, open) VALUES ('d', 'removed', 0, 0)")
    assert rows.execute("SELECT count(*) FROM removal").fetchone() == (2,)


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


def left_half_saved(path, *statements):
    """A database without a write-ahead log whose program stopped in the middle of a save, as the
    files lie then. The first writer to ask it anything takes that save back."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("CREATE TABLE notes (words)")
        for statement in statements:
            db.execute(statement)
        db.execute("PRAGMA cache_size = 1")   # so the save reaches the file before its commit
        db.execute("BEGIN IMMEDIATE")
        db.executemany("INSERT INTO notes VALUES (?)", [("x" * 500,)] * 400)
        names = (path.name, "survey.db-journal")
        kept = {name: path.with_name(name).read_bytes() for name in names}
        db.execute("ROLLBACK")
    for name, data in kept.items():
        path.with_name(name).write_bytes(data)
    assert all(kept.values())


def another_program_half_saved(path):
    left_half_saved(path, "PRAGMA application_id = 77")


def another_program_half_saved_without_an_id(path):
    left_half_saved(path)


def newer_half_saved(path):
    left_half_saved(path, "PRAGMA user_version = 2",
                    f"PRAGMA application_id = {survey_schema.APPLICATION_ID}")


def newer_without_a_table(path):
    write_database(path, "PRAGMA user_version = 2",
                   f"PRAGMA application_id = {survey_schema.APPLICATION_ID}")


def another_program_without_a_table(path):
    write_database(path, "PRAGMA application_id = 77")


def another_version_without_a_table(path):
    write_database(path, "PRAGMA user_version = 2")


def newer(path):
    write_database(path, "CREATE TABLE meta (key)", "PRAGMA user_version = 2",
                   f"PRAGMA application_id = {survey_schema.APPLICATION_ID}")


def malformed(path):
    write_database(path, "CREATE TABLE meta (key)",
                   f"PRAGMA application_id = {survey_schema.APPLICATION_ID}")
    data = bytearray(path.read_bytes())
    data[100:108] = b"\xff" * 8   # the head of the page that lists the tables
    path.write_bytes(data)


REFUSED = {
    "not_a_survey": "The file survey.db in the drive folder is not this app's database. "
                    "It was not changed.",
    "newer_schema": "This drive folder's database was made by a newer Cyber Controller. "
                    "Update the app to open it.",
    "damaged": "The drive folder's database is damaged and was not opened. It was not changed.",
}


@pytest.mark.parametrize(("build", "reason"), [
    (not_a_database, "not_a_survey"),
    (another_program, "not_a_survey"),
    (another_program_without_an_id, "not_a_survey"),
    (another_program_cut_short, "not_a_survey"),
    (another_program_half_saved, "not_a_survey"),
    (another_program_half_saved_without_an_id, "not_a_survey"),
    (another_program_without_a_table, "not_a_survey"),
    (another_version_without_a_table, "not_a_survey"),
    (newer, "newer_schema"),
    (newer_half_saved, "newer_schema"),
    (newer_without_a_table, "newer_schema"),
    (malformed, "damaged"),
])
def test_a_file_that_is_not_this_stores_is_left_as_it_is(folder, build, reason):
    say = REFUSED[reason]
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


def test_a_drive_folder_that_goes_away_while_it_opens_is_not_made_again(folder, monkeypatch):
    real = file_lock.hold

    def pulled(path):
        folder.rename(folder.with_name("detached"))
        return real(path)

    monkeypatch.setattr(file_lock, "hold", pulled)
    with pytest.raises(SurveyUnavailable) as refused:
        open_survey(folder, app_version="2.1.0")
    assert refused.value.reason == "missing_folder"
    assert not folder.exists()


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


@pytest.mark.parametrize("number", [errno.ENOLCK, errno.EINVAL, errno.ENOSYS])
def test_a_folder_without_file_locks_opens_for_reading_and_says_that(folder, monkeypatch, number):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)

    def none(fh, *, wait):
        raise OSError(number, "no locks here")

    monkeypatch.setattr(file_lock, "_lock", none)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        reads_and_refuses(store, drive, NO_LOCK)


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
        with second._read() as connection:
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                connection.execute("INSERT INTO meta VALUES ('a', 'b')")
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
    undo = contextlib.ExitStack()

    def close(place):
        if os.name == "nt":
            def refuse(path, grant_spec):
                raise win_acl.AclNotApplied("icacls refused to change the permissions")

            monkeypatch.setattr(win_acl, "_run_icacls", refuse)
            who = f"*{win_acl._current_user_sid()}"
            program = win_acl._icacls_program()
            quiet = dict(check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            undo.enter_context(win_rights.privilege(win_rights.RESTORE, on=False))
            subprocess.run([program, str(place), "/deny", f"{who}:(OI)(CI)(WD,AD,WEA,WA)"], **quiet)
            undo.callback(subprocess.run, [program, str(place), "/remove:d", who], **quiet)
        else:
            if os.geteuid() == 0:
                pytest.skip("root writes anywhere")
            place.chmod(0o500)
            undo.callback(place.chmod, 0o700)
        with pytest.raises(PermissionError):
            (place / "refused").mkdir()

    with undo:
        yield close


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


def test_a_drive_lists_one_file_for_a_name(survey):
    with pytest.raises(ValueError, match="same name"):
        make(survey, files=[a_file(size=1), a_file("other.csv"), a_file(size=2)])
    assert survey.sessions() == []


def test_a_name_listed_twice_is_settled_only_by_a_change_to_that_name(folder, survey):
    drive = make(survey, files=[a_file("a.csv", 1), a_file("b.csv", 2), a_file("c.csv", 3)])
    data = [a_file("a.csv", 1), a_file("b.csv", 2), a_file("a.csv", 4), a_file("c.csv", 3)]

    def listed_twice():
        with closing(raw(folder)) as db:
            manifest = json.loads(db.execute("SELECT manifest FROM session").fetchone()[0])
            manifest["files"] = [file.to_json() for file in data]
            db.execute("UPDATE session SET manifest = ?", (json.dumps(manifest),))

    a, b, second, c = data
    new = a_file("new.csv", 5)
    for change, files in (
            (lambda: survey.rename(drive.id, "Pier"), (a, b, second, c)),
            (lambda: survey.attach(drive.id, new), (a, b, second, c, new)),
            (lambda: survey.attach(drive.id, a_file("b.csv", 6)),
             (a, a_file("b.csv", 6), second, c)),
            (lambda: survey.detach(drive.id, "c.csv"), (a, b, second)),
            (lambda: survey.attach(drive.id, a_file("a.csv", 7)), (a_file("a.csv", 7), b, c)),
            (lambda: survey.detach(drive.id, "a.csv"), (b, c))):
        listed_twice()
        assert survey.session(drive.id).files == tuple(data)
        assert change().files == files
        assert survey.session(drive.id).files == files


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


@pytest.mark.parametrize("manifest", [
    "null", "[]", "7", '"text"', "", "{", "{}", "[" * 100_000 + "]" * 100_000],
    ids=lambda text: text[:6] or "empty")
def test_a_drive_whose_manifest_is_not_one_does_not_hide_the_others(
        folder, survey, clock, manifest):
    kept = make(survey, "kept")
    clock[0] += 1
    other = make(survey, "other")
    with closing(raw(folder)) as db:
        db.execute("UPDATE session SET manifest = ? WHERE id = ?", (manifest, other.id))

    assert survey.sessions() == [kept]
    for ask in (survey.session, lambda id: survey.rename(id, "x")):
        with pytest.raises(ValueError):
            ask(other.id)


def test_each_change_raises_the_revision_by_one_and_is_kept(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive, other = make(store, state="stopped"), make(store, "other", state="stopped")
        steps = [
            store.rename(drive.id, "Pier"),
            store.attach(drive.id, a_file("a.csv")),
            store.attach(drive.id, a_file("b.csv")),
            store.attach(drive.id, a_file("a.csv", size=99)),
            store.detach(drive.id, "b.csv"),
        ]
        a, b, again = a_file("a.csv"), a_file("b.csv"), a_file("a.csv", size=99)
        assert [step.files for step in steps] == [(), (a,), (a, b), (again, b), (again,)]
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
            who = win_rights.allowed(win_rights.access_list(path, saved))
            assert who == {win_acl._current_user_sid(), SYSTEM}, path.name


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
        drive = make(store, state="stopped")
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
