"""Survey reads against the folder map and the lines saved by the recorder."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from enum import Enum
from math import nextafter
from random import Random

import pytest

from src.core.drive.store import SessionStore
from src.core.field import streams, survey_rows, surveydb
from src.core.field import survey_area as view
from src.core.field.streams import AIRCRAFT, ALERTS, MESH_NODES, OBSERVATIONS, TRACK
from src.core.field.survey_rows import Batch, PartWrite
from src.core.field.surveydb import open_survey
from src.core.geo import layers
from src.security import win_acl
from tests.test_surveydb_write import (
    STARTED,
    alert,
    ap,
    fix,
    make,
    named,
    peer,
    pick,
    plane,
    raw,
    without_wal,
)


@pytest.fixture(params=["wal", "rollback"])
def survey(tmp_path, request, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    if request.param == "rollback":
        without_wal(monkeypatch)
    with closing(open_survey(tmp_path, app_version="2.1.0")) as store:
        assert store.opened.journal == request.param
        yield store


@pytest.fixture
def folder(tmp_path):
    return SessionStore(tmp_path / "folders")


def pair(survey, folder, monkeypatch, start=STARTED):
    monkeypatch.setattr(surveydb.time, "time", lambda: start)
    sid = make(survey).id
    assert folder.create("live", "Harbour").id == sid
    return sid


def save(survey, folder, sid, rows, tables=None):
    assert survey.flush(Batch(sid, None, rows=rows, tables=tables or {})).lost == 0
    for stream, records in rows.items():
        lines = [r if isinstance(r, dict) else r.to_json() for r in records]
        folder.append(sid, stream.name, lines)
    for table, records in (tables or {}).items():
        folder.write_snapshot(sid, table.name, [r.to_json() for r in records])


def compare(survey, folder, sid=None, box=layers.WORLD, kinds=None, limit=2000, open_labels=()):
    expected = layers.points(folder, box, kinds, sid, limit)
    result = view.area(survey, view.Bounds(*box), layers=kinds, session=sid, limit=limit)
    assert result.total == expected["total"] == sum(point.count for point in result.points)
    assert result.merged == expected["merged"]
    bounds = expected["bounds"]
    assert result.bounds == (view.Bounds(*bounds) if bounds else None)
    assert isinstance(result.points, tuple)
    assert [dict(lat=p.lat, lon=p.lon, time=p.time, kind=p.layer, session=p.session,
                 count=p.count, label=p.label) for p in result.points] == expected["points"]
    assert [p.settled for p in result.points] == [
        p["label"] not in open_labels for p in expected["points"]]
    return result


def test_area_matches_folder(survey, folder, monkeypatch):
    first = pair(survey, folder, monkeypatch, STARTED + 10)
    second = pair(survey, folder, monkeypatch)
    for sid, offset in ((first, 0), (second, 2)):
        save(survey, folder, sid, {
            ALERTS: [
                alert("a", label="old", receiver=dict(lat=2, lon=1)),
                alert("", label="alone"), alert("b", label="inside"),
                alert("a", label="moved", receiver=dict(lat=53, lon=-3)),
                alert(None, label="also alone"),
            ],
            TRACK: [fix(5)],
            OBSERVATIONS: [
                ap(1, lat=52, lon=3, name="first " + sid),
                ap(2, lat=-7 - offset, lon=-40, name="x" * 80),
                ap(3, kind="ble", lat=51, lon=-1, name="", address=None, label="tag"),
                ap(4, kind="bt", lat=52, lon=3, at=None),
                ap(5, at=-1), ap(6, lat=False), ap(7, lon=181), ap(8, kind="unknown"),
            ],
        }, {MESH_NODES: [peer()], AIRCRAFT: [plane(), plane("111111", position_valid=False)]})
        assert survey.check(sid) == ()

    boxes = [layers.WORLD, (50, -2, 52, 3), (80, 10, 89, 50)]
    boxes.extend(layers.points(folder, layers.WORLD, None, sid)["bounds"]
                 for sid in (first, second))
    for sid in (first, second, None):
        for box in boxes:
            total = layers.points(folder, box, None, sid)["total"]
            for limit in sorted({1, 7, max(1, total - 1), max(1, total), total + 1}):
                compare(survey, folder, sid, box, limit=limit)
        for kinds in (frozenset(), frozenset({"alert"}), frozenset({"wifi", "mesh", "ble"})):
            compare(survey, folder, sid, kinds=kinds, limit=3)
    merged = compare(survey, folder, limit=1)
    assert merged.points[0].label == "first " + first
    assert merged.bounds.south == -9


@pytest.fixture
def samples(monkeypatch):
    entry = streams.Stream(
        "samples", None, key=lambda r: r.get("id"), at=lambda r: r.get("time"),
        place=lambda r: r, layers=("sample",), layer=lambda r: "sample",
        label=lambda r: r.get("label"))
    entries = (*streams.declared(), entry)
    monkeypatch.setattr(streams, "declared", lambda: entries)
    return entry


def test_box_edges_and_grid_crossings(survey, folder, monkeypatch, samples):
    sid = pair(survey, folder, monkeypatch)
    rows = [dict(lat=y, lon=x, label=f"{y},{x}")
            for y in (90, 88, 87, 86, 85, 45, 0, -45, -86, -90)
            for x in (180, 90, 0, -90, -180)]
    for y, x in ((-45, 0), (45, 0), (0, -90), (0, 90)):
        rows.append(dict(lat=nextafter(y, 2 * y), lon=nextafter(x, 2 * x)))
    rows.extend([dict(lat=0, lon=0, time=0, label=1), dict(lat=90, lon=1e-16),
                 dict(lat=87, lon=0), dict(lat=85, lon=0), dict(lat=2, lon=0, time="bad")])
    random = Random(2718)
    rows.extend(dict(lat=random.uniform(-90, 90), lon=random.uniform(-180, 180))
                for _ in range(250))
    save(survey, folder, sid, {samples: rows})
    boxes = [layers.WORLD, (-45, -90, 45, 90), (86, -180, 90, 180), (-90, -180, -86, 180),
             (84, 0, 90, 1e-16), (-1e-16, -1e-16, 1e-16, 1e-16)]
    for _ in range(10):
        y, x = random.uniform(-90, 75), random.uniform(-180, 120)
        boxes.append((y, x, y + 15, x + 60))
    for box in boxes:
        for limit in (1, 4, 7, 16, 9000):
            compare(survey, folder, sid, box, frozenset({"sample"}), limit)


def test_dense_map_reads_only_representative_bodies(survey, folder, monkeypatch, samples):
    sid = pair(survey, folder, monkeypatch)
    rows = [dict(lat=(i // 250) / 2 - 50, lon=i % 250 - 125, time=i, label=str(i))
            for i in range(50000)]
    save(survey, folder, sid, {samples: rows})
    decoded = []
    original = survey_rows.object_of

    def counted(line):
        decoded.append(1)
        return original(line)

    monkeypatch.setattr(survey_rows, "object_of", counted)
    for session in (sid, None):
        decoded.clear()
        result = compare(survey, folder, session, limit=9000)
        assert result.total == 50000
        assert 1 < len(decoded) == len(result.points) <= 2000


def test_open_choice_follows_all_settled_rows_in_its_stream(survey):
    sid = make(survey).id
    survey.flush(Batch(sid, None, parts=[
        PartWrite(1, created_at=1, rows=[ap(1), ap(2), ap(3)], kept=[pick(4)])]))
    result = view.area(survey, view.Bounds(*layers.WORLD))
    assert [(p.label, p.settled) for p in result.points] == [
        ("net 1", True), ("net 2", True), ("net 3", True), ("net 4", False)]


def test_open_choices_follow_settled_rows_until_sealed(survey, folder, monkeypatch):
    sid = pair(survey, folder, monkeypatch)
    choices = [pick(4, seq=8), pick(3, seq=3, lat=-31), pick(2, seq=5), pick(5, at=50)]
    survey.flush(Batch(sid, None, parts=[
        PartWrite(1, created_at=1, rows=[ap(1)], kept=choices)]))
    assert [p.label for p in view.area(survey, view.Bounds(*layers.WORLD)).points] == [
        "net 1", "net 5", "net 3", "net 2", "net 4"]
    assert view.history(survey, OBSERVATIONS, named(2)) == []
    better = pick(2, seq=2, name="better", lat=-30)
    survey.flush(Batch(sid, None, parts=[
        PartWrite(1, kept=[better], gone=[(named(4), 0)])]))
    ordered = [ap(1), choices[3].record, better.record, choices[1].record]
    folder.append(sid, OBSERVATIONS.name, [r.to_json() for r in ordered])
    for sealed in (False, True):
        if sealed:
            survey.flush(Batch(sid, None, parts=[PartWrite(1, closes="complete")]))
        pending = () if sealed else ("net 5", "better", "net 3")
        for session in (sid, None):
            for limit in (1, 2, 4, 7):
                compare(survey, folder, session, limit=limit, open_labels=pending)
        expected = [view.Seen(sid, 3, 100, dict(better.record.to_json(), seq=3))] if sealed else []
        assert view.history(survey, OBSERVATIONS, named(2)) == expected
        assert survey.check(sid) == ()


def test_open_choices_use_stored_rank_then_key_and_slot(survey):
    sid = make(survey).id
    # The stored rank clips both large arrivals. Opening a body to break that tie would
    # reverse the first two keys before the writer seals them.
    survey.flush(Batch(sid, None, parts=[PartWrite(1, created_at=2, kept=[
        pick(2, seq=2**63), pick(1, slot=1, name="second", seq=2**65),
        pick(1, slot=0, name="first", seq=2**65)])]))
    assert [p.label for p in view.area(survey, view.Bounds(*layers.WORLD)).points] == [
        "first", "second", "net 2"]


def test_cell_cover_is_disjoint_and_bounded():
    boxes = [layers.WORLD, (-1e-8, -1e-8, 1e-8, 1e-8), (-90, -180, -89.99, -179.99),
             (89.99, 179.99, 90, 180), (51, -0.125, 51.01, -0.124), (-1e-8, -180, 1e-8, 180)]
    for south, west, north, east in boxes:
        ranges = view._ranges(view.Bounds(south, west, north, east))
        assert 1 <= len(ranges) <= 16
        assert all(0 <= low <= high < 2**62 for low, high in ranges)
        assert all(left[1] < right[0] for left, right in zip(ranges, ranges[1:]))
        for lat in (south, (south + north) / 2, north):
            for lon in (west, (west + east) / 2, east):
                cell = survey_rows.cell_of(lat, lon)
                assert sum(low <= cell <= high for low, high in ranges) == 1
        if north - south < 0.1 and east - west < 0.1:
            assert sum(high - low + 1 for low, high in ranges) < 2**45


def test_history_reads_only_exact_events_before_the_cutoff(survey, samples):
    a, b = make(survey).id, make(survey).id
    key = "a'\0b"
    assert view.history(survey, samples, key) == []
    rows = [dict(id=key, time=7), dict(id=key), dict(id=key, time=5),
            dict(id=key, time=7), dict(id=None, time=8), dict(id="a'", time=9)]
    others = [dict(id=key, time=7), dict(id=key, time=-1), dict(id=key, time=8)]
    revisions = [alert(key, count=n) for n in (1, 2)]
    survey.flush(Batch(a, None, rows={samples: rows, ALERTS: revisions}))
    survey.append(b, samples, others)
    expected = [view.Seen(b, 3, 8, others[2]), view.Seen(b, 1, 7, others[0]),
                view.Seen(a, 4, 7, rows[3]), view.Seen(a, 1, 7, rows[0]),
                view.Seen(a, 3, 5, rows[2]), view.Seen(b, 2, None, others[1]),
                view.Seen(a, 2, None, rows[1])]
    assert view.history(survey, samples, key, limit=50000) == expected
    assert view.history(survey, samples, key, limit=2) == expected[:2]
    assert view.history(survey, samples, key, before=7) == expected[4:5]
    assert view.history(survey, samples, key, before=0) == []
    assert view.history(survey, samples, "missing") == []
    assert view.history(survey, ALERTS, key) == [
        view.Seen(a, n, 100 + n, revisions[n - 1].to_json()) for n in (2, 1)]

    with closing(raw(survey.folder)) as db:
        db.execute("INSERT INTO event (session, stream, ord, key, at, body)"
                   " SELECT session, stream, 7, key, 12, '[]' FROM event"
                   " WHERE key = ? AND at = 5", (key,))
    assert view.history(survey, samples, key, limit=1) == expected[:1]


def test_retry_and_numbered_keys_agree_with_state(survey, monkeypatch):
    class Token(str, Enum):
        first = "first"

    def key(row):
        return row["id"] if isinstance(row, dict) and "n" not in row else "wrong"

    event = streams.Stream("notes", None, key=key, numbered="n")
    latest = streams.Table("last_notes", None, key, of=event, place=lambda r: r,
                           layers=("note",), layer=lambda r: "note", label=lambda r: r["id"])
    entries = (*streams.declared(), event, latest)
    monkeypatch.setattr(streams, "declared", lambda: entries)
    sid = make(survey).id
    rows = [dict(id=k, n=20, lat=i, lon=i) for i, k in enumerate(("a", "b", "a"))]
    with pytest.raises(ValueError):
        survey.flush(Batch(sid, Token.first, rows={event: rows}))
    batch = Batch(sid, "first", rows={event: rows})
    assert not survey.flush(batch).repeated
    assert survey.flush(batch).repeated
    assert survey.check(sid) == ()
    a, b, last = [dict(r, n=i) for i, r in enumerate(rows, 1)]
    assert list(survey.rows(sid, latest)) == [last, b]
    assert view.history(survey, event, "a") == [
        view.Seen(sid, 3, None, last), view.Seen(sid, 1, None, a)]
    assert view.history(survey, event, "b") == [view.Seen(sid, 2, None, b)]
    result = view.area(survey, view.Bounds(*layers.WORLD))
    assert [(p.label, p.lat) for p in result.points] == [("a", 2), ("b", 1)]


def test_held_parts_hide_references_and_choices_before_limiting(survey, monkeypatch):
    latest = streams.Table("latest", None, OBSERVATIONS.key, of=OBSERVATIONS,
                           place=lambda r: r, layers=("last",), layer=lambda r: "last")
    entries = (*streams.declared(), latest)
    monkeypatch.setattr(streams, "declared", lambda: entries)
    sid = make(survey).id
    other = ap(1, at=1, name="bad\0field", lat=None, lon=None)
    survey.append(sid, OBSERVATIONS, [other, ap(3)])
    survey.flush(Batch(sid, None, parts=[
        PartWrite(1, created_at=1, rows=[ap(1)], kept=[pick(2)])]))
    world = view.Bounds(*layers.WORLD)
    assert view.area(survey, world).total == 5
    with closing(raw(survey.folder)) as db:
        db.execute("UPDATE part SET held = 1")
        db.execute("INSERT INTO damaged_line SELECT session, stream, 4, X'FF', 1"
                   " FROM event WHERE ord = 1")
    for session in (sid, None):
        result = view.area(survey, world, session=session, limit=2)
        assert [(p.layer, p.count) for p in result.points] == [("wifi", 1), ("last", 1)]
        assert result.total == 2
    assert view.history(survey, OBSERVATIONS, named(1), limit=1) == [
        view.Seen(sid, 1, 1, dict(other.to_json(), seq=1))]


def test_listed_drives_ties_and_missing_drives(survey, monkeypatch):
    monkeypatch.setattr(surveydb.time, "time", lambda: STARTED)
    a, b, bad = (make(survey).id for _ in range(3))
    pending = make(survey, origin="import").id
    for sid in (a, b, bad, pending):
        survey.append(sid, OBSERVATIONS, [ap()])
    with closing(raw(survey.folder)) as db:
        db.execute("UPDATE session SET manifest = '[]' WHERE id = ?", (bad,))
    world = view.Bounds(*layers.WORLD)
    assert [p.session for p in view.area(survey, world).points] == [b, a]
    assert [r.session for r in view.history(survey, OBSERVATIONS, named(1))] == [b, a]
    assert view.area(survey, world, session=pending).total == 1
    with pytest.raises(FileNotFoundError, match="^unknown session$"):
        view.area(survey, world, session="missing")

    listed = survey.sessions()
    monkeypatch.setattr(survey, "sessions", lambda: [replace(listed[0], id="gone"), listed[1]])
    assert [p.session for p in view.area(survey, world).points] == [a]
    assert [r.session for r in view.history(survey, OBSERVATIONS, named(1))] == [a]


def test_bad_requests(survey):
    world = view.Bounds(*layers.WORLD)
    for invalid in (0, -1, False, 1.0, 2**63):
        with pytest.raises(ValueError):
            view.area(survey, world, limit=invalid)
        with pytest.raises(ValueError):
            view.history(survey, ALERTS, "a", limit=invalid)
    for box in ((-91, 0, 1, 1), (0, 0, 1, 181), (0, 0, 0, 1), (0, 1, 1, 0),
                (False, 0, 1, 1), (0, 0, float("nan"), 1)):
        with pytest.raises(ValueError):
            view.area(survey, view.Bounds(*box))
    with pytest.raises(ValueError):
        view.area(survey, world, layers=frozenset({"wifi", "missing"}))
    for stream in (AIRCRAFT, streams.Stream("alerts", None), None):
        with pytest.raises(ValueError):
            view.history(survey, stream, "a")
    for key in ("", "\ud800", None, 1, b"key"):
        with pytest.raises(ValueError):
            view.history(survey, ALERTS, key)
    for before in (-1, 253402300800, True, float("inf")):
        with pytest.raises(ValueError):
            view.history(survey, ALERTS, "a", before=before)
    with pytest.raises(ValueError):
        view.history(survey, ALERTS, "a", limit=50001)


class Reader:
    def __init__(self, store):
        reader = store._reader()
        self.db = reader.connection
        reader.connection = self
        self.calls = []
        self.refuse = None

    def execute(self, sql, params=()):
        command = sql.split()[0]
        assert command in ("BEGIN", "ROLLBACK", "SELECT")
        if command == "SELECT":
            assert self.db.in_transaction
        self.calls.append((sql, params.copy() if isinstance(params, dict) else params))
        if self.refuse and self.refuse in sql:
            raise sqlite3.OperationalError("disk I/O error")
        return self.db.execute(sql, params)

    def close(self):
        self.db.close()

    def check(self, moments):
        assert [sql for sql, _ in self.calls if not sql.lstrip().startswith("SELECT")] == [
            "BEGIN", "ROLLBACK"] * moments
        assert not self.db.in_transaction
        self.calls.clear()

    def plans(self, index, terms):
        queries = [(sql, params) for sql, params in self.calls if index in sql]
        assert 1 <= len(queries) <= 16
        for sql, params in queries:
            plan = [row[-1] for row in self.db.execute("EXPLAIN QUERY PLAN " + sql, params)]
            assert all("SCAN " not in step for step in plan), plan
            assert any("SEARCH " in step and f"{index} ({terms})" in step for step in plan), plan


def test_bound_statements_seek_and_read_one_snapshot(survey):
    sid = make(survey).id
    survey.flush(Batch(sid, None, rows={ALERTS: [alert()]}, tables={AIRCRAFT: [plane()]},
                       parts=[PartWrite(1, created_at=1, rows=[ap()], kept=[pick(2)])]))
    survey.append(make(survey).id, OBSERVATIONS, [ap()])
    with closing(open_survey(survey.folder, app_version="2.1.0")) as other:
        assert other.opened.read_only
        reader = Reader(other)
        for session, suffix, terms in ((sid, "place", "session=? AND "), (None, "cell", "")):
            result = view.area(other, view.Bounds(49, -2, 53, 2), session=session)
            assert result.total == (4 if session else 5)
            for table in ("event", "candidate", "state"):
                reader.plans(f"{table}_{suffix}", terms + "cell>? AND cell<?")
            # Listing drives takes its own moment before all data and label reads.
            reader.check(1 if session else 2)
        for before in (None, 101):
            assert len(view.history(other, OBSERVATIONS, named(1), before=before)) == 2
            reader.plans("event_key", "stream=? AND key=?" + (" AND at<?" if before else ""))
            reader.check(2)


@pytest.mark.parametrize("index", ["event_place", "event_key", "CAST(body AS BLOB)"])
def test_read_failure_is_an_os_error(survey, index, caplog):
    sid = make(survey).id
    survey.append(sid, OBSERVATIONS, [ap(name="hidden label")])
    reader = Reader(survey)
    reader.refuse = index
    with pytest.raises(OSError, match="disk I/O error") as error:
        if index == "event_key":
            view.history(survey, OBSERVATIONS, named(1))
        else:
            view.area(survey, view.Bounds(*layers.WORLD), session=sid)
    assert not reader.db.in_transaction
    for private in ("hidden label", named(1)):
        assert private not in str(error.value) + caplog.text
