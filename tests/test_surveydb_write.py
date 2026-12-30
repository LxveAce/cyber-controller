"""The survey database keeps what a drive records: one save whole or absent, what may still be
replaced, and what opening does with a drive that was left recording."""
from __future__ import annotations

import json
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256

import pytest

from src.core.drive import store as folder_store
from src.core.field import streams, survey_rows, surveydb
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.codec import Record, checked, number, optional, text
from src.core.field.drive import DriveWarning
from src.core.field.geo import TrackPoint
from src.core.field.lines import Line
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import FileKind, SourceFile, SourceRef
from src.core.field.streams import (
    AIRCRAFT,
    ALERTS,
    EVIDENCE,
    MESH_NODES,
    MESH_PACKETS,
    OBSERVATIONS,
    TRACK,
    Stream,
    Table,
)
from src.core.field.survey_rows import Batch, Choice, PartWrite
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.security import win_acl

LATEST = streams._LATEST_ALERTS
STARTED = 1766900000.25


class WithoutWal(sqlite3.Connection):
    def execute(self, sql, *args):
        return super().execute(sql.replace("journal_mode = WAL", "journal_mode"), *args)


@pytest.fixture(autouse=True)
def quick_protection(monkeypatch):
    # Making a folder owner-only starts a program each time.
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [STARTED]
    monkeypatch.setattr(surveydb.time, "time", lambda: now[0])
    return now


def without_wal(monkeypatch):
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **options: real(
        *args, **{"factory": WithoutWal, **options}))


@pytest.fixture(params=["wal", "rollback"])
def journal(request, monkeypatch):
    if request.param == "rollback":
        without_wal(monkeypatch)
    return request.param


def nothing_differs(store):
    with store._read() as connection:
        ids = [id for id, in connection.execute("SELECT id FROM session")]
    for id in ids:
        assert store.check(id) == (), id


@pytest.fixture
def folder(tmp_path):
    """The drive folder. Whatever a test leaves in it agrees with itself, before and after the
    next opening."""
    place = tmp_path / "drive"
    place.mkdir()
    yield place
    if database(place).exists():
        for _ in range(2):
            with closing(open_survey(place, app_version="2.1.0")) as store:
                nothing_differs(store)


@pytest.fixture
def survey(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        yield store
        if not store._closed:
            nothing_differs(store)


@pytest.fixture
def drive(survey):
    return make(survey)


def database(folder):
    return folder / "survey" / "survey.db"


def make(store, name="Harbour", **values):
    return store.create(**{**dict(name=name, origin="live", state="running", sources=[
        SourceRef("host_wifi", "wlan0")], row_policy="representative"), **values})


def raw(folder):
    connection = sqlite3.connect(database(folder), isolation_level=None)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


TABLES = ("stream", "session", "part", "head", "event", "candidate", "state", "damaged_line",
          "removal", "import_receipt")


def dump(folder):
    with closing(raw(folder)) as db:
        return {table: sorted(db.execute(f"SELECT * FROM {table}").fetchall(), key=repr)
                for table in TABLES}


def ask(folder, sql, *values):
    with closing(raw(folder)) as db:
        return db.execute(sql, values).fetchall()


def ap(n=1, at=100.0, seq=1, **values):
    made = Observation.wifi(
        address=f"AA:BB:CC:00:{n >> 8:02X}:{n & 255:02X}", name=f"net {n}",
        security=SecurityLabel.of("[WPA2]"), channel=6, frequency_mhz=2437, band="2.4", rssi=-50,
        heard_at=at, received_at=at, source=SourceRef("host_wifi", "wlan0"), lat=51.5, lon=-0.12)
    return replace(made, seq=seq, **values)


def named(n):
    return f"wifi:AA:BB:CC:00:{n >> 8:02X}:{n & 255:02X}"


def pick(n=1, slot=0, at=100.0, seq=1, heard=None, key=None, **values):
    return Choice(key or named(n), slot, ap(n, at, seq, **values), heard)


def fix(at, **values):
    return replace(TrackPoint(at, 51.5, -0.12, 10.0, 1.5, 3.0), **values)


def packet(at, **values):
    return replace(MeshPacket(1, at, "meshtastic", 869525000, 11, 250000, -90.0, 5.0, 12, None,
                              "text", {"text": "hé"}, 0), **values)


def alert(id="a1", count=1, **values):
    return replace(Alert(id, 100.0 + count, "tracker", f"seen {count}", "low", ("x",), "ble", "k",
                         "", "", -40.0, count, 100.0, 100.0 + count, (SourceRef("host_ble", "h"),),
                         dict(lat=51.0, lon=-1.0), 1, "new", "", None), **values)


def plane(icao="ABCDEF", **values):
    made = Aircraft.from_json(dict(
        icao="ABCDEF", callsign="BAW1", category="", first_seen=1.0, last_seen=2.0, messages=3,
        lat=50.0, lon=1.0, pos_time=2.0, position_valid=True, source="readsb"))
    return replace(made, icao=icao, **values)


def peer(node="0a0b0c0d", **values):
    made = MeshPeer.from_json(dict(
        network="meshtastic", node_id="0a0b0c0d", public_key="", name="n", short_name="", role="",
        first_seen=1.0, last_seen=2.0, heard=1, reported=dict(lat=1.0, lon=2.0, time=3.0),
        origin="air", via_mqtt=False))
    return replace(made, node_id=node, **values)


def a_file(name="walk.csv"):
    return SourceFile(
        name=name, kind=FileKind.WIGLE, sha256="ab" * 32, bytes=12, schema="WigleWifi-1.6",
        preamble={}, imported_at=1700000000.0, origin="upload", host_label="",
        rows_ok=3, rows_bad=1, notes=())


LOW = DriveWarning("storage", "Less than 128 MiB of storage remains.", 99.0, False, False)


class Writer:
    """The writing connection, which counts its statements and refuses one of them."""

    def __init__(self, connection, refuse=0):
        self._connection, self._refuse, self.count = connection, refuse, 0

    def _next(self):
        self.count += 1
        if self.count == self._refuse:
            raise sqlite3.OperationalError("disk I/O error")

    def execute(self, sql, *args):
        self._next()
        return self._connection.execute(sql, *args)

    def executemany(self, sql, *args):
        self._next()
        return self._connection.executemany(sql, *args)

    def close(self):
        self._connection.close()


def watched(store, refuse=0):
    if store._writer is None:
        store._writer, _ = store._open_writer("rw")
    store._writer = Writer(store._writer, refuse)
    return store._writer


# The three statements.


def full_batch(id, token="t2", first=1):
    """A closing part and a new open one, and something of every kind there is."""
    return Batch(
        id, token, taken_at=200.0 + first, state="running", stopped_at=None,
        counts=dict(rows=9, placed=7, dropped=1), warnings=[LOW],
        parts=[
            PartWrite(first, rows=[ap(1, 101.0, 11), ap(2, 102.0, 12, lat=None, lon=None)],
                      kept=[pick(3, 0, 105.0, 15),
                            pick(3, 1, 104.0, 14, ap(3, 104.0, 14, name=""))],
                      gone=[(named(9), 0)], closes="complete"),
            PartWrite(first + 1, created_at=150.0, rows=[ap(4, 106.0, 16)],
                      kept=[pick(5, 0, 107.0, 17), pick(5, 1, 108.0, 18)], gone=[(named(5), 1)]),
        ],
        rows={TRACK: [fix(101.0), fix(102.0)], MESH_PACKETS: [packet(103.0)],
              ALERTS: [alert("a1", 1), alert("a2", 1), alert("a1", 2)]},
        tables={AIRCRAFT: [plane()], MESH_NODES: [peer()]},
        dropped={AIRCRAFT: ["000001"]})


def test_one_flush_is_whole_or_absent_and_a_token_is_kept_once(
        folder, journal, monkeypatch, caplog):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.journal == journal
        id = make(store).id
        store.flush(Batch(id, "t1", taken_at=150.0, tables={AIRCRAFT: [plane("000001")]}, parts=[
            PartWrite(1, created_at=90.0, rows=[ap(8, 99.0, 9)],
                      kept=[pick(9, 0, 100.0, 10), pick(3, 0, 90.0, 5)])]))
        lost = ap(6, name="\ud800")
        for first in (1, 2):
            batch = full_batch(id, f"token {first}", first)
            batch = replace(batch, rows={**batch.rows, TRACK: [*batch.rows[TRACK], fix("\ud800")]},
                            parts=[replace(batch.parts[0], rows=[*batch.parts[0].rows, lost]),
                                   batch.parts[1]])
            before = dump(folder)
            writer = watched(store)
            answer = store.flush(batch)
            steps = writer.count
            after = dump(folder)
            assert (answer.lost, answer.repeated) == (2, False)
            assert answer.session == store.session(id)
            assert before != after and steps > 25

            clean = folder.parent / f"before {first}"
            store.close()
            # The drive as it was, to refuse each statement of the same save in turn.
            restore(clean, before)
            with closing(open_reading_nothing(clean, monkeypatch)) as again:
                for step in range(1, steps + 1):
                    watched(again, step)
                    with pytest.raises(OSError, match="disk I/O error"):
                        again.flush(batch)
                    assert dump(clean) == before, step
                assert again.flush(batch) == answer
                assert dump(clean) == after
            store = open_reading_nothing(folder, monkeypatch)

            caplog.clear()
            assert store.flush(batch) == replace(answer, repeated=True)
            assert dump(folder) == after
            assert caplog.messages == [f"Drive {id}: rows that could not be saved: 2."]
        store.close()

    # What the first of the two saves and the one before it left.
    with closing(raw(clean)) as db:
        names = dict(db.execute("SELECT n, name FROM stream"))
        kept = [(names[stream], ord, part, key, json.loads(body)) for stream, ord, part, key, body
                in db.execute("SELECT stream, ord, part, key, body FROM event"
                              " WHERE part IS NULL OR part < 3 ORDER BY stream, ord")]
    seen = [(part, body["heard_at"], ord, body["seq"]) for name, ord, part, _, body in kept
            if name == "observations"]
    assert seen == [(1, 99.0, 1, 1), (1, 101.0, 2, 2), (1, 102.0, 3, 3), (1, 104.0, 4, 4),
                    (1, 105.0, 5, 5), (2, 106.0, 6, 6), (2, 101.0, 7, 7), (2, 102.0, 8, 8),
                    (2, 104.0, 9, 9), (2, 105.0, 10, 10), (2, 107.0, 11, 11),
                    (2, 108.0, 12, 12)]
    assert [ord for name, ord, *_ in kept if name == "track"] == [1, 2, 3, 4]
    assert [(ord, key, body["count"]) for name, ord, _, key, body in kept if name == "alerts"] == [
        (1, "a1", 1), (2, "a2", 1), (3, "a1", 2), (4, "a1", 1), (5, "a2", 1), (6, "a1", 2)]
    assert ask(clean, "SELECT part, key, slot, rank, at FROM candidate ORDER BY key, slot") == [
        (3, named(5), 0, 17, 107.0), (3, named(5), 1, 18, 108.0)]
    assert ask(clean, "SELECT s.name, k.key, k.pos, k.body IS NULL FROM state k"
                      " JOIN stream s ON s.n = k.stream ORDER BY s.name, k.pos") == [
        ("aircraft", '"ABCDEF"', 2, 0), ("latest_alerts", '"a1"', 1, 1),
        ("latest_alerts", '"a2"', 2, 1), ("mesh_nodes", '["meshtastic","0a0b0c0d"]', 1, 0)]
    assert ask(clean, "SELECT idx, state, rows, filename FROM part") == [
        (1, "complete", 5, "part-00001.jsonl"), (2, "complete", 7, "part-00002.jsonl"),
        (3, "active", 3, "part-00003.jsonl")]
    assert ask(clean, "SELECT state, stopped_at, last_batch, next_part, revision, saved_at"
                      " FROM session") == [("running", None, "2 token 2", 4, 3, 202.0)]
    assert answer.heads == dict(observations=13, track=4, mesh_packets=2, alerts=6)
    assert answer.session.counts == dict(rows=9, placed=7, dropped=1)
    assert answer.session.warnings == (LOW,)


def restore(place, rows):
    """A drive folder whose database holds these rows."""
    place.mkdir()
    open_survey(place, app_version="2.1.0").close()
    with closing(raw(place)) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        for table, kept in rows.items():
            for row in kept:
                db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)


