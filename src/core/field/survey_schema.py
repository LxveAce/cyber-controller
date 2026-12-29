"""Schema 1 of the survey database, and the proof that this build's SQLite can hold it.

A time is seconds since the epoch. ``cell`` interleaves the bits of latitude and longitude, so a
box on the map is a few ranges of an index, and ``my`` is the Web Mercator fraction of the
latitude, so a screen cell needs no math function. R*Tree, the JSON and math functions, STRICT
tables, RETURNING and generated columns are not used: a build may lack any of them.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

SCHEMA = 1
APPLICATION_ID = 1128485718  # the bytes "CCSV"
SQLITE_FLOOR = (3, 24, 0)

STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    ) WITHOUT ROWID
    """,
    # One row per declared stream or table, added when a declaration is first seen, so a new
    # source changes no table.
    """
    CREATE TABLE stream (
        n     INTEGER PRIMARY KEY,
        name  TEXT NOT NULL UNIQUE,
        shape TEXT NOT NULL CHECK (shape IN ('event', 'state'))
    )
    """,
    # `manifest` is a JSON object with the keys sources, counts, files and warnings, as
    # DriveSession.to_json gives them. `last_batch` is the token of the last flush kept, so a
    # batch sent twice is written once. `saved_at` is empty until rows are first saved.
    """
    CREATE TABLE session (
        n           INTEGER PRIMARY KEY AUTOINCREMENT,
        id          TEXT NOT NULL UNIQUE,
        name        TEXT NOT NULL,
        origin      TEXT NOT NULL,
        state       TEXT NOT NULL,
        started_at  REAL NOT NULL,
        stopped_at  REAL,
        row_policy  TEXT NOT NULL,
        app_version TEXT NOT NULL,
        manifest    TEXT NOT NULL,
        last_batch  TEXT,
        next_part   INTEGER NOT NULL DEFAULT 1,
        revision    INTEGER NOT NULL DEFAULT 0,
        saved_at    REAL
    )
    """,
    """
    CREATE TRIGGER session_part_index_only_grows
    BEFORE UPDATE OF next_part ON session
    WHEN NEW.next_part < OLD.next_part
    BEGIN
        SELECT RAISE(ABORT, 'a part index is never given twice');
    END
    """,
    # INSERT OR REPLACE takes the old row away without asking an update or a delete trigger, so
    # each rule about a kept row has a trigger on the insert beside it.
    """
    CREATE TRIGGER session_part_index_is_never_replaced
    BEFORE INSERT ON session
    WHEN EXISTS (SELECT 1 FROM session s
                 WHERE (s.id = NEW.id OR s.n = NEW.n) AND s.next_part > NEW.next_part)
    BEGIN
        SELECT RAISE(ABORT, 'a part index is never given twice');
    END
    """,
    # `held_counts` is what holding the part took out of the drive's counts, so that release
    # puts back exactly that.
    """
    CREATE TABLE part (
        session     INTEGER NOT NULL REFERENCES session (n),
        idx         INTEGER NOT NULL CHECK (idx > 0),
        kind        TEXT NOT NULL,
        state       TEXT NOT NULL CHECK (state IN ('active', 'complete', 'incomplete')),
        held        INTEGER NOT NULL DEFAULT 0 CHECK (held IN (0, 1)),
        held_counts TEXT,
        created_at  REAL NOT NULL,
        filename    TEXT NOT NULL,
        rows        INTEGER NOT NULL,
        bytes       INTEGER NOT NULL,
        sha256      TEXT,
        PRIMARY KEY (session, idx)
    ) WITHOUT ROWID
    """,
    # The last row number given in each stream of a drive. It never falls, so a cursor a page
    # holds stays good after a removal.
    """
    CREATE TABLE head (
        session  INTEGER NOT NULL REFERENCES session (n),
        stream   INTEGER NOT NULL REFERENCES stream (n),
        last_ord INTEGER NOT NULL,
        PRIMARY KEY (session, stream)
    ) WITHOUT ROWID
    """,
    """
    CREATE TRIGGER head_only_grows
    BEFORE UPDATE OF last_ord ON head
    WHEN NEW.last_ord < OLD.last_ord
    BEGIN
        SELECT RAISE(ABORT, 'a row number is never given twice');
    END
    """,
    """
    CREATE TRIGGER head_is_never_replaced
    BEFORE INSERT ON head
    WHEN EXISTS (SELECT 1 FROM head h
                 WHERE h.session = NEW.session AND h.stream = NEW.stream
                   AND h.last_ord > NEW.last_ord)
    BEGIN
        SELECT RAISE(ABORT, 'a row number is never given twice');
    END
    """,
    # Kept for good, with nothing of what was removed. `session` is text because the drive's own
    # row may be gone. `part` is empty where the whole drive went. `open` is 1 only inside the
    # removing transaction. `files_left` lists files still to delete after the commit, so a
    # removal cut short can be finished.
    """
    CREATE TABLE removal (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        session    TEXT NOT NULL,
        part       INTEGER,
        kind       TEXT NOT NULL CHECK (kind IN ('removed', 'sent_back')),
        rows       INTEGER NOT NULL DEFAULT 0,
        at         REAL NOT NULL,
        open       INTEGER NOT NULL CHECK (open IN (0, 1)),
        files_left TEXT NOT NULL DEFAULT '[]'
    )
    """,
    """
    CREATE TRIGGER removal_is_never_changed
    BEFORE UPDATE OF id, session, part, kind, at ON removal
    BEGIN
        SELECT RAISE(ABORT, 'a removal is kept as it was made');
    END
    """,
    """
    CREATE TRIGGER removal_is_never_deleted
    BEFORE DELETE ON removal
    BEGIN
        SELECT RAISE(ABORT, 'a removal is kept as it was made');
    END
    """,
    """
    CREATE TRIGGER removal_is_never_replaced
    BEFORE INSERT ON removal
    WHEN EXISTS (SELECT 1 FROM removal WHERE id = NEW.id)
    BEGIN
        SELECT RAISE(ABORT, 'a removal is kept as it was made');
    END
    """,
    # Evidence. `body` is the line as it is kept, without its newline, and `heard` the sample's
    # own name and label where the line carries later ones. The columns from `at` to `cell`
    # repeat what the body says, so that a read is keyed.
    """
    CREATE TABLE event (
        id      INTEGER PRIMARY KEY,
        session INTEGER NOT NULL REFERENCES session (n),
        stream  INTEGER NOT NULL REFERENCES stream (n),
        ord     INTEGER NOT NULL CHECK (ord > 0),
        part    INTEGER,
        at      REAL,
        key     TEXT,
        layer   TEXT,
        lat     REAL,
        lon     REAL,
        my      REAL,
        cell    INTEGER,
        body    TEXT NOT NULL,
        heard   TEXT,
        UNIQUE (session, stream, ord),
        FOREIGN KEY (session, part) REFERENCES part (session, idx),
        CHECK ((lat IS NULL) = (lon IS NULL) AND (lat IS NULL) = (my IS NULL)
               AND (lat IS NULL) = (cell IS NULL))
    )
    """,
    "CREATE INDEX event_key ON event (stream, key, at) WHERE key IS NOT NULL",
    "CREATE INDEX event_part ON event (session, stream, part, ord) WHERE part IS NOT NULL",
    # The map asks for one drive or for every drive, and an index that begins with the drive
    # cannot seek by cell across them.
    """
    CREATE INDEX event_place ON event (session, cell, layer, lat, lon, my, part)
    WHERE cell IS NOT NULL
    """,
    """
    CREATE INDEX event_cell ON event (cell, layer, session, lat, lon, my, part)
    WHERE cell IS NOT NULL
    """,
    """
    CREATE TRIGGER event_is_never_changed
    BEFORE UPDATE ON event
    BEGIN
        SELECT RAISE(ABORT, 'a kept row is never changed');
    END
    """,
    """
    CREATE TRIGGER event_is_never_replaced
    BEFORE INSERT ON event
    WHEN EXISTS (SELECT 1 FROM event WHERE id = NEW.id)
      OR EXISTS (SELECT 1 FROM event
                 WHERE session = NEW.session AND stream = NEW.stream AND ord = NEW.ord)
    BEGIN
        SELECT RAISE(ABORT, 'a kept row is never replaced');
    END
    """,
    """
    CREATE TRIGGER event_leaves_only_by_removal
    BEFORE DELETE ON event
    WHEN NOT EXISTS (
        SELECT 1
        FROM removal r
        JOIN session s ON s.id = r.session
        WHERE r.open = 1
          AND s.n = OLD.session
          AND (r.part IS NULL OR r.part = OLD.part)
    )
    BEGIN
        SELECT RAISE(ABORT, 'a kept row leaves only through a removal');
    END
    """,
    # The sightings an open part would keep if it closed now: at most two for a device, which is
    # what the row policy keeps. `rank` is the order of arrival and settles equal times.
    """
    CREATE TABLE candidate (
        session INTEGER NOT NULL,
        stream  INTEGER NOT NULL REFERENCES stream (n),
        part    INTEGER NOT NULL,
        key     TEXT NOT NULL,
        slot    INTEGER NOT NULL CHECK (slot IN (0, 1)),
        rank    INTEGER NOT NULL,
        at      REAL NOT NULL,
        layer   TEXT,
        lat     REAL,
        lon     REAL,
        my      REAL,
        cell    INTEGER,
        body    TEXT NOT NULL,
        heard   TEXT,
        PRIMARY KEY (session, stream, part, key, slot),
        FOREIGN KEY (session, part) REFERENCES part (session, idx),
        CHECK ((lat IS NULL) = (lon IS NULL) AND (lat IS NULL) = (my IS NULL)
               AND (lat IS NULL) = (cell IS NULL))
    ) WITHOUT ROWID
    """,
    """
    CREATE INDEX candidate_place ON candidate (session, cell, layer, lat, lon, my)
    WHERE cell IS NOT NULL
    """,
    """
    CREATE INDEX candidate_cell ON candidate (cell, layer, session, lat, lon, my)
    WHERE cell IS NOT NULL
    """,
    # The latest row per key. An alert's latest row is already in `event`, so it is pointed at
    # and not kept twice. `pos` is the order in which keys first appeared.
    """
    CREATE TABLE state (
        session INTEGER NOT NULL REFERENCES session (n),
        stream  INTEGER NOT NULL REFERENCES stream (n),
        key     TEXT NOT NULL,
        pos     INTEGER NOT NULL,
        at      REAL,
        layer   TEXT,
        lat     REAL,
        lon     REAL,
        my      REAL,
        cell    INTEGER,
        body    TEXT,
        ref     INTEGER REFERENCES event (id),
        PRIMARY KEY (session, stream, key),
        UNIQUE (session, stream, pos),
        CHECK ((body IS NULL) <> (ref IS NULL)),
        CHECK ((lat IS NULL) = (lon IS NULL) AND (lat IS NULL) = (my IS NULL)
               AND (lat IS NULL) = (cell IS NULL))
    ) WITHOUT ROWID
    """,
    """
    CREATE INDEX state_place ON state (session, cell, layer, lat, lon, my)
    WHERE cell IS NOT NULL
    """,
    """
    CREATE INDEX state_cell ON state (cell, layer, session, lat, lon, my)
    WHERE cell IS NOT NULL
    """,
    # Each row a removal deletes is looked up here, to hold the reference to it.
    "CREATE INDEX state_ref ON state (ref) WHERE ref IS NOT NULL",
    # A line of an old file that is not a whole JSON object, byte for byte, so the file can be
    # written out again exactly. `ended` is 0 for a last line without a newline.
    """
    CREATE TABLE damaged_line (
        session INTEGER NOT NULL REFERENCES session (n),
        stream  INTEGER NOT NULL REFERENCES stream (n),
        ord     INTEGER NOT NULL,
        raw     BLOB NOT NULL,
        ended   INTEGER NOT NULL CHECK (ended IN (0, 1)),
        PRIMARY KEY (session, stream, ord)
    ) WITHOUT ROWID
    """,
    """
    CREATE TRIGGER damaged_line_is_never_changed
    BEFORE UPDATE ON damaged_line
    BEGIN
        SELECT RAISE(ABORT, 'a kept line is never changed');
    END
    """,
    """
    CREATE TRIGGER damaged_line_is_never_replaced
    BEFORE INSERT ON damaged_line
    WHEN EXISTS (SELECT 1 FROM damaged_line
                 WHERE session = NEW.session AND stream = NEW.stream AND ord = NEW.ord)
    BEGIN
        SELECT RAISE(ABORT, 'a kept line is never replaced');
    END
    """,
    # One row per old folder looked at. `files` lists each file's digest and line counts.
    # `difference` holds positions and digests only, never what a row says. `revision` is the
    # drive's at admission, which tells whether it has changed since.
    """
    CREATE TABLE import_receipt (
        session     TEXT PRIMARY KEY,
        folder      TEXT NOT NULL,
        state       TEXT NOT NULL CHECK (state IN ('admitted', 'refused', 'returned', 'retired')),
        imported_at REAL NOT NULL,
        checked_at  REAL,
        files       TEXT NOT NULL,
        difference  TEXT,
        revision    INTEGER
    ) WITHOUT ROWID
    """,
)

