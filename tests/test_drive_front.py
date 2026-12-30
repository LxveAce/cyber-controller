import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from src.core import install
from src.core.drive import exports
from src.core.drive import front as fronts
from src.core.drive.folder_import import FolderImporter
from src.core.drive.front import Front, Home, KeptRow
from src.core.drive.recorder import recover
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.codec import Page
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.observation import Observation
from src.core.field.source import FileKind
from src.core.field.streams import AIRCRAFT, ALERTS, EVIDENCE, MESH_NODES, OBSERVATIONS, TRACK
from src.core.field.survey_area import Area, Bounds, Point
from src.core.field.surveydb import SurveyUnavailable, open_survey
from src.core.geo import layers
from src.core.wardrive import WIGLE_NUMERIC, csv_line, to_wigle_row_full
from src.security import win_acl
from src.ui.web.field_wiring import FieldContext, register_field_routes
from tests import drive_folders as drives
from tests.test_drive_report import saved
from tests.test_drive_report import sighting as imported
from tests.test_folder_checks import passes
from tests.test_folder_import import wigle

UNKNOWN = "20200101-000000"
WORLD = Bounds(*layers.WORLD)
# What a folder keeps as rows of its own, in files the store reads.
SOURCES = tuple(entry for entry in streams.declared()
                if entry is not EVIDENCE and getattr(entry, "of", None) is None)
STOPPED = (drives.clean_representative, drives.clean_full, drives.part_removed,
           drives.damaged_middle, drives.missing_part_file, drives.missing_track,
           drives.imported_wigle, drives.refused_row)
CRASHED = (drives.crash_after_part_file, drives.crash_after_snapshots, drives.crash_after_journal,
           drives.crash_after_appends, drives.crash_after_manifest, drives.torn_partial,
           drives.torn_whole, drives.board_totals, drives.journal_not_json, drives.journal_conflict)
REFUSED = (drives.damaged_middle, drives.imported_wigle, drives.crash_after_part_file,
           drives.crash_after_snapshots, drives.journal_not_json)
UNFINISHED = {2: (ValueError, "Incomplete drive part.", [2])}
# The parts a folder refuses and the database gives: why, and which of the drive's rows are theirs.
ONLY_IN_THE_DATABASE = {
    drives.missing_part_file: {1: (FileNotFoundError, "No such file", [0, 1])},
    drives.crash_after_journal: UNFINISHED, drives.crash_after_appends: UNFINISHED,
    drives.crash_after_manifest: UNFINISHED, drives.torn_partial: UNFINISHED,
    drives.torn_whole: UNFINISHED, drives.board_totals: UNFINISHED,
}
NOT_ITS_LINES = "The drive's main file no longer holds all of this part's rows."


def changed(change):
    def written(line):
        try:
            row = json.loads(line)
        except ValueError:
            # A line that is damaged already has no value to change.
            return line
        return json.dumps(change(row)).encode() + b"\n"
    return written