def open_reading_nothing(place, monkeypatch):
    """The store opened over a drive that is still recording, and not yet closing it."""
    with monkeypatch.context() as patch:
        patch.setattr(surveydb.Survey, "_close_interrupted", lambda self: ())
        return open_survey(place, app_version="2.1.0")


def test_only_an_open_parts_choices_can_be_replaced(folder, journal):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        id = make(store).id
        seen = {}

        def flush(**values):
            store.flush(Batch(id, None, **values))
            now = {row[0]: row for row in ask(folder, "SELECT * FROM event")}
            assert {key: now.get(key) for key in seen} == seen
            seen.update(now)
            assert ask(folder, "SELECT 1 FROM candidate c JOIN part p ON p.session = c.session"
                               " AND p.idx = c.part WHERE p.state <> 'active'") == []
            nothing_differs(store)
            return ask(folder, "SELECT key, slot, at FROM candidate ORDER BY key, slot")

        def part(index, first, last):
            return [(at, body["seq"], ord) for at, body, ord in (
                (at, json.loads(body), ord) for at, body, ord in ask(
                    folder, "SELECT at, body, ord FROM event WHERE part = ? AND ord BETWEEN ?"
                            " AND ? ORDER BY ord", index, first, last))]

        assert flush(parts=[PartWrite(1, created_at=1.0, rows=[ap(1, 10.0, 1)], kept=[
            pick(2, 0, 30.0, 3), pick(2, 1, 20.0, 2), pick(3, 0, 25.0, 4)])]) == [
                (named(2), 0, 30.0), (named(2), 1, 20.0), (named(3), 0, 25.0)]
        assert flush(parts=[PartWrite(1, kept=[pick(2, 0, 40.0, 6)], gone=[(named(2), 1)])],
                     rows={ALERTS: [alert("a", 1)]}) == [(named(2), 0, 40.0), (named(3), 0, 25.0)]
        assert flush(parts=[PartWrite(1, rows=[ap(4, 50.0, 7)], gone=[(named(3), 0)],
                                      kept=[pick(3, 0, 25.0, 9)])],
                     rows={ALERTS: [alert("a", 2)]}, tables={AIRCRAFT: [plane()]}) == [
                         (named(2), 0, 40.0), (named(3), 0, 25.0)]
        # Two of one time go by arrival, then by key and slot.
        assert flush(parts=[PartWrite(1, kept=[
            pick(6, 1, 25.0, 9, rssi=-61), pick(6, 0, 25.0, 9, rssi=-60),
            pick(5, 0, 25.0, 9), pick(1, 0, 25.0, 10), pick(7, 0, 24.0, 99)])],
                     tables={AIRCRAFT: [plane(messages=9)]}) != []
        assert flush(parts=[PartWrite(1, closes="complete"),
                            PartWrite(2, created_at=2.0, kept=[pick(2, 0, 60.0, 11)])]) == [
                                (named(2), 0, 60.0)]
        assert part(1, 1, 99) == [(10.0, 1, 1), (50.0, 2, 2), (24.0, 3, 3), (25.0, 4, 4),
                                  (25.0, 5, 5), (25.0, 6, 6), (25.0, 7, 7), (25.0, 8, 8),
                                  (40.0, 9, 9)]
        keys = [key for key, in ask(folder, "SELECT key FROM event WHERE part = 1 ORDER BY ord")]
        assert [int(key[-2:], 16) for key in keys] == [1, 4, 7, 3, 5, 6, 6, 1, 2]
        strengths = [row["rssi"] for row in store.rows(id, OBSERVATIONS, part=1)]
        assert strengths[5:7] == [-60, -61]

        for index in (1, 3):
            before = dump(folder)
            with pytest.raises(ValueError):
                store.flush(Batch(id, "x", rows={TRACK: [fix(1.0)]}, parts=[
                    PartWrite(index, created_at=3.0, rows=[ap()])]))
            assert dump(folder) == before

        assert flush(state="stopping", parts=[PartWrite(2, kept=[pick(8, 0, 55.0, 12)])]) != []
        assert flush(state="stopped", stopped_at=70.0) == []
        assert part(2, 1, 99) == [(55.0, 10, 10), (60.0, 11, 11)]
        assert [one.state for one in store.session(id).parts] == ["complete", "complete"]
        assert store.session(id).stopped_at == 70.0


def test_open_closes_a_drive_it_finds_recording(folder, journal, clock, caplog):
    said = ("Recording interrupted. The last save was at 2025-12-28 05:34:20 UTC."
            " Anything heard after that is missing.")
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.interrupted == ()
        left = make(store, "left")
        never = make(store, "never", state="waiting")
        brought = make(store, "brought", origin="import")
        done = make(store, "done", state="stopped")
        unreadable = make(store, "unreadable")
        unwritable = make(store, "unwritable")
        stopping = make(store, "stopping", state="stopping")
        for id in (left.id, brought.id, unreadable.id, unwritable.id):
            store.flush(Batch(id, "t", taken_at=1766900060.9, warnings=[LOW], parts=[
                PartWrite(1, created_at=90.0, rows=[ap(1, 200.0, 1)], closes="incomplete"),
                PartWrite(2, created_at=95.0, rows=[ap(1, 300.0, 1)], kept=[
                    pick(3, 0, 105.0, 8), pick(4, 0, 105.0, 7, ap(4, 105.0, 7, name="")),
                    pick(2, 1, 104.0, 9)])]))
        revision = store.revision(left.id)
        with closing(open_survey(folder, app_version="2.1.0")) as second:
            assert second.opened.read_only and second.opened.interrupted == ()
            assert second.session(left.id).state == "running"
    with closing(raw(folder)) as db:
        db.execute("UPDATE session SET manifest = '[]' WHERE id = ?", (unreadable.id,))
        # It reads, and cannot be written again.
        db.execute("UPDATE session SET manifest = replace(manifest, 'wlan0', '\\ud800')"
                   " WHERE id = ?", (unwritable.id,))
    before = dump(folder)

    clock[0] += 500
    caplog.clear()
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.interrupted == (left.id, never.id, stopping.id)
        assert caplog.messages == [f"Drive {id} could not be read. It was left as it is."
                                   for id in (unreadable.id, unwritable.id)]
        assert "Traceback" not in caplog.text
        kept = store.session(left.id)
        assert (kept.origin, kept.state, kept.stopped_at) == ("recovered", "incomplete", clock[0])
        assert kept.warnings == (LOW, DriveWarning("storage", said, clock[0], False, True))
        assert [part.state for part in kept.parts] == ["incomplete", "incomplete"]
        lines = [line.text for line in store.lines(left.id, OBSERVATIONS, part=2)]
        assert [(json.loads(line)["heard_at"], json.loads(line)["seq"]) for line in lines] == [
            (300.0, 2), (104.0, 3), (105.0, 4), (105.0, 5)]
        assert [row["name"] for row in store.rows(left.id, OBSERVATIONS, part=2, as_heard=True)
                ] == ["net 1", "net 2", "", "net 3"]
        assert [row["name"] for row in store.rows(left.id, OBSERVATIONS, part=2)][2] == "net 4"
        whole = "".join(line + "\n" for line in lines).encode()
        assert (kept.parts[1].rows, kept.parts[1].bytes, kept.parts[1].sha256) == (
            4, len(whole), sha256(whole).hexdigest())
        assert store.revision(left.id) == revision + 1
        assert ask(folder, "SELECT saved_at, last_batch FROM session WHERE id = ?", left.id) == [
            (1766900060.9, "0 t")]
        for id in (never.id, stopping.id):
            assert [warning.text for warning in store.session(id).warnings] == [
                "Recording interrupted. Some rows may be missing."]
        assert store.session(brought.id).state == "running"
        assert store.session(done.id) == done
    after = dump(folder)
    left_alone = [n for n, in ask(folder, "SELECT n FROM session WHERE id IN (?, ?, ?)",
                                  unreadable.id, unwritable.id, brought.id)]
    for table, column in (("session", 0), ("part", 0), ("candidate", 0), ("event", 1)):
        was, now = ([row for row in rows[table] if row[column] in left_alone]
                    for rows in (before, after))
        assert len(was) >= 3 and was == now, table
    assert len(after["candidate"]) == 9

    clock[0] += 500
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.interrupted == ()
        assert dump(folder) == after
    with closing(raw(folder)) as db:
        db.execute("UPDATE session SET manifest = ? WHERE id IN (?, ?)", (
            json.dumps(dict(sources=[], counts={}, files=[], warnings=[])), unreadable.id,
            unwritable.id))