_FLOOR = "SQLite 3.24.0 or newer"
_THREADS = "thread support"
_UPSERT = "upsert"
_PARTIAL = "partial index"
_TRIGGER = "trigger"
_NO_ROWID = "table without a row id"
_NAMES = (_FLOOR, _THREADS, _UPSERT, _PARTIAL, _TRIGGER, _NO_ROWID)


@dataclass(frozen=True)
class Proof:
    version: str
    missing: tuple[str, ...]


def apply(connection: sqlite3.Connection) -> None:
    """Make schema 1 inside the transaction the caller has open."""
    for statement in STATEMENTS:
        connection.execute(statement)
    connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    connection.execute(f"PRAGMA user_version = {SCHEMA}")


def _kind(statement: str) -> str:
    words = " ".join(statement.split())
    if words.startswith("CREATE TRIGGER"):
        return _TRIGGER
    if words.startswith("CREATE INDEX"):
        return _PARTIAL
    if words.endswith("WITHOUT ROWID"):
        return _NO_ROWID
    # Every SQLite has the plain tables, so one that refuses them is not the version it names.
    return _FLOOR


def _follows(exc: sqlite3.Error) -> bool:
    """Whether a statement failed only because its table did, which is named already."""
    return "no such table" in str(exc)


def _refused(connection: sqlite3.Connection) -> set[str]:
    missing = set()
    for statement in STATEMENTS:
        try:
            connection.execute(statement)
        except sqlite3.Error as exc:
            if not _follows(exc):
                missing.add(_kind(statement))
    try:
        for value in ("first", "second"):
            connection.execute(
                "INSERT INTO meta (key, value) VALUES ('proof', ?)"
                " ON CONFLICT (key) DO UPDATE SET value = excluded.value", (value,))
        if connection.execute("SELECT value FROM meta").fetchall() != [("second",)]:
            missing.add(_UPSERT)
    except sqlite3.Error as exc:
        if not _follows(exc):
            missing.add(_UPSERT)
    try:
        connection.execute("INSERT INTO stream (n, name, shape) VALUES (1, 'proof', 'event')")
        connection.execute(
            "INSERT INTO session (n, id, name, origin, state, started_at, row_policy,"
            " app_version, manifest) VALUES (1, 'proof', '', '', '', 0, '', '', '{}')")
        connection.execute(
            "INSERT INTO event (session, stream, ord, body) VALUES (1, 1, 1, '{}')")
        connection.execute("UPDATE event SET body = ''")
    except sqlite3.IntegrityError as exc:
        if "a kept row is never changed" not in str(exc):
            missing.add(_TRIGGER)
    except sqlite3.Error as exc:
        if not _follows(exc):
            missing.add(_TRIGGER)
    else:
        missing.add(_TRIGGER)
    return missing


def prove() -> Proof:
    """Try the schema's own statements on a database in memory. Touches no file."""
    missing = set()
    if sqlite3.sqlite_version_info < SQLITE_FLOOR:
        missing.add(_FLOOR)
    if sqlite3.threadsafety == 0:
        missing.add(_THREADS)
    try:
        connection = sqlite3.connect(":memory:", isolation_level=None)
    except sqlite3.Error:
        missing.add(_FLOOR)
    else:
        try:
            missing |= _refused(connection)
        finally:
            connection.close()
    return Proof(sqlite3.sqlite_version, tuple(name for name in _NAMES if name in missing))