# What may have become of one line of a file.
FAULTS = {
    "not text": lambda line: [b"\xff\n"],
    "empty": lambda line: [b"\n"],
    "cut": lambda line: [line[:len(line) // 2] + b"\n"],
    "a list": lambda line: [b"[" + line[:-1] + b"]\n"],
    "one more": lambda line: [b"\xff\n", line],
    "two more": lambda line: [line[:9] + b"\n", b"{\n", line],
    "refused": lambda line: [changed(lambda row: dict(row, rssi=1))(line)],
    "no number": lambda line: [changed(lambda row: dict(row, seq=None))(line)],
    "no such number": lambda line: [changed(lambda row: dict(row, seq="x"))(line)],
    "number zero": lambda line: [changed(lambda row: dict(row, seq=0))(line)],
    "of another type": lambda line: [changed(
        lambda row: dict(row, rssi_estimated=int(row["rssi_estimated"])))(line)],
    "gone": lambda line: [],
    "not ended": lambda line: [line[:-1]],
}


@pytest.fixture(autouse=True)
def protection(monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path, app_version="1")


@pytest.fixture
def both(tmp_path, store, monkeypatch):
    passes(monkeypatch)
    with closing(open_survey(tmp_path, app_version="1")) as survey:
        yield Front(store, survey, "")


def move(front, id):
    importer = FolderImporter(front.database, front.folders)
    try:
        return importer.import_folder(id)
    finally:
        importer.close()


def told(ask):
    try:
        return ask()
    except (OSError, ValueError) as error:
        return type(error), str(error)


def as_area(found):
    points = tuple(Point(p["lat"], p["lon"], p["time"], p["kind"], p["session"], p["count"],
                         p["label"], True) for p in found["points"])
    return Area(points, found["total"], found["merged"],
                Bounds(*found["bounds"]) if found["bounds"] else None)


def whole(store, id, name):
    rows, cursor = [], 0
    while (page := store.read(id, name, cursor, 4096)).rows:
        rows += page.rows
        cursor = page.next_cursor
    return rows


def answers(front, id):
    """Every question about one drive, in an order both homes can be asked it."""
    session = front.session(id)
    parts = [part.index for part in session.parts]
    middle = {entry: len(list(front.rows(id, entry))) // 2 for entry in SOURCES}
    return dict(
        # The database writes the next part's number down, where a folder may leave it to be found.
        session=replace(session, next_part=session.next_index()),
        pages=[front.page(id, entry, after, limit) for entry in SOURCES
               for after in (0, middle[entry], 1000) for limit in (1, 2000, 4096)],
        rows=[list(front.rows(id, entry)) for entry in SOURCES],
        parts={part: told(lambda: list(front.rows(id, OBSERVATIONS, part=part)))
               for part in parts},
        no_part=[told(lambda: list(front.rows(id, entry, part=part)))
                 for entry in SOURCES[1:] for part in (1, 99, 0, "1")]
        + [told(lambda: list(front.rows(id, OBSERVATIONS, part=part))) for part in (99, 0, "1")],
        area=[front.area(WORLD, layers=kinds, session=id, limit=limit)
              for kinds in (None, frozenset({"wifi"}), frozenset({"alert", "mesh"}))
              for limit in (2000, 2)],
    )


@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("make", [*STOPPED, *CRASHED])
def test_a_folder_answers_as_the_store_does(tmp_path, store, make, opened):
    id = make(tmp_path).name
    survey = open_survey(tmp_path, app_version="1") if opened else None
    front = Front(store, survey, "")
    try:
        assert front.home(id) is Home.FOLDER
        assert front.session(id) == store.load(id)
        assert front.sessions() == store.list() != []
        assert front.catalogue() == store.catalogue()
        for entry in SOURCES:
            for after in (0, 1, 1000):
                for limit in (2000, 4096):
                    assert front.page(id, entry, after, limit) == store.read(
                        id, entry.name, after, limit)
            assert list(front.rows(id, entry)) == whole(store, id, entry.name)
        for part in store.load(id).parts:
            if part.kind is not FileKind.WIGLE:
                assert told(lambda: list(front.rows(id, OBSERVATIONS, part=part.index))) == told(
                    lambda: store.part_rows(id, part))
        for limit in (2000, 2):
            for session in (None, id):
                for kinds in (None, frozenset({"wifi"})):
                    assert front.area(WORLD, layers=kinds, session=session, limit=limit) == as_area(
                        layers.points(store, layers.WORLD, kinds, session, limit))
    finally:
        front.close()


@pytest.mark.parametrize("make", [*STOPPED, *CRASHED, wigle])
def test_a_moved_drive_answers_as_its_folder_did(tmp_path, store, both, make):
    id = make(tmp_path).name
    # The app recovers a crashed drive as it starts, before anyone can ask for it.
    store.recover_interrupted(recover)
    folder, listed = answers(both, id), both.sessions()
    assert both.home(id) is Home.FOLDER

    result = move(both, id)

    if make in REFUSED:
        assert both.home(id) is Home.FOLDER
        assert answers(both, id) == folder
        assert both.sessions() == listed
        return
    assert result == both.database.session(id)
    assert both.home(id) is Home.DATABASE
    moved = answers(both, id)
    differing = ONLY_IN_THE_DATABASE.get(make, {})
    rows = folder["rows"][SOURCES.index(OBSERVATIONS)]
    for part, answer in folder["parts"].items():
        if part in differing:
            kind, why, places = differing[part]
            assert answer[0] is kind and why in answer[1]
            assert moved["parts"][part] == [rows[place] for place in places]
        else:
            assert moved["parts"][part] == answer != []
    del folder["parts"], moved["parts"]
    assert moved == folder
    assert [drive.id for drive in both.sessions()] == [id]
    assert both.catalogue() == (both.sessions(), {})
    assert both.area(WORLD) == as_area(layers.points(store, layers.WORLD, None, None))


def test_a_refused_row_is_counted_and_the_good_ones_stay(tmp_path, both):
    id = drives.refused_row(tmp_path).name
    for home in Home:
        assert both.home(id) is home
        for stream, good in ((OBSERVATIONS, 3), (TRACK, 3)):
            rows = list(both.rows(id, stream))
            found = both.records(id, stream)
            kept = list(found)
            assert len(rows) == good + 1
            assert all(isinstance(one, stream.record) for one in kept)
            assert (len(kept), found.damaged) == (good, 1), home
        first, second = (both.records(id, OBSERVATIONS, part=part) for part in (1, 2))
        assert [[one.seq for one in part] for part in (first, second)] == [[1], [3, 4]]
        assert (first.damaged, second.damaged) == (1, 0)
        with pytest.raises(ValueError, match="evidence has no record"):
            both.records(id, EVIDENCE)
        if home is Home.FOLDER:
            move(both, id)


def accepted(entry, row):
    try:
        entry.record.from_json(row)
    except ValueError:
        return False
    return True


def in_each_home(front, id):
    """The front as it is, then once more if the drive could move into the database."""
    yield front
    if isinstance(move(front, id), DriveSession):
        assert front.home(id) is Home.DATABASE
        yield front


@pytest.mark.parametrize("make", [*STOPPED, *CRASHED, wigle])
def test_kept_rows_stand_where_a_page_counts_them(tmp_path, store, both, make):
    id = make(tmp_path).name
    store.recover_interrupted(recover)
    for front in in_each_home(both, id):
        for entry in SOURCES:
            for size in (1, 7, 4096):
                after = 0
                while True:
                    page = front.page(id, entry, after, size)
                    if page.next_cursor == after:
                        break
                    read = front.kept(id, entry, after, page.next_cursor - after)
                    found = list(read)
                    assert read.next_cursor == page.next_cursor
                    good = [row for row in page.rows if accepted(entry, row)]
                    assert [one.row for one in found] == good
                    assert read.damaged == page.dropped + len(page.rows) - len(good)
                    # Reading on from a line gives the row that stands behind it.
                    for one in found:
                        assert next(front.kept(id, entry, one.ord - 1, 1)) == one
                    after = page.next_cursor
                assert list(front.kept(id, entry, after)) == []
            every = front.kept(id, entry)
            records = front.records(id, entry)
            assert [one.record for one in every] == list(records)
            assert every.damaged == records.damaged


def test_the_row_after_a_refused_one_keeps_its_number(tmp_path, both):
    id = drives.refused_row(tmp_path).name
    for front in in_each_home(both, id):
        stored = list(front.rows(id, OBSERVATIONS))
        read = front.kept(id, OBSERVATIONS)
        assert [(one.ord, one.row) for one in read] == [
            (1, stored[0]), (3, stored[2]), (4, stored[3])]
        assert (read.damaged, read.next_cursor) == (1, 4)
        assert front.kept(id, OBSERVATIONS, 1, 1).next_cursor == 1
        last = front.kept(id, OBSERVATIONS, 1, 1)
        assert (list(last), last.damaged, last.next_cursor) == ([], 1, 2)


def test_a_kept_row_has_what_its_record_does_not_carry(tmp_path, store, both):
    session = store.create("import", "marked")
    store.append(session.id, "observations", [imported(), dict(imported(2), withheld=True)])
    store.save(replace(session, state="stopped"))
    for front in in_each_home(both, session.id):
        first, second = front.kept(session.id, OBSERVATIONS)
        assert "withheld" not in first.row and second.row["withheld"] is True
        assert second.record == Observation.from_json(imported(2))


@pytest.mark.parametrize("entry, name", [(AIRCRAFT, "icao"), (MESH_NODES, "node_id")])
def test_a_table_counts_what_a_snapshot_counts(tmp_path, store, both, entry, name):
    id = drives.clean_full(tmp_path).name
    good, = store.read(id, entry.name, 0, 5).rows
    refused = dict(good, last_seen="late", **{name: "ABC124"})
    keyless = {key: value for key, value in good.items() if key != name}
    store.write_snapshot(id, entry.name, [refused, keyless, good])
    snapshot = store.read_snapshot(id, entry.name)
    assert (len(snapshot.rows), snapshot.damaged) == (1, 2)
    for front in in_each_home(both, id):
        read = front.kept(id, entry)
        assert [(one.ord, one.row) for one in read] == [(3, row) for _, row in snapshot.rows]
        assert (read.damaged, read.next_cursor) == (snapshot.damaged, 3)
        records = front.records(id, entry)
        assert (list(records), records.damaged) == ([entry.record.from_json(good)], 2)
    assert both.home(id) is Home.DATABASE


def test_an_empty_row_beside_a_damaged_line_moves_no_number(store):
    session = store.create("import", "sparse")
    store.append(session.id, "observations", [{}])
    with (store.folder(session.id) / "observations.jsonl").open("ab") as file:
        file.write(b"\xff\n")
    store.append(session.id, "observations", [imported()])
    read = Front(store, None, "").kept(session.id, OBSERVATIONS)
    assert ([(one.ord, one.row) for one in read], read.damaged) == ([(3, imported())], 2)


def test_a_readable_table_row_without_a_key_is_damaged(tmp_path, store):
    id = drives.clean_full(tmp_path).name
    # Both tables' readers refuse a row that has no key, so only another table could hold one.
    unkeyed = replace(AIRCRAFT, key=lambda row: None)
    read = Front(store, None, "").kept(id, unkeyed)
    assert (list(read), read.damaged, read.next_cursor) == ([], 1, 1)


@pytest.mark.parametrize("make", [drives.imported_wigle, wigle])
def test_a_wigle_part_of_a_folder_is_what_its_export_holds(tmp_path, store, make):
    id = make(tmp_path).name
    front = Front(store, None, "")
    stored = whole(store, id, "observations")
    for part, place in zip(store.load(id).parts, (2, 4), strict=True):
        text = exports.export(store, id, "wigle", part.index)[1].decode()
        records = list(front.records(id, OBSERVATIONS, part=part.index))
        assert text.splitlines()[2:] == [
            csv_line(to_wigle_row_full(one), WIGLE_NUMERIC) for one in records] != []
        assert list(front.rows(id, OBSERVATIONS, part=part.index)) == [stored[place - 1]]
        assert [(one.ord, one.row) for one in front.kept(id, OBSERVATIONS, part=part.index)] == [
            (place, stored[place - 1])]


def test_a_refused_row_between_two_wigle_parts_is_in_neither(tmp_path, store, both):
    parts = tuple(DrivePart(i, f"{i}.csv", FileKind.WIGLE, 2, 0, None, "complete", 1200)
                  for i in (1, 2))
    rows = [imported(1), imported(2), dict(imported(3), rssi=1), imported(4),
            imported(5, lat=None, lon=None), imported(6)]
    id = saved(store, *rows, parts=parts)
    for front in in_each_home(both, id):
        for part, places in ((1, [1, 2]), (2, [4, 6])):
            read = front.kept(id, OBSERVATIONS, part=part)
            assert [one.ord for one in read] == places
            assert read.damaged == 0
            assert [row["address"] for row in front.rows(id, OBSERVATIONS, part=part)] == [
                rows[place - 1]["address"] for place in places]
            assert len(list(front.records(id, OBSERVATIONS, part=part))) == 2
    assert both.home(id) is Home.DATABASE


def test_a_recorder_part_keeps_the_numbers_of_its_rows(tmp_path, both):
    id = drives.part_removed(tmp_path).name
    for front in in_each_home(both, id):
        assert [one.ord for one in front.kept(id, OBSERVATIONS, part=1)] == [1, 2]
        assert [one.ord for one in front.kept(id, OBSERVATIONS, part=3)] == [5, 6]
        assert [one.ord for one in front.kept(id, OBSERVATIONS, 5, part=3)] == [6]
        assert [one.ord for one in front.kept(id, OBSERVATIONS, 0, 1, part=3)] == [5]
        assert list(front.kept(id, TRACK, part=1)) == []


def recorder_parts(front, id):
    return [part.index for part in front.session(id).parts if part.kind == FileKind.CC_JSON]


def read_part(ask, id, part):
    def answer():
        found = ask(id, OBSERVATIONS, part=part)
        return [one if isinstance(one, KeptRow) else (one, None) for one in found], found.damaged
    return told(answer)


@pytest.mark.parametrize("make", [*STOPPED, *CRASHED, wigle])
def test_the_records_of_a_part_are_those_of_its_kept_rows(tmp_path, store, both, make):
    id = make(tmp_path).name
    store.recover_interrupted(recover)
    for front in in_each_home(both, id):
        for part in front.session(id).parts:
            kept = read_part(front.kept, id, part.index)
            records = read_part(front.records, id, part.index)
            if kept == (ValueError, NOT_ITS_LINES):
                assert make is drives.damaged_middle and part.index == 1
                assert ([one.seq for one, _ in records[0]], records[1]) == ([1, 2], 0)
            elif isinstance(kept[0], type):
                assert records == kept
            else:
                assert [one for one, _ in records[0]] == [one.record for one in kept[0]]
                assert records[1] == kept[1]


@pytest.mark.parametrize("make", [*STOPPED, *CRASHED, wigle])
def test_a_part_has_the_same_numbers_after_a_move(tmp_path, store, both, make):
    id = make(tmp_path).name
    store.recover_interrupted(recover)
    before, after = [{part.index: read_part(front.kept, id, part.index)
                      for part in front.session(id).parts}
                     for front in in_each_home(both, id)] * (2 if make in REFUSED else 1)
    for part, (kind, why, _) in ONLY_IN_THE_DATABASE.get(make, {}).items():
        refused = before.pop(part)
        assert refused[0] is kind and why in refused[1]
        assert after.pop(part)[0]
    assert before == after


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("make", [*STOPPED, *CRASHED])
def test_a_number_is_that_of_the_line_that_holds_the_row(tmp_path, store, make, fault):
    path = make(tmp_path)
    id = path.name
    store.recover_interrupted(recover)
    front = Front(store, None, "")
    file = path / "observations.jsonl"
    lines = file.read_bytes().splitlines(keepends=True)
    for at, line in enumerate(lines):
        if fault == "not ended" and at < len(lines) - 1:
            continue
        file.write_bytes(b"".join([*lines[:at], *FAULTS[fault](line), *lines[at + 1:]]))
        seen = []
        for part in recorder_parts(front, id):
            rows = told(lambda part=part: list(front.rows(id, OBSERVATIONS, part=part)))
            kept = read_part(front.kept, id, part)
            if isinstance(rows, tuple):
                assert kept == rows
                continue
            if kept == (ValueError, NOT_ITS_LINES):
                continue
            found, damaged = kept
            assert [one.row for one in found] == [
                row for row in rows if accepted(OBSERVATIONS, row)]
            assert damaged == len(rows) - len(found)
            for one in found:
                assert front.page(id, OBSERVATIONS, one.ord - 1, 1) == Page([one.row], one.ord, 0)
            seen += [one.ord for one in found]
        assert seen == sorted(set(seen))


def rewritten(store, path, change):
    """The stream and the part files of ``clean_full`` with the rows ``change`` makes of its."""
    file = path / "observations.jsonl"
    lines = [json.dumps(row).encode() + b"\n" for row in change(
        [json.loads(line) for line in file.read_bytes().splitlines()])]
    file.write_bytes(b"".join(lines))
    session = store.load(path.name)
    parts = []
    for at, part in enumerate(session.parts):
        data = b"".join(lines[at * 2:at * 2 + 2])
        (path / part.filename).write_bytes(data)
        parts.append(replace(part, bytes=len(data), sha256=sha256(data).hexdigest()))
    store.save(replace(session, parts=tuple(parts)))


def last_with(change):
    return lambda lines: [*lines[:-1], changed(change)(lines[-1])]


def without_numbers(rows):
    return [dict(row, seq=None) for row in rows]


@pytest.mark.parametrize("change, damage, whole", [
    (lambda rows: without_numbers([rows[0], rows[1], rows[1], rows[3]]),
     lambda lines: [b"\xff\n", *lines], {}),
    (lambda rows: [dict(row, heard_at=1.0) for row in without_numbers(rows)],
     lambda lines: [b"\xff\n", *lines[:2], b"\xff\n", lines[3]], {}),
    (list, lambda lines: [*lines[:2], b"\xff\n", lines[3]], {1: [1, 2]}),
    (list, last_with(lambda row: dict(row, seq=4.0)), {1: [1, 2]}),
    (list, last_with(lambda row: dict(row, rssi_estimated=0)), {1: [1, 2]}),
    (list, last_with(lambda row: dict(row, source=dict(row["source"], air=0))), {1: [1, 2]}),
    (list, lambda lines: lines[:3], {1: [1, 2]}),
    (list, lambda lines: None, {}),
], ids=["a repeated row", "equal times", "damaged", "a decimal number", "zero for false",
        "zero for false inside", "cut short", "no file"])
def test_a_part_whose_lines_are_lost_has_no_numbers(tmp_path, store, change, damage, whole):
    path = drives.clean_full(tmp_path)
    rewritten(store, path, change)
    file = path / "observations.jsonl"
    left = damage(file.read_bytes().splitlines(keepends=True))
    if left is None:
        file.unlink()
    else:
        file.write_bytes(b"".join(left))
    front = Front(store, None, "")
    for part in (1, 2):
        rows = list(front.rows(path.name, OBSERVATIONS, part=part))
        records, damaged = read_part(front.records, path.name, part)
        assert [one for one, _ in records] == [Observation.from_json(row) for row in rows]
        assert (len(rows), damaged) == (2, 0)
        if part in whole:
            assert [one.ord for one in front.kept(path.name, OBSERVATIONS, part=part)] == (
                whole[part])
        else:
            # Before the first row, so that no reader has half a part.
            with pytest.raises(ValueError, match=f"^{NOT_ITS_LINES}$"):
                front.kept(path.name, OBSERVATIONS, part=part)


def test_a_torn_line_moves_the_numbers_behind_it(tmp_path, store):
    path = drives.clean_full(tmp_path)
    file = path / "observations.jsonl"
    lines = file.read_bytes().splitlines(keepends=True)
    file.write_bytes(b"".join([*lines[:2], b"\xff\n", *lines[2:]]))
    read = Front(store, None, "").kept(path.name, OBSERVATIONS, part=2)
    assert ([(one.ord, one.record.seq) for one in read], read.damaged) == ([(4, 3), (5, 4)], 0)


def test_a_part_whose_rows_have_no_numbers_is_counted_to(tmp_path, store):
    path = drives.clean_full(tmp_path)
    rewritten(store, path, without_numbers)
    front = Front(store, None, "")
    assert [[one.ord for one in front.kept(path.name, OBSERVATIONS, part=part)]
            for part in (1, 2)] == [[1, 2], [3, 4]]


@pytest.mark.parametrize("count, places", [(2, []), (6, [5, 6])])
def test_a_recorder_row_is_in_no_wigle_part(tmp_path, store, both, count, places):
    id = drives.clean_full(tmp_path).name
    store.append(id, "observations", [imported(), imported(2)])
    session = store.load(id)
    store.save(replace(session, parts=(*session.parts, DrivePart(
        3, "3.csv", FileKind.WIGLE, count, 0, None, "complete", 1200))))
    for front in in_each_home(both, id):
        assert [one.ord for one in front.kept(id, OBSERVATIONS, part=3)] == places
        assert len(list(front.rows(id, OBSERVATIONS, part=3))) == len(places)
        assert [one.ord for one in front.kept(id, OBSERVATIONS, part=2)] == [3, 4]
    assert both.home(id) is Home.DATABASE


def same_cursors(front, id, entry):
    for size in (1, 2, 7):
        after = 0
        while True:
            page = front.page(id, entry, after, size)
            read = front.kept(id, entry, after)
            list(read)
            assert read.next_cursor == front.page(id, entry, after).next_cursor
            if page.next_cursor == after:
                break
            read = front.kept(id, entry, after, page.next_cursor - after)
            assert [one.row for one in read] == page.rows
            assert (read.next_cursor, read.damaged) == (page.next_cursor, page.dropped)
            after = page.next_cursor


@pytest.mark.parametrize("held", [1, 2, 3])
def test_held_rows_leave_the_cursor_where_a_page_does(tmp_path, both, held):
    id = drives._record(tmp_path, parts=3).name
    move(both, id)
    with closing(sqlite3.connect(tmp_path / "survey" / "survey.db")) as database, database:
        database.execute("UPDATE part SET held = 1 WHERE idx = ?", (held,))
    same_cursors(both, id, OBSERVATIONS)


@pytest.mark.parametrize("dropped", [1, 2, 3])
def test_a_dropped_table_row_leaves_the_cursor_where_a_page_does(tmp_path, store, both, dropped):
    id = drives.clean_full(tmp_path).name
    good, = store.read(id, "aircraft", 0, 5).rows
    store.write_snapshot(id, "aircraft", [dict(good, icao=f"ABC12{n}") for n in (1, 2, 3)])
    move(both, id)
    with closing(sqlite3.connect(tmp_path / "survey" / "survey.db")) as database, database:
        database.execute("DELETE FROM state WHERE pos = ? AND body IS NOT NULL AND stream ="
                         " (SELECT n FROM stream WHERE name = 'aircraft')", (dropped,))
    assert len(list(both.rows(id, AIRCRAFT))) == 2
    same_cursors(both, id, AIRCRAFT)


def test_a_row_saved_during_the_last_read_is_not_passed_over(tmp_path, both):
    id = drives.clean_full(tmp_path).name
    move(both, id)
    read = both.kept(id, TRACK)
    seen = [next(read) for _ in range(len(list(both.rows(id, TRACK))))]
    both.database.append(id, TRACK, [seen[-1].record])
    assert list(read) == []
    assert read.next_cursor == seen[-1].ord
    assert [one.ord for one in both.kept(id, TRACK, read.next_cursor)] == [seen[-1].ord + 1]


def test_a_window_does_not_end_early_at_rows_that_are_held(tmp_path, both):
    id = drives.clean_full(tmp_path).name
    move(both, id)
    with closing(sqlite3.connect(tmp_path / "survey" / "survey.db")) as database, database:
        database.execute("UPDATE part SET held = 1 WHERE idx = 1")
    read = both.kept(id, OBSERVATIONS, 0, 2)
    assert (list(read), read.damaged, read.next_cursor) == ([], 0, 2)
    assert [one.ord for one in both.kept(id, OBSERVATIONS, 1, 2)] == [3]
    assert [one.ord for one in both.kept(id, OBSERVATIONS, 2, 2)] == [3, 4]


def test_what_kept_is_asked_is_checked(tmp_path, store, both):
    id = drives.clean_full(tmp_path).name
    for front in in_each_home(both, id):
        for ask in (dict(after=-1), dict(limit=0), dict(after="1"), dict(part=0), dict(part="1")):
            with pytest.raises(ValueError):
                front.kept(id, OBSERVATIONS, **ask)


@pytest.mark.parametrize("make", STOPPED)
def test_a_saved_file_opens_only_from_a_folder(tmp_path, store, both, make):
    path = make(tmp_path)
    id = path.name
    source = store.add_original(id, "upload.csv", b"one\n")
    store.save(replace(store.load(id), files=(source,)))
    names = [("originals", "upload.csv"), ("originals", "missing"),
             *(("parts", part.filename) for part in store.load(id).parts)]
    for group, name in names:
        assert told(lambda: both.read_file(id, group, name)) == told(
            lambda: store.read_file(id, group, name))
    assert both.read_file(id, "originals", "upload.csv") == b"one\n"
    if isinstance(move(both, id), DriveSession):
        with pytest.raises(fronts.FilesNotHere, match=r"^[A-Z][^.]+\.$"):
            both.read_file(id, "originals", "upload.csv")


@pytest.mark.parametrize("make", [drives.damaged_middle, drives.torn_partial])
def test_a_line_that_is_no_row_is_counted_with_the_refused(tmp_path, store, both, make):
    id = make(tmp_path).name
    store.recover_interrupted(recover)
    lost = both.page(id, OBSERVATIONS).dropped
    rows = len(list(both.rows(id, OBSERVATIONS)))
    assert lost == 1
    found = both.records(id, OBSERVATIONS)
    assert (len(list(found)), found.damaged) == (rows, lost)
    move(both, id)
    assert both.home(id) is (Home.FOLDER if make in REFUSED else Home.DATABASE)
    found = both.records(id, OBSERVATIONS)
    assert (len(list(found)), found.damaged) == (rows, lost)


@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("ask", [
    lambda front, id: front.home(id),
    lambda front, id: front.session(id),
    lambda front, id: front.revision(id),
    lambda front, id: front.page(id, TRACK),
    lambda front, id: front.rows(id, TRACK),
    lambda front, id: front.rows(id, OBSERVATIONS, part=1),
    lambda front, id: front.records(id, TRACK),
    lambda front, id: front.kept(id, TRACK),
    lambda front, id: front.read_file(id, "originals", "x"),
    lambda front, id: front.area(WORLD, session=id),
], ids="home session revision page rows part records kept file area".split())
def test_an_unknown_drive_is_refused_alike(store, both, ask, opened):
    front = both if opened else Front(store, None, "")
    with pytest.raises(FileNotFoundError, match="^unknown session$"):
        ask(front, UNKNOWN)
    # What is no id at all stays the bad request it is today.
    for id in ("../x", "", ["a"]):
        with pytest.raises(ValueError):
            ask(front, id)


@pytest.mark.parametrize("home", Home)
def test_a_revision_changes_with_the_drive_and_not_with_a_reading(tmp_path, store, both, home):
    path = drives.clean_full(tmp_path)
    id = path.name
    row = store.read(id, "observations", 0, 1).rows[0]
    if home is Home.DATABASE:
        folder = both.revision(id)
        move(both, id)
        assert both.revision(id) != folder
    before = both.revision(id)
    list(both.records(id, OBSERVATIONS))
    assert both.revision(id) == before

    if home is Home.DATABASE:
        both.database.append(id, OBSERVATIONS, [Observation.from_json(row)])
    else:
        store.append(id, "observations", [row])
    longer = both.revision(id)
    if home is Home.DATABASE:
        both.database.rename(id, "renamed")
    else:
        store.save(replace(store.load(id), name="renamed"))
    assert both.home(id) is home
    assert len({before, longer, both.revision(id)}) == 3


def test_a_folder_without_sightings_has_a_revision(store):
    drive = store.create("live", "new")
    front = Front(store, None, "")
    first = front.revision(drive.id)
    assert front.revision(drive.id) == first
    store.append(drive.id, "observations", [{}])
    assert front.revision(drive.id) != first


def test_a_map_of_every_drive_gives_each_home_half(tmp_path, store, both):
    moved, kept = (drives.clean_full(tmp_path).name for _ in range(2))
    before = both.area(WORLD, limit=10)
    move(both, moved)
    with (patch.object(layers, "points", wraps=layers.points) as folders,
          patch.object(fronts.survey_area, "area", wraps=fronts.survey_area.area) as database):
        found = both.area(WORLD, limit=10)
        assert folders.call_args.args[-1] == 5
        assert database.call_args.kwargs["limit"] == 5
        assert both.area(WORLD, session=moved, limit=10).total == before.total // 2
        assert database.call_args.kwargs["limit"] == 10
        both.area(WORLD, session=kept, limit=10)
        assert folders.call_args.args[-1] == 10
    assert (found.total, found.bounds) == (before.total, before.bounds)
    assert found.merged == found.total - len(found.points)
    assert {point.session for point in found.points} == {moved, kept}
    assert all(point.settled for point in found.points)
    assert sum(point.count for point in found.points) == found.total


@pytest.mark.parametrize("lat, lon, covered", [
    (10.0, 20.0, Bounds(10.0, -73.0, 40.0, 20.0)),
    (50.0, -100.0, Bounds(40.0, -100.0, 50.0, -73.0))])
def test_a_map_joins_what_the_two_homes_cover(tmp_path, store, both, lat, lon, covered):
    moved = drives.clean_full(tmp_path).name
    move(both, moved)
    id = drives.clean_full(tmp_path).name
    file = store.folder(id) / "observations.jsonl"
    rows = [json.loads(line) for line in file.read_bytes().splitlines()]
    file.write_text("".join(json.dumps(dict(row, lat=lat, lon=lon)) + "\n" for row in rows))
    assert both.area(WORLD, layers=frozenset({"wifi"})).bounds == covered
    assert both.area(Bounds(0, 0, 1, 1)) == Area((), 0, 0, None)


@pytest.mark.parametrize("others", [0, 1])
def test_a_drive_that_moves_during_a_map_question_is_counted_once(tmp_path, both, others):
    held, moving = (drives.clean_full(tmp_path).name for _ in range(2))
    for _ in range(others):
        drives.clean_full(tmp_path)
    move(both, held)
    before = both.area(WORLD)
    ask = fronts.survey_area.area

    def moves_first(survey, *args, **kwargs):
        # The import asks its own copy the same question, and that is no moment to start another.
        if survey is both.database and both.home(moving) is Home.FOLDER:
            move(both, moving)
        return ask(survey, *args, **kwargs)

    with patch.object(fronts.survey_area, "area", moves_first):
        found = both.area(WORLD)
    assert both.home(moving) is Home.DATABASE
    assert (found.total, found.bounds) == (before.total, before.bounds)
    assert sorted(map(repr, found.points)) == sorted(map(repr, before.points))


@pytest.mark.parametrize("limit", [1, 2, 3, 5])
def test_a_map_of_both_homes_keeps_to_its_limit(tmp_path, both, limit):
    moved, _ = (drives.clean_full(tmp_path).name for _ in range(2))
    before = both.area(WORLD, limit=limit)
    move(both, moved)
    found = both.area(WORLD, limit=limit)
    assert 1 <= len(found.points) <= limit
    assert (found.total, found.bounds) == (before.total, before.bounds)
    assert sum(point.count for point in found.points) == found.total
    assert found.merged == found.total - len(found.points)


@pytest.mark.parametrize("moment", ["after the folders", "before the database"])
def test_a_drive_that_moves_during_the_question_is_listed_once(tmp_path, both, moment):
    id = drives.clean_full(tmp_path).name
    first = moment == "after the folders"
    home = both.folders if first else both.database
    question = "list" if first else "sessions"
    listing = getattr(home, question)

    def moving():
        found = listing() if first else None
        if both.home(id) is Home.FOLDER:
            move(both, id)
        return found if first else listing()

    with patch.object(home, question, moving):
        assert [drive.id for drive in both.sessions()] == [id]
    assert both.home(id) is Home.DATABASE


def test_an_unreadable_folder_is_named_until_its_drive_has_moved(tmp_path, both):
    moved, broken = (drives.clean_full(tmp_path) for _ in range(2))
    move(both, moved.name)
    for path in (moved, broken):
        (path / "session.json").write_bytes(b"{")
    listed, unreadable = both.catalogue()
    assert [drive.id for drive in listed] == [moved.name]
    assert unreadable == {broken.name: "damaged"}


def test_sessions_of_both_homes_come_newest_first(tmp_path, store, both):
    made = [drives.clean_full(tmp_path).name for _ in range(4)]
    for later, id in enumerate(made):
        drive = store.load(id)
        store.save(replace(drive, started_at=drive.started_at + later))
    for id in made[::2]:
        move(both, id)
    assert [drive.id for drive in both.sessions()] == made[::-1]


def test_rows_of_a_drive_that_is_still_recording(store, tmp_path):
    drive = store.create("live", "now")
    store.append(drive.id, "track", [dict(n=n) for n in range(5200)])
    front = Front(store, None, "")
    assert front.page(drive.id, TRACK, 5000, 100) == Page(
        [dict(n=n) for n in range(5000, 5100)], 5100, 0)
    assert len(list(front.rows(drive.id, TRACK))) == 5200


def context(store):
    return SimpleNamespace(app_version="1", service={"drive_store": store}.get)


@pytest.mark.parametrize("fault", [SurveyUnavailable("damaged"), OSError("private path")])
def test_folders_still_read_where_the_database_does_not_open(tmp_path, store, monkeypatch, fault):
    monkeypatch.setattr(install, "drive_dir", lambda: tmp_path)
    monkeypatch.setattr(fronts, "open_survey", Mock(side_effect=fault))
    made = [make(tmp_path).name for make in STOPPED]
    front = fronts.build(context(store))
    assert front.database is None
    assert front.unavailable.endswith(".") and "private" not in front.unavailable
    for id in made:
        assert front.home(id) is Home.FOLDER
        assert front.session(id) == store.load(id)
        assert list(front.rows(id, ALERTS)) == whole(store, id, "alerts")
    assert front.sessions() == store.list()
    front.close()


def test_the_front_does_not_start_without_the_folders():
    with pytest.raises(RuntimeError):
        fronts.build(context(None))


def test_the_database_waits_until_it_is_asked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "drive_dir", lambda: tmp_path)
    real = {"src.core.drive.store", "src.core.drive.front"}
    monkeypatch.setattr("src.ui.web.field_wiring.import_module", lambda name: (
        import_module(name) if name in real else SimpleNamespace(build=lambda ctx: Mock())))
    ctx = FieldContext(
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        requires_csrf_header=lambda view: view, audit=Mock(), limited=Mock(), starting=Mock(),
        local_only=True, behind_proxy=False, load_settings=dict, patch_settings=Mock(),
        device_manager=None, event_bus=None, ingestor=None, gps_tracker=None, health=Mock(),
        vault=Mock(), work_dispatch=Mock(), app_version="test", hub=None,
    )
    register_field_routes(Flask(__name__), ctx)
    store = ctx.service("drive_store")
    assert ctx.loaded_service("survey") is None
    assert not list(tmp_path.rglob("survey*"))

    front = ctx.service("survey")
    assert front.folders is store and front.unavailable == ""
    assert (tmp_path / "survey" / "survey.db").is_file()
    ctx.stop_all()
    assert front.sessions() == []
    ctx.close_all()
    with pytest.raises(OSError):
        front.sessions()