def test_a_drive_is_not_ended_before_it_began(folder, clock):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
    clock[0] -= 3600
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.session(drive.id).stopped_at == drive.started_at


def test_the_last_save_can_be_at_any_time_a_drive_can_hold(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
        store.flush(Batch(drive.id, None, taken_at=253402300799.9))
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert " at 9999-12-31 23:59:59 UTC. " in store.session(drive.id).warnings[0].text


def test_a_save_at_time_zero_is_a_save(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
        store.flush(Batch(drive.id, None, taken_at=0.0))
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert " at 1970-01-01 00:00:00 UTC. " in store.session(drive.id).warnings[0].text


@pytest.mark.parametrize("column", ["manifest", "name"])
def test_a_drive_whose_text_is_spoiled_holds_back_no_other(folder, journal, caplog, column):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        spoiled, other = make(store), make(store)
        kept, = ask(folder, f"SELECT {column} FROM session WHERE id = ?", spoiled.id)[0]
    with closing(raw(folder)) as db:
        db.execute(f"UPDATE session SET {column} = CAST(? AS TEXT) WHERE id = ?",
                   (kept.replace("wlan0", "secret").encode() + b" secret \xff", spoiled.id))
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.interrupted == (other.id,)
        assert store.session(other.id).state == "incomplete"
        assert [one.id for one in store.sessions()] == [other.id]
        for question in (lambda: store.session(spoiled.id), lambda: store.rename(spoiled.id, "x"),
                         lambda: store.flush(Batch(spoiled.id, "t"))):
            with pytest.raises(ValueError) as raised:
                question()
            assert "secret" not in str(raised.value)
    assert spoiled.id in caplog.text and "secret" not in caplog.text
    with closing(raw(folder)) as db:
        db.execute(f"UPDATE session SET {column} = ? WHERE id = ?", (kept, spoiled.id))


def test_a_choice_whose_heard_text_is_spoiled_holds_back_no_other_drive(folder):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        spoiled, other = make(store), make(store)
        store.flush(Batch(spoiled.id, None, parts=[PartWrite(1, created_at=1.0, kept=[
            pick(1, name="merged", heard=ap(1, name="first"))])]))
    with closing(raw(folder)) as db:
        db.execute("UPDATE candidate SET heard = CAST(? AS TEXT)", (b"\xff",))
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.interrupted == (other.id,)
    assert ask(folder, "SELECT count(*) FROM candidate") == [(1,)]
    with closing(raw(folder)) as db:
        db.execute("DELETE FROM candidate")


def test_a_disk_that_refuses_the_closing_leaves_the_drive_for_the_next_opening(folder, monkeypatch):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        drive = make(store)
        store.flush(Batch(drive.id, "t", parts=[
            PartWrite(1, created_at=1.0, kept=[pick(1), pick(2)])]))
    before = dump(folder)

    class Refuses(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith("UPDATE session"):
                raise sqlite3.OperationalError("disk I/O error")
            return super().execute(sql, *args)

    real = sqlite3.connect
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *args, **options: real(
            *args, factory=Refuses, **options))
        with pytest.raises(OSError, match="disk I/O error"):
            open_survey(folder, app_version="2.1.0")
    assert dump(folder) == before
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        assert store.opened.interrupted == (drive.id,)


# Parts.


def test_a_part_that_cannot_be_opened_writes_nothing(folder, survey, drive):
    wrong = ([PartWrite(2, created_at=1.0)], [PartWrite(1)],
             [PartWrite(1, created_at=1.0), PartWrite(2, created_at=1.0)],
             [PartWrite(1, created_at=1.0, closes="complete"), PartWrite(1, created_at=1.0)],
             [PartWrite(2, created_at=1.0), PartWrite(1, created_at=1.0, closes="complete")])
    for _ in range(2):
        for parts in wrong:
            before = dump(folder)
            with pytest.raises(ValueError):
                survey.flush(Batch(drive.id, None, rows={TRACK: [fix(1.0)]}, parts=parts))
            assert dump(folder) == before
        next_part = len(survey.session(drive.id).parts) + 1
        survey.flush(Batch(drive.id, None, parts=[
            PartWrite(next_part, created_at=1.0, closes="complete")]))
        wrong = [[replace(part, index=part.index + 1) for part in parts] for parts in wrong]


def test_a_part_counts_what_it_holds(survey, drive):
    def held():
        return survey.session(drive.id).parts[-1]

    for index in (1, 2):
        rows, choices = [ap(1, 1.0), ap(2, 2.0, name="é")], [pick(3), pick(4, name="longer")]
        survey.flush(Batch(drive.id, None, parts=[
            PartWrite(index, created_at=5.0, rows=rows, kept=choices, kind=FileKind.CC_JSON)]))
        lines = [json.dumps(row.to_json(), ensure_ascii=False, separators=(",", ":"))
                 for row in (*rows, *(choice.record for choice in choices))]
        numbered = [line.text for line in survey.lines(drive.id, OBSERVATIONS, part=index)]
        size = sum(len(line.encode()) + 1 for line in (*numbered, *lines[2:]))
        assert (held().rows, held().bytes, held().sha256, held().state) == (4, size, None, "active")
        assert (held().filename, held().created_at) == (f"part-{index:05d}.jsonl", 5.0)

        survey.flush(Batch(drive.id, None, parts=[PartWrite(index, gone=[(named(4), 0)])]))
        assert held().rows == 3
        survey.flush(Batch(drive.id, None, parts=[PartWrite(index, closes="complete")]))
        whole = "".join(line.text + "\n" for line in survey.lines(
            drive.id, OBSERVATIONS, part=index)).encode()
        assert (held().rows, held().bytes, held().sha256, held().state) == (
            3, len(whole), sha256(whole).hexdigest(), "complete")
    survey.flush(Batch(drive.id, None, parts=[PartWrite(3, created_at=1.0, closes="incomplete")]))
    assert (held().rows, held().bytes, held().sha256) == (0, 0, sha256(b"").hexdigest())


@pytest.mark.parametrize("state", ["stopped", "incomplete", "discarded"])
def test_a_drive_that_has_ended_holds_no_choice(folder, survey, state):
    id = make(survey).id
    for index, values in enumerate((dict(), dict(state=state, stopped_at=9.0), dict()), 1):
        survey.flush(Batch(id, None, parts=[
            PartWrite(index, created_at=1.0, kept=[pick(1)],
                      closes="complete" if index < 3 else None)], **values))
    assert ask(folder, "SELECT 1 FROM candidate") == []
    assert [part.state for part in survey.session(id).parts] == ["complete"] * 3
    # Recorded again, and ended with a part that its own write calls incomplete.
    survey.flush(Batch(id, None, state="running", parts=[
        PartWrite(4, created_at=1.0, kept=[pick(1)])]))
    assert len(ask(folder, "SELECT 1 FROM candidate")) == 1
    survey.flush(Batch(id, None, state=state, parts=[PartWrite(4, closes="incomplete")]))
    assert survey.session(id).parts[-1].state == "incomplete"
    assert survey.session(id).stopped_at is None


# One row, one fate.


@dataclass(frozen=True)
class Word(Record):
    word: str = checked(text)
    at: float | None = checked(optional(number), default=None)

    def to_json(self):
        if self.word == "raises":
            raise KeyError("a private word")
        return super().to_json()


WORDS = Stream("words", Word, key=lambda row: row["word"], at=lambda row: row["at"], numbered="n")
LAST_WORDS = Table("last_words", Word, key=lambda row: row["word"], of=WORDS)
GLOSSARY = Table("glossary", Word, key=lambda row: row["word"] or None)


@pytest.fixture
def words(monkeypatch):
    entries = (*streams.declared(), WORDS, LAST_WORDS, GLOSSARY)
    monkeypatch.setattr(streams, "declared", lambda: entries)


def test_a_stream_and_a_table_declared_later_need_no_other_change(folder, words):
    with closing(open_survey(folder, app_version="2.1.0")) as survey:
        id = make(survey).id
        for turn in (1, 2):
            answer = survey.flush(Batch(id, None, tables={GLOSSARY: [Word("z", turn)]}, rows={
                WORDS: [Word("a", 1.0), Word("b"), Word("a")]}))
            assert answer.heads == {"words": 3 * turn}
        assert [row["n"] for row in survey.rows(id, WORDS)] == [1, 2, 3, 4, 5, 6]
        assert [(row["word"], row["n"]) for row in survey.rows(id, LAST_WORDS)] == [
            ("a", 6), ("b", 5)]
        assert list(survey.rows(id, GLOSSARY)) == [{"word": "z", "at": 2}]
        assert survey.check(id) == ()


def test_a_declaration_that_asks_for_the_row_number_gets_none(folder, monkeypatch):
    counted = Stream("counted", None, numbered="n", at=lambda row: row["n"])
    latest = Table("latest_counted", None, key=lambda row: str(row.get("n")), of=counted)
    chosen = replace(OBSERVATIONS, at=lambda row: row["seq"])
    entries = (chosen, *streams.declared()[1:], counted, latest)
    monkeypatch.setattr(streams, "declared", lambda: entries)
    with closing(open_survey(folder, app_version="2.1.0")) as survey:
        id = make(survey).id
        survey.flush(Batch(id, None, rows={counted: [{}, {"n": 9}]}, parts=[
            PartWrite(1, created_at=1.0, rows=[ap(1, seq=70)], kept=[
                pick(2, seq=80), pick(3, seq=60)])]))
        assert survey.append(id, counted, [{"n": 1}]) == 1
        # A choice without a time does not wait, and rows without a key of their own share one.
        assert ask(folder, "SELECT 1 FROM candidate") == []
        assert list(survey.rows(id, latest)) == [{"n": 3}]
        assert ask(folder, "SELECT ord, at FROM event ORDER BY stream, ord") == [
            (1, None), (2, None), (3, None)] * 2
        assert [row["address"][-1] for row in survey.rows(id, chosen)] == list("123")
        nothing_differs(survey)


def test_each_row_has_its_own_fate(folder, survey, drive, caplog):
    refused, impossible = "a\0b", [ap(9, name="\ud800"), ap(9, rssi=float("nan")),
                                   ap(9, name="x" * survey_rows.MAX_BODY), ap(9, rssi=b"x")]
    for turn in range(2):
        caplog.clear()
        answer = survey.flush(Batch(
            drive.id, None,
            parts=[PartWrite(turn + 1, created_at=1.0, closes=None if turn else "complete", rows=[
                ap(1), impossible[0], ap(2, name=refused), impossible[1], ap(3)], kept=[
                    pick(4), Choice("bad", 0, impossible[2]), pick(5, heard=impossible[3]),
                    pick(6, heard_at="late"), Choice("\ud800", 0, ap(7)), pick(8)],
                gone=[("\ud800", 0)])],
            rows={TRACK: [fix(1.0), fix(float("inf")), fix(2.0, lat="north"), fix(3.0)]},
            tables={AIRCRAFT: [plane("000001"), plane("000002", callsign="\ud800"),
                               plane("000003", lat="x")]}))
        assert answer.lost == 7
        assert caplog.messages == [f"Drive {drive.id}: rows that could not be saved: 7."]
    rows = list(survey.rows(drive.id, OBSERVATIONS))
    assert [row["seq"] for row in rows] == list(range(1, len(rows) + 1))
    assert [row["address"][-1] for row in rows] == list("12364812" "36")
    assert ask(folder, "SELECT ord, key IS NULL, at, layer, cell IS NULL FROM event WHERE part = 1"
                       " ORDER BY ord") == [
        (1, 0, 100.0, "wifi", 0), (2, 0, 100.0, "wifi", 0), (3, 0, 100.0, "wifi", 0),
        (4, 0, None, "wifi", 1), (5, 0, 100.0, "wifi", 0), (6, 0, 100.0, "wifi", 0)]
    assert [row["time_utc"] for row in survey.rows(drive.id, TRACK)] == [1.0, 2.0, 3.0] * 2
    assert [row["icao"] for row in survey.rows(drive.id, AIRCRAFT)] == ["000001", "000003"]


def test_a_row_is_measured_with_the_number_it_is_given(survey, drive):
    room = survey_rows.MAX_BODY - len(json.dumps(
        ap(name="", seq=1).to_json(), ensure_ascii=False, separators=(",", ":")).encode())
    whole = ap(name="x" * room)
    batch = Batch(drive.id, "t", parts=[PartWrite(1, created_at=1.0, rows=[
        whole, *[ap()] * 8, whole, ap(2), whole], kept=[pick(3, name="x" * room)])])
    answer = survey.flush(batch)
    assert (answer.lost, answer.heads) == (3, {"observations": 10})
    assert survey.flush(batch) == replace(answer, repeated=True)
    lines = [line.text for line in survey.lines(drive.id, OBSERVATIONS)]
    assert len(lines[0].encode()) == survey_rows.MAX_BODY
    assert json.loads(lines[9])["address"] == ap(2).address
    revision = survey.revision(drive.id)
    assert survey.append(drive.id, OBSERVATIONS, [whole]) == 0
    assert survey.revision(drive.id) == revision
    assert survey.append(drive.id, OBSERVATIONS, [whole, ap()]) == 1


def test_a_choice_of_a_large_arrival_number_comes_after_a_small_one(survey, drive):
    survey.flush(Batch(drive.id, None, parts=[PartWrite(1, created_at=1.0, closes="complete", kept=[
        pick(1, seq=2**63), pick(2, seq=1), pick(3, seq=-2**64)])]))
    assert [row["address"][-1] for row in survey.rows(drive.id, OBSERVATIONS)] == list("321")


def ended(folder, how, id, survey):
    """The part closed by a save, by the drive's end, or by the next opening."""
    if how == "opening":
        survey.close()
        return open_survey(folder, app_version="2.1.0")
    survey.flush(Batch(id, None, parts=[PartWrite(1, closes="complete")]) if how == "part"
                 else Batch(id, None, state="stopped"))
    return survey


@pytest.mark.parametrize("how", ["part", "drive", "opening", "one save"])
def test_choices_of_one_time_are_kept_in_the_order_of_their_numbers(folder, journal, how):
    picks = [pick(7, seq=2**63), pick(1, seq=2**63), pick(2, seq=2**63 - 1), pick(3, seq=1),
             pick(4, seq=-2**63), pick(5, seq=-2**64), pick(6, seq=2**70), pick(8, seq=1, at=99.0),
             pick(9, seq=True)]
    survey = open_survey(folder, app_version="2.1.0")
    id = make(survey).id
    survey.flush(Batch(id, None, parts=[PartWrite(
        1, created_at=1.0, kept=picks, closes="complete" if how == "one save" else None)]))
    if how != "one save":
        survey = ended(folder, how, id, survey)
    with closing(survey):
        assert [row["address"][-1] for row in survey.rows(id, OBSERVATIONS)] == list("854932176")


def test_a_spoiled_choice_keeps_its_place_among_those_of_one_time(folder):
    survey = open_survey(folder, app_version="2.1.0")
    id = make(survey).id
    survey.flush(Batch(id, None, parts=[PartWrite(1, created_at=1.0, kept=[
        pick(3, seq=1), pick(2, seq=2), pick(1, seq=3)])]))
    with closing(raw(folder)) as db:
        db.execute("UPDATE candidate SET body = '{' WHERE rank = 2")
    with closing(ended(folder, "opening", id, survey)) as survey:
        texts = [line.text for line in survey.lines(id, OBSERVATIONS)]
        assert texts[1] == "{" and [json.loads(texts[n])["address"][-1] for n in (0, 2)] == [
            "3", "1"]
        assert len(survey.check(id)) == 1
    with closing(raw(folder)) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        for table in ("event", "part", "head", "session"):
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'"
                                    " AND tbl_name = ?", (table,)).fetchall():
                db.execute(f"DROP TRIGGER {name}")
            db.execute(f"DELETE FROM {table}")


def filled(n=1, **values):
    """The name that makes a sighting's line as long as a line may be under a one-digit number."""
    empty = ap(n, name="", **values).to_json()
    line = json.dumps(empty, ensure_ascii=False, separators=(",", ":"))
    return "x" * (survey_rows.MAX_BODY - len(line.encode()))


@pytest.mark.parametrize("how", ["no time", "part", "drive", "ended drive", "waits"])
def test_a_choice_kept_for_good_at_once_may_be_as_long_as_any_row(folder, survey, journal, how):
    values = dict(at="late") if how == "no time" else {}
    id = make(survey).id
    if how == "ended drive":
        survey.flush(Batch(id, None, state="stopped"))
    whole = pick(1, name=filled(**values), **values)
    batch = Batch(
        id, "t", state="stopped" if how == "drive" else None,
        parts=[PartWrite(1, created_at=1.0, kept=[whole],
                         closes="complete" if how == "part" else None)])
    answer = survey.flush(batch)
    lost = int(how == "waits")
    assert (answer.lost, answer.heads.get("observations", 0)) == (lost, 1 - lost)
    assert survey.flush(batch) == replace(answer, repeated=True)
    assert [len(line.text.encode()) for line in survey.lines(id, OBSERVATIONS)] == [
        survey_rows.MAX_BODY] * (1 - lost)
    assert ask(folder, "SELECT 1 FROM candidate") == []


@pytest.mark.parametrize("ends", [dict(closes="complete"), dict(state="stopped")])
def test_a_choice_with_no_room_for_its_number_leaves_its_place_as_it_was(
        folder, survey, drive, ends):
    survey.flush(Batch(drive.id, None, parts=[PartWrite(1, created_at=1.0, kept=[
        pick(1, at=1.0, seq=1), pick(2, at=2.0, seq=2), pick(3, at=30.0, seq=3)])]))
    batch = Batch(drive.id, "t", state=ends.get("state"), parts=[PartWrite(
        1, closes=ends.get("closes"), rows=[ap(n) for n in range(20, 26)], kept=[
            # The ninth and the tenth row, until the second is back in its place before them.
            pick(1, at=8.0, seq=4), pick(4, at=9.0, seq=5, name=filled(4, at=9.0)),
            pick(2, at=10.0, seq=6, name=filled(2, at=10.0)), pick(5, at=11.0, seq=7, name=filled(5, at=11.0)),
            pick(3, at=0.5, seq=8), pick(3, at=0.75, seq=9, name=filled(3, at=0.75) + "x")])],
        rows={OBSERVATIONS: [ap(30)]})
    answer = survey.flush(batch)
    kept = [(row["seq"], row["address"][-2:], row["heard_at"])
            for row in survey.rows(drive.id, OBSERVATIONS)][6:]
    assert kept == [(7, "03", 0.5), (8, "02", 2.0), (9, "01", 8.0), (10, "1E", 100.0)]
    assert (answer.lost, answer.heads) == (4, {"observations": 10})
    assert survey.flush(batch) == replace(answer, repeated=True)


@pytest.mark.parametrize("ends", [dict(closes="incomplete"), dict(state="stopped"), {}])
def test_one_save_may_write_a_part_more_than_once(folder, survey, drive, ends):
    closes = ends.get("closes")
    survey.flush(Batch(drive.id, None, parts=[PartWrite(1, created_at=1.0, kept=[
        pick(5, at=5.0), pick(6, at=6.0)])]))
    answer = survey.flush(Batch(drive.id, "t", state=ends.get("state"), parts=[
        PartWrite(1, kept=[pick(1, at=1.0, name=filled(1, at=1.0)), pick(2, at=2.0),
                           pick(3, at=3.0)], gone=[(named(5), 0)]),
        PartWrite(1, rows=[ap(9)] * 8, kept=[pick(3, at=2.5), pick(4, at=4.0)],
                  gone=[(named(2), 0), (named(6), 0)]),
        PartWrite(1, kept=[pick(6, at=0.5, name=filled(6, at=0.5) + "x")], closes=closes)]))
    assert answer.lost == (1 if ends else 2)
    kept = [(row["address"][-1], row["heard_at"]) for row in survey.rows(drive.id, OBSERVATIONS)]
    choices = [("1", 1.0), ("3", 2.5), ("4", 4.0)]
    assert kept == [("9", 100.0)] * 8 + (choices if ends else [])
    assert ask(folder, "SELECT at FROM candidate ORDER BY at") == ([] if ends else [(2.5,), (4.0,)])
    assert [part.state for part in answer.session.parts] == [
        closes or ("complete" if ends else "active")]


def test_the_drives_end_closes_no_part_for_the_next(folder, survey, drive):
    before = dump(folder)
    for parts in ([PartWrite(1, created_at=1.0), PartWrite(2, created_at=1.0)],
                  [PartWrite(1, created_at=1.0, closes="complete"), PartWrite(1)]):
        with pytest.raises(ValueError):
            survey.flush(Batch(drive.id, None, state="stopped", parts=parts))
        assert dump(folder) == before


def test_a_choice_with_no_room_for_its_number_takes_none(survey, drive):
    survey.flush(Batch(drive.id, None, parts=[PartWrite(
        1, created_at=1.0, rows=[ap(9)] * 8, kept=[pick(1, at=30.0)])]))
    assert survey.flush(Batch(drive.id, None, parts=[PartWrite(1, closes="complete", kept=[
        pick(2, at=1.0, name=filled(2, at=1.0)),
        pick(1, at=2.0, name=filled(1, at=2.0))])])).lost == 1
    assert [(row["seq"], row["address"][-1], row["heard_at"])
            for row in survey.rows(drive.id, OBSERVATIONS)][8:] == [(9, "2", 1.0), (10, "1", 30.0)]


def test_a_choice_that_cannot_be_kept_leaves_its_place_as_it_was(survey, drive, folder):
    survey.flush(Batch(drive.id, None, parts=[
        PartWrite(1, created_at=1.0, kept=[pick(1, at=5.0)])]))
    before = ask(folder, "SELECT * FROM candidate")
    for bad in (pick(1, name="\ud800"), pick(1, heard=ap(1, name="\ud800")),
                pick(1, seq="\ud800")):
        assert survey.flush(Batch(drive.id, None, parts=[PartWrite(1, kept=[bad])])).lost == 1
        assert ask(folder, "SELECT * FROM candidate") == before


def test_a_row_the_reader_refuses_is_kept_under_the_key_that_can_be_told(folder, survey, drive):
    odd = "a\0b"
    survey.flush(Batch(drive.id, None, parts=[PartWrite(
        1, created_at=1.0, rows=[ap(1, name=odd), ap(3, address="AA:BB")],
        kept=[pick(2, name=odd), pick(4, address="AA:BB", key="wifi:mine")])]))
    assert ask(folder, "SELECT key FROM event ORDER BY ord") == [(named(1),), (None,)]
    assert ask(folder, "SELECT key, at FROM candidate ORDER BY key") == [
        (named(2), 100.0), ("wifi:mine", 100.0)]
    nothing_differs(survey)
    survey.flush(Batch(drive.id, None, state="stopped", stopped_at=1.0))
    assert ask(folder, "SELECT key FROM event ORDER BY ord") == [
        (named(1),), (None,), (named(2),), (None,)]
    assert [row["name"] for row in survey.rows(drive.id, OBSERVATIONS)] == [
        odd, "net 3", odd, "net 4"]


FAULTS = {
    "record": (TypeError, dict(rows={TRACK: [fix(1.0), ap()]})),
    "table of a stream": (ValueError, dict(tables={LATEST: [alert()]})),
    "slot": (ValueError, dict(parts=[PartWrite(1, created_at=1.0, gone=[("k", 2)])])),
    "state": (ValueError, dict(state="paused")),
    "count": (ValueError, dict(counts=dict(rows=-1))),
    "warning": (ValueError, dict(warnings=[replace(LOW, code="other")])),
    "stopped": (ValueError, dict(state="stopped", stopped_at=-1)),
    "drive": (FileNotFoundError, dict(session="20200101-000000")),
}


@pytest.mark.parametrize("name", FAULTS)
def test_the_callers_fault_writes_nothing(folder, survey, drive, name):
    error, values = FAULTS[name]
    good = dict(session=drive.id, token=None, rows={TRACK: [fix(1.0)]})
    for _ in range(2):
        before = dump(folder)
        with pytest.raises(error):
            survey.flush(Batch(**{**good, **values}))
        assert dump(folder) == before
        survey.flush(Batch(**good))


def test_a_repeated_batch_is_known_only_while_it_is_the_last(folder, survey, drive):
    first = Batch(drive.id, "one", rows={TRACK: [fix(1.0)]}, taken_at=5.0)
    survey.flush(first)
    assert survey.flush(first).repeated
    survey.flush(replace(first, token=None))
    assert survey.flush(replace(first, token=None)).heads == {"track": 3}
    # A write of someone else's, without a token, is no reason to keep the first one twice.
    assert survey.flush(first).repeated
    survey.flush(replace(first, token="two"))
    assert not survey.flush(first).repeated


@pytest.mark.parametrize("token", ["one", "", "1 two 3"])
def test_a_repeated_batch_answers_with_what_was_lost_the_first_time(
        folder, monkeypatch, caplog, token):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        id = make(store).id
        batch = Batch(id, token, rows={TRACK: [fix(1.0), fix(2.0)]})
        real, failed = TrackPoint.to_json, []

        def fails_once(point):
            if not failed:
                failed.append(point)
                raise MemoryError
            return real(point)

        monkeypatch.setattr(TrackPoint, "to_json", fails_once)
        first = store.flush(batch)
        assert (first.lost, first.heads, first.repeated) == (1, {"track": 1}, False)
        caplog.clear()
        assert store.flush(batch) == replace(first, repeated=True)
        assert caplog.messages == [f"Drive {id}: rows that could not be saved: 1."]
        # A row kept between the two is no reason to write the batch again.
        store.append(id, TRACK, [fix(3.0)])
        again = store.flush(batch)
        assert (again.lost, again.heads, again.repeated) == (1, {"track": 2}, True)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        again = store.flush(Batch(id, token))
        assert (again.lost, again.repeated) == (1, True)
        assert not store.flush(Batch(id, f"1 {token}")).repeated


GONE = DriveWarning("storage", "Some rows are missing.", 98.0, False, True)
SPOILED = {
    "rows": lambda batch: replace(batch, parts=[
        replace(batch.parts[0], rows=[*batch.parts[0].rows, ap(6, name="\ud800")]),
        batch.parts[1]]),
    "kept": lambda batch: replace(batch, parts=[
        batch.parts[0], replace(batch.parts[1], kept=[*batch.parts[1].kept,
                                                      pick(6, name="\ud800")])]),
    "stream": lambda batch: replace(batch, rows={**batch.rows, TRACK: [fix("\ud800")]}),
    "table": lambda batch: replace(batch, tables={**batch.tables, AIRCRAFT: [
        plane(callsign="\ud800")]}),
}


def stopping(id, spoil=SPOILED.values()):
    """A stop that leaves out a row at each of these places, and says what to warn."""
    batch = full_batch(id)
    batch = replace(batch, state="stopped", stopped_at=300.0, if_lost=GONE,
                    parts=[replace(batch.parts[0], created_at=90.0), batch.parts[1]])
    for one in spoil:
        batch = one(batch)
    return batch


@pytest.mark.parametrize("places", [[name] for name in SPOILED] + [list(SPOILED)], ids="+".join)
def test_a_save_that_leaves_out_a_row_says_so_itself(folder, journal, places):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        id = make(store).id
        before = store.revision(id)
        batch = stopping(id, [SPOILED[name] for name in places])
        answer = store.flush(batch)
        assert (answer.lost, answer.repeated) == (len(places), False)
        assert answer.session == store.session(id)
        assert answer.session.state == "stopped"
        assert answer.session.counts == dict(rows=9, placed=7, dropped=1 + len(places))
        assert answer.session.warnings == (LOW, GONE)
        assert store.revision(id) == before + 1
        after = dump(folder)
        assert store.flush(batch) == replace(answer, repeated=True)
        assert dump(folder) == after


def test_what_a_save_left_out_is_counted_with_it_or_not_at_all(folder, journal, monkeypatch):
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        batch = stopping(make(store).id)
        before = dump(folder)
        writer = watched(store)
        answer = store.flush(batch)
        steps, after = writer.count, dump(folder)
    clean = folder.parent / "before"
    restore(clean, before)
    with closing(open_reading_nothing(clean, monkeypatch)) as again:
        for step in range(1, steps + 1):
            watched(again, step)
            with pytest.raises(OSError, match="disk I/O error"):
                again.flush(batch)
            assert dump(clean) == before, step
        assert again.flush(batch) == answer
        assert dump(clean) == after


def test_a_save_that_says_nothing_of_the_drive_raises_what_it_had(survey, drive):
    spoiled = {TRACK: [fix(1.0), fix("\ud800")]}
    survey.flush(Batch(drive.id, "1", counts=dict(rows=4), warnings=[LOW]))
    said = survey.flush(Batch(drive.id, "2", rows=spoiled, if_lost=GONE)).session
    assert (said.counts, said.warnings) == (dict(rows=4, dropped=1), (LOW, GONE))
    later = replace(GONE, since=500.0)
    said = survey.flush(Batch(drive.id, "3", rows=spoiled, if_lost=later)).session
    assert (said.counts, said.warnings) == (dict(rows=4, dropped=2), (LOW, GONE))
    said = survey.flush(Batch(drive.id, "4", rows=spoiled, counts=dict(dropped=7),
                              warnings=[GONE, LOW], if_lost=later)).session
    assert (said.counts, said.warnings) == (dict(dropped=8), (GONE, LOW))
    said = survey.flush(Batch(drive.id, "5", rows=spoiled, counts=dict(dropped=3),
                              warnings=[LOW])).session
    assert (said.counts, said.warnings) == (dict(dropped=3), (LOW,))
    said = survey.flush(Batch(drive.id, "6", rows={TRACK: [fix(2.0)]}, if_lost=GONE)).session
    assert (said.counts, said.warnings) == (dict(dropped=3), (LOW,))


@pytest.mark.parametrize("given", [False, True], ids=["the drive's own", "given"])
def test_a_warning_that_was_acknowledged_does_not_answer_for_a_later_loss(
        folder, survey, drive, given):
    seen = [replace(GONE, acknowledged=True), LOW]
    survey.flush(Batch(drive.id, "1", counts=dict(dropped=1), warnings=seen))
    before = survey.revision(drive.id)
    later = replace(GONE, since=500.0)
    batch = Batch(drive.id, "2", rows={TRACK: [fix("\ud800")]}, if_lost=later,
                  warnings=seen if given else None)
    said = survey.flush(batch).session
    assert said == survey.session(drive.id)
    assert (said.counts, said.warnings) == (dict(dropped=2), (LOW, later))
    assert survey.revision(drive.id) == before + 1
    after = dump(folder)
    assert survey.flush(batch).repeated
    assert dump(folder) == after


@pytest.mark.parametrize("given", [False, True], ids=["the drive's own", "given"])
@pytest.mark.parametrize("acknowledged, lost", [(False, 1), (True, 0)], ids=["unread", "no loss"])
def test_a_warning_stands_as_it_was(survey, drive, given, acknowledged, lost):
    stood = [replace(GONE, acknowledged=acknowledged), LOW]
    survey.flush(Batch(drive.id, "1", counts=dict(dropped=1), warnings=stood))
    said = survey.flush(Batch(
        drive.id, "2", rows={TRACK: [fix("\ud800" if lost else 1.0)]},
        if_lost=replace(GONE, since=500.0), warnings=stood if given else None)).session
    assert (said.counts, said.warnings) == (dict(dropped=1 + lost), tuple(stood))


@pytest.mark.parametrize("wrong", ["Some rows are missing.", GONE.to_json(), True])
def test_what_to_warn_is_a_warning(folder, survey, drive, wrong):
    before = dump(folder)
    with pytest.raises(TypeError, match="is a DriveWarning"):
        survey.flush(Batch(drive.id, "1", rows={TRACK: [fix(1.0)]}, if_lost=wrong))
    assert dump(folder) == before


def test_the_first_batch_of_a_drive_repeats_none(survey, drive):
    assert not survey.flush(Batch(drive.id, "")).repeated


def test_the_time_of_the_last_save_is_the_batchs(folder, survey, drive):
    def saved():
        return ask(folder, "SELECT saved_at FROM session")[0][0]

    survey.flush(Batch(drive.id, None, rows={TRACK: [fix(1.0)]}))
    assert saved() is None
    for at in (7.0, 9.5):
        survey.flush(Batch(drive.id, None, taken_at=at))
        survey.flush(Batch(drive.id, None))
        survey.append(drive.id, TRACK, [fix(1.0)])
        assert saved() == at


# As it was heard.


def test_a_sighting_reads_back_merged_and_as_it_was_heard(folder, survey, drive):
    merged = [pick(1, name="new", auth="[WPA3]", heard=ap(1, name="old")),
              pick(2, name="same", heard=ap(2, seq=5, name="same"))]
    for index in (1, 2):
        survey.flush(Batch(drive.id, None, parts=[
            PartWrite(index, created_at=1.0, kept=merged, closes="complete")]))
    assert ask(folder, "SELECT heard FROM event ORDER BY ord") == [
        ('{"name":"old","auth":"[WPA2]"}',), (None,)] * 2
    for index in (None, 2):
        now = list(survey.rows(drive.id, OBSERVATIONS, part=index))[-2:]
        then = list(survey.rows(drive.id, OBSERVATIONS, part=index, as_heard=True))[-2:]
        assert [(row["name"], row["auth"]) for row in now] == [
            ("new", "[WPA3]"), ("same", "[WPA2]")]
        assert [(row["name"], row["auth"]) for row in then] == [
            ("old", "[WPA2]"), ("same", "[WPA2]")]
        assert [row["seq"] for row in then] == [3, 4]


def test_a_choice_replaced_only_in_how_it_was_heard_is_replaced(survey, drive):
    for name in ("first", "second"):
        survey.flush(Batch(drive.id, None, parts=[PartWrite(1, created_at=1.0, kept=[
            pick(1, name="merged", heard=ap(1, name=name))])]))
    survey.flush(Batch(drive.id, None, state="stopped", stopped_at=1.0))
    assert [row["name"] for row in survey.rows(drive.id, OBSERVATIONS, as_heard=True)] == [
        "second"]


# The latest rows, and a table's.


def test_the_latest_row_of_each_key_is_pointed_at(folder, survey, drive):
    def latest():
        return ask(folder, "SELECT k.key, k.pos, e.ord, k.at FROM state k JOIN event e"
                           " ON e.id = k.ref ORDER BY k.pos")

    survey.flush(Batch(drive.id, None, rows={ALERTS: [
        alert("b", 1), alert("a", 1), alert("b", 2), alert("a", 2), alert("a", 3), alert("b", 3)]}))
    assert latest() == [('"b"', 1, 6, 103.0), ('"a"', 2, 5, 103.0)]
    survey.append(drive.id, ALERTS, [alert("b", 9), alert("", 4), alert("", 5), alert("7", 6)])
    assert latest() == [('"b"', 1, 7, 109.0), ('"a"', 2, 5, 103.0), ("8", 3, 8, 104.0),
                        ("9", 4, 9, 105.0), ('"7"', 5, 10, 106.0)]
    assert [row["count"] for row in survey.rows(drive.id, LATEST)] == [9, 3, 4, 5, 6]


def test_a_table_row_keeps_its_place_until_its_key_is_dropped(survey, drive):
    def table():
        return [(row["icao"], row["messages"]) for row in survey.page(drive.id, AIRCRAFT).rows]

    for turn in range(2):
        survey.flush(Batch(drive.id, None, dropped={AIRCRAFT: ["A", "B", "C", None]}))
        survey.flush(Batch(drive.id, None, tables={AIRCRAFT: [
            plane("A"), plane("B"), plane(None, messages=1), plane("C"), plane(None, messages=2)]}))
        assert table() == [("A", 3), ("B", 3), (None, 2), ("C", 3)]
        cursor = survey.page(drive.id, AIRCRAFT).next_cursor
        survey.flush(Batch(drive.id, None, dropped={AIRCRAFT: ["C", "B"]},
                           tables={AIRCRAFT: [plane("A", messages=8), plane("B", messages=9)]}))
        assert table() == [("A", 8), (None, 2), ("B", 9)]
        # A place is never given twice, so a pager does not miss the row that came back.
        assert [row["icao"] for row in survey.page(drive.id, AIRCRAFT, cursor).rows] == ["B"]
    survey.flush(Batch(drive.id, None, tables={MESH_NODES: [peer("0A0B0C0D"), peer("0a0b0c0d")]}))
    assert len(survey.page(drive.id, MESH_NODES).rows) == 1
    survey.flush(Batch(drive.id, None, dropped={MESH_NODES: [("meshtastic", "0a0b0c0d")]}))
    assert survey.page(drive.id, MESH_NODES).rows == []


# The manifest.


def test_what_another_change_wrote_stands_after_a_flush(folder, survey, drive):
    survey.flush(Batch(drive.id, None, counts=dict(rows=1), warnings=[LOW]))
    for turn in range(2):
        survey.rename(drive.id, f"Pier {turn}")
        survey.attach(drive.id, a_file(f"{turn}.csv"))
        revision = survey.revision(drive.id)
        answer = survey.flush(Batch(drive.id, None, counts=dict(rows=turn), warnings=[]))
        assert answer.session.name == f"Pier {turn}"
        assert [file.name for file in answer.session.files] == ["0.csv", "1.csv"][:turn + 1]
        assert (answer.session.counts, answer.session.warnings) == (dict(rows=turn), ())
        assert survey.revision(drive.id) == revision + 1
    with closing(raw(folder)) as db:
        db.execute("UPDATE session SET manifest = replace(manifest,"
                   " '\"files\"', '\"later\":1,\"files\"')")
    survey.flush(Batch(drive.id, None, counts={}))
    assert json.loads(ask(folder, "SELECT manifest FROM session")[0][0])["later"] == 1
    assert survey.sessions() == [survey.session(drive.id)]


# Reading.


def with_damage(folder, id, *rows):
    with closing(raw(folder)) as db:
        for ord, line, ended in rows:
            db.execute("INSERT INTO damaged_line SELECT s.n, t.n, ?, ?, ? FROM session s, stream t"
                       " WHERE s.id = ? AND t.name = 'track'", (ord, line, ended, id))
            db.execute("UPDATE head SET last_ord = max(last_ord, ?)", (ord,))


def test_a_page_is_the_page_of_a_file_of_the_same_lines(folder, survey, tmp_path):
    id = make(survey).id
    with closing(raw(folder)) as db:
        db.execute("INSERT INTO stream (name, shape) VALUES ('track', 'event')")
        db.execute("INSERT INTO head SELECT s.n, t.n, 1 FROM session s, stream t")
    with_damage(folder, id, (1, b"{", 1))
    survey.append(id, TRACK, [fix(float(n)) for n in range(2, 5)])
    with_damage(folder, id, (5, b"\xff\xfe", 1), (6, b"[]", 1))
    survey.append(id, TRACK, [fix(float(n)) for n in range(7, 11)])
    with_damage(folder, id, (11, b"7", 1))
    survey.append(id, TRACK, [fix(12.0)])
    with_damage(folder, id, (13, b'{"torn": 1}', 0))

    lines = list(survey.lines(id, TRACK))
    assert [line.ord for line in lines] == list(range(1, 14))
    assert lines[0] == Line(1, None, b"{", True)
    assert lines[-1] == Line(13, None, b'{"torn": 1}', False)
    copy = tmp_path / "track.jsonl"
    copy.write_bytes(b"".join((line.raw if line.text is None else line.text.encode())
                              + b"\n" * line.ended for line in lines))
    for limit in (1, 2, 3, 8, 2000, 4096):
        for after in range(15):
            assert survey.page(id, TRACK, after, limit) == folder_store._read_page(
                copy, after, limit), (after, limit)
    assert len(list(survey.rows(id, TRACK))) == 8


def test_a_page_with_wrong_limits_is_refused(survey, drive):
    for after, limit in ((0, 0), (0, 50_001), (-1, 5), (2**70, 5), (0, True)):
        with pytest.raises(ValueError):
            survey.page(drive.id, TRACK, after, limit)
    assert survey.page(drive.id, TRACK, 0, 50_000).rows == []
    assert survey.page(drive.id, TRACK, 7).next_cursor == 7


def test_what_a_reader_asks_wrongly_is_said_at_the_call(survey, drive):
    for ask_ in (survey.page, survey.rows, survey.lines):
        with pytest.raises(FileNotFoundError, match="^unknown session$"):
            ask_("20200101-000000", TRACK)
        with pytest.raises(ValueError):
            ask_(drive.id, WORDS)
    for ask_ in (survey.rows, survey.lines):
        with pytest.raises(ValueError):
            ask_(drive.id, AIRCRAFT, part=1)
    with pytest.raises(FileNotFoundError, match="^unknown session$"):
        survey.check("20200101-000000")


def test_a_save_between_two_questions_of_a_page_is_in_the_next_one(survey, drive):
    survey.append(drive.id, TRACK, [fix(float(n)) for n in range(3)])
    survey.page(drive.id, TRACK)
    reader = survey._mine.reader
    real = reader.connection
    added = []

    class Between:
        def execute(self, sql, *args):
            answer = real.execute(sql, *args)
            if sql.startswith("SELECT") and len(added) < 40:
                answer = Rows(answer.fetchall())
                added.append(1)
                survey.flush(Batch(drive.id, None, rows={TRACK: [fix(100.0 + len(added))]}))
            return answer

        def close(self):
            real.close()

    reader.connection = Between()
    seen, cursor = [], 0
    while len(added) < 40 or cursor < survey.page(drive.id, TRACK, cursor).next_cursor:
        page = survey.page(drive.id, TRACK, cursor)
        assert page.dropped == 0
        seen += page.rows
        cursor = page.next_cursor
    reader.connection = real
    assert [row["time_utc"] for row in seen] == [
        row["time_utc"] for row in survey.rows(drive.id, TRACK)]
    assert len(seen) == 43


def test_a_drive_and_its_parts_are_of_one_moment(survey):
    for question in (survey.session, lambda id: survey.sessions()[0]):
        id = make(survey).id
        question(id)
        reader = survey._mine.reader
        real, saved = reader.connection, []

        class Between:
            def execute(self, sql, *args):
                answer = real.execute(sql, *args)
                if sql.startswith("SELECT") and not saved:
                    saved.append(1)
                    answer = Rows(answer.fetchall())
                    survey.flush(Batch(id, None, state="stopped", stopped_at=1.0, parts=[
                        PartWrite(1, created_at=1.0)]))
                return answer

            def close(self):
                real.close()

        reader.connection = Between()
        before = question(id)
        reader.connection = real
        assert (before.state, before.parts) == ("running", ())
        assert (question(id).state, len(question(id).parts)) == ("stopped", 1)


class Rows(list):
    """Answers that were read before something else was written."""

    def fetchall(self):
        return self

    def fetchone(self):
        return self[0] if self else None


def test_a_loop_reads_4096_rows_at_a_time(survey, drive, monkeypatch):
    for count in (4096, 1):
        survey.append(drive.id, TRACK, [fix(1.0)] * count)
    real, read = surveydb._kept_lines, []

    def seen(*args):
        cursor = real(*args)

        class Counted:
            def fetchall(self):
                found = cursor.fetchall()
                read.append(len(found))
                return found

        return Counted()

    monkeypatch.setattr(surveydb, "_kept_lines", seen)
    for ask_ in (survey.rows, survey.lines):
        assert len(list(ask_(drive.id, TRACK))) == 4097
    assert read == [4096, 1] * 2


def test_a_loop_over_rows_leaves_the_store_free(survey, drive, monkeypatch):
    monkeypatch.setattr(surveydb, "_CHUNK", 3)
    survey.append(drive.id, TRACK, [fix(float(n)) for n in range(8)])
    for read in (survey.rows, survey.lines):
        rows, head = read(drive.id, TRACK), survey.page(drive.id, TRACK).next_cursor
        found = 0
        for _ in rows:
            found += 1
            assert found <= head
            assert survey.session(drive.id).id == drive.id
            survey.flush(Batch(drive.id, None, rows={TRACK: [fix(9.0)]}))
        assert found == head


def test_a_held_parts_rows_are_in_no_answer(folder, survey, drive):
    for index in (1, 2, 3):
        survey.flush(Batch(drive.id, None, parts=[
            PartWrite(index, created_at=1.0, rows=[ap(index), ap(index)], closes="complete")]))
    whole = survey.page(drive.id, OBSERVATIONS)
    for held in (2, 3):
        with closing(raw(folder)) as db:
            db.execute("UPDATE part SET held = idx = ?", (held,))
        page = survey.page(drive.id, OBSERVATIONS)
        assert (page.dropped, page.next_cursor) == (0, 6)
        want = [row for row in whole.rows if row["seq"] not in (2 * held - 1, 2 * held)]
        assert page.rows == list(survey.rows(drive.id, OBSERVATIONS)) == want
        assert len(list(survey.lines(drive.id, OBSERVATIONS))) == 4
        assert list(survey.lines(drive.id, OBSERVATIONS, part=held)) == []
        assert list(survey.rows(drive.id, OBSERVATIONS, part=held)) == []
        assert len(list(survey.rows(drive.id, OBSERVATIONS, part=1))) == 2


@pytest.mark.parametrize("line", [b"[]", b"{", b"\xff\xfe", b"", b"[" * 100_000],
                         ids=["list", "torn", "bytes", "empty", "deep"])
def test_a_line_that_is_no_object_hides_no_other(folder, survey, drive, line):
    survey.append(drive.id, TRACK, [fix(1.0), fix(2.0), fix(3.0)])
    changed(folder, "UPDATE event SET body = CAST(? AS TEXT) WHERE ord = 2", line)
    page = survey.page(drive.id, TRACK)
    assert ([row["time_utc"] for row in page.rows], page.dropped) == ([1.0, 3.0], 1)
    assert [row["time_utc"] for row in survey.rows(drive.id, TRACK)] == [1.0, 3.0]
    lines = list(survey.lines(drive.id, TRACK))
    assert len(lines) == 3
    assert (lines[1].raw if lines[1].text is None else lines[1].text.encode()) == line
    assert survey.check(drive.id) == ("track row 2: line",)
    changed(folder, "UPDATE event SET body = (SELECT body FROM event WHERE ord = 1), at = 1.0"
                    " WHERE ord = 2")


def changed(folder, sql, *values):
    """A change by hand, which the triggers would not let through."""
    with closing(raw(folder)) as db:
        made = db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
        for name, _ in made:
            db.execute(f"DROP TRIGGER {name}")
        assert db.execute(sql, values).rowcount
        for _, statement in made:
            db.execute(statement)


# Appending.


def test_an_appended_row_is_kept_whatever_the_next_save_does(survey, drive):
    revision = survey.revision(drive.id)
    for turn in (1, 2):
        assert survey.append(drive.id, EVIDENCE, [{"id": "é"}, {"id": object()}]) == 1
        watched(survey, 5)
        with pytest.raises(OSError):
            survey.flush(Batch(drive.id, "t", rows={TRACK: [fix(1.0)]}))
        assert [line.text for line in survey.lines(drive.id, EVIDENCE)] == [
            '{"id":"\\u00e9"}'] * turn
        assert survey.revision(drive.id) == revision + turn
    assert survey.append(drive.id, EVIDENCE, []) == survey.append(drive.id, EVIDENCE, [
        {"id": float("nan")}]) == 0
    assert survey.revision(drive.id) == revision + 2
    ended = make(survey, state="stopped")
    assert survey.append(ended.id, EVIDENCE, [{"id": "a"}]) == 1
    with pytest.raises(FileNotFoundError):
        survey.append("20200101-000000", EVIDENCE, [])


def test_an_append_that_is_the_callers_fault_writes_nothing(folder, survey, drive):
    before = dump(folder)
    for error, stream, rows in (
            (ValueError, AIRCRAFT, [plane()]), (ValueError, LATEST, [alert()]),
            (ValueError, WORDS, [Word("a")]), (TypeError, TRACK, [fix(1.0), {}]),
            (ValueError, TRACK, [fix(1.0)] * 4097)):
        with pytest.raises(error):
            survey.append(drive.id, stream, rows)
    assert dump(folder) == before
    assert survey.append(drive.id, TRACK, [fix(1.0)] * 4096) == 4096


def test_a_private_stream_is_kept_only_where_the_folder_is(folder, monkeypatch):
    monkeypatch.setattr(surveydb, "_keep_private", lambda place: False)
    with closing(open_survey(folder, app_version="2.1.0")) as store:
        id = make(store).id
        before = dump(folder)
        for write in (lambda: store.append(id, EVIDENCE, [{"id": "a"}]),
                      lambda: store.flush(Batch(id, "t", rows={
                          TRACK: [fix(1.0)], EVIDENCE: [{"id": "a"}]}))):
            with pytest.raises(PermissionError):
                write()
        assert dump(folder) == before
        assert store.append(id, TRACK, [fix(1.0)]) == 1


def test_a_store_that_only_reads_answers_and_refuses_to_write(folder, survey, drive):
    survey.flush(Batch(drive.id, "t", rows={ALERTS: [alert()]}, parts=[
        PartWrite(1, created_at=1.0, rows=[ap()], kept=[pick(2)])]))
    with closing(open_survey(folder, app_version="2.1.0")) as second:
        assert second.session(drive.id) == survey.session(drive.id)
        for source in streams.declared():
            assert second.page(drive.id, source) == survey.page(drive.id, source)
            assert list(second.lines(drive.id, source)) == list(survey.lines(drive.id, source))
        assert second.check(drive.id) == ()
        for write in (lambda: second.flush(Batch(drive.id, None)),
                      lambda: second.append(drive.id, TRACK, [])):
            with pytest.raises(SurveyReadOnly):
                write()


# Working it out again.

BY_HAND = {
    "UPDATE event SET cell = cell + 1 WHERE part = 1 AND ord = 2": "observations row 2: cell",
    "UPDATE event SET key = 'secret' WHERE part = 1 AND ord = 1": "observations row 1: key",
    "UPDATE event SET body = replace(body, '\"seq\":1,', '\"seq\":9,') WHERE part = 1":
        "observations row 1: number|part 1: sha256",
    "UPDATE part SET sha256 = 'secret' WHERE idx = 1": "part 1: sha256",
    "UPDATE part SET rows = 7, bytes = 7 WHERE idx = 1": "part 1: rows|part 1: bytes",
    "UPDATE state SET ref = (SELECT min(id) FROM event e WHERE e.stream = 2) WHERE ref IS NOT NULL":
        None,
    "UPDATE candidate SET rank = 77": "part 2 choice 1: rank",
    "UPDATE candidate SET layer = 'ble'": "part 2 choice 1: layer",
    "UPDATE candidate SET key = 'secret'": None,
    "UPDATE state SET at = 5 WHERE body IS NOT NULL": "aircraft row 1: at",
    "UPDATE state SET key = '\"secret\"' WHERE body IS NOT NULL": "aircraft row 1: key",
    "UPDATE state SET body = 'secret' WHERE body IS NOT NULL": "aircraft row 1: line",
    "DELETE FROM state WHERE ref IS NOT NULL": "latest_alerts: keys without a row: 1",
    "UPDATE head SET last_ord = 1 WHERE last_ord = 2": "last row number",
}


@pytest.mark.parametrize("sql", BY_HAND)
def test_a_change_by_hand_is_named_by_its_place_alone(
        folder, survey, drive, tmp_path, monkeypatch, sql):
    survey.flush(Batch(drive.id, None, rows={ALERTS: [alert("a", 1), alert("a", 2)]},
                       tables={AIRCRAFT: [plane()]}, parts=[
        PartWrite(1, created_at=1.0, rows=[ap(1), ap(2)], closes="complete"),
        PartWrite(2, created_at=1.0, kept=[pick(3, seq=4)])]))
    copy = tmp_path / "copy"
    survey.close()
    shutil.copytree(folder, copy)
    if "SET ref" in sql:
        stream, = ask(folder, "SELECT n FROM stream WHERE name = 'alerts'")[0]
        sql = sql.replace("e.stream = 2", f"e.stream = {stream}")
    changed(copy, sql)
    with closing(open_reading_nothing(copy, monkeypatch)) as store:
        told = store.check(drive.id)
    want = BY_HAND.get(sql) or {
        "ref": "latest_alerts row 1: last row of its key|latest_alerts row 1: at",
        "key": "part 2 choice 1: key"}["ref" if "SET ref" in sql else "key"]
    for one in want.split("|"):
        assert any(line.endswith(one) for line in told), told
    for value in ("secret", "AA:BB", "net 1", "BAW1"):
        assert value not in " ".join(told)


def test_a_thousand_differences_are_counted_and_not_listed(folder, survey, drive):
    survey.append(drive.id, TRACK, [fix(float(n)) for n in range(1000)])
    changed(folder, "UPDATE event SET at = -1.0")
    told = survey.check(drive.id)
    assert len(told) == 101
    assert (told[0], told[-1]) == ("track row 1: at", "and 900 more")
    changed(folder, "UPDATE event SET at = ord - 1.0")


# What is heard of a failure.


def test_no_log_line_or_error_quotes_a_row(survey, drive, caplog):
    secret = "Private name"
    bad = ap(1, name=secret + "\ud800")
    survey.flush(Batch(drive.id, None, rows={ALERTS: [alert(secret)]}, parts=[
        PartWrite(1, created_at=1.0, rows=[bad], kept=[Choice(secret, 0, bad)])]))
    survey.append(drive.id, EVIDENCE, [{"id": secret, "x": object()}])
    with pytest.raises(TypeError) as raised:
        survey.append(drive.id, TRACK, [bad])
    watched(survey, 6)
    with pytest.raises(OSError) as refused:
        survey.flush(Batch(drive.id, None, rows={ALERTS: [alert(secret)]}))
    assert secret not in caplog.text + str(raised.value) + str(refused.value)
    assert Counter(record.levelname for record in caplog.records) == {"WARNING": 2}
