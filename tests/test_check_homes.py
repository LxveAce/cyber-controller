import json
from dataclasses import replace
from hashlib import sha256

import pytest

from src.core.drive.checks import homes, untouched
from src.core.drive.checks import pages as page_check
from src.core.drive.front import FilesNotHere, Front, Home, _places
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind
from src.core.field.streams import OBSERVATIONS, TRACK
from src.core.field.survey_area import Bounds
from src.core.geo import layers
from tests import drive_folders as drives
from tests.test_drive_report import sighting as imported
from tests.test_folder_checks import importer, protect, protection, stage
from tests.test_folder_import import wigle

__all__ = ["importer", "protection"]

STAGED = (drives.clean_representative, drives.clean_full, drives.part_removed,
          drives.damaged_middle, drives.missing_part_file, drives.missing_track, wigle,
          drives.refused_row, drives.crash_after_part_file, drives.crash_after_snapshots,
          drives.crash_after_journal, drives.crash_after_appends, drives.crash_after_manifest,
          drives.torn_partial, drives.torn_whole, drives.board_totals, drives.journal_not_json,
          drives.journal_conflict)
WORLD = Bounds(*layers.WORLD)
SOURCES = tuple(entry for entry in streams.declared()
                if entry.record is not None and getattr(entry, "of", None) is None)


def paired(importer, path):
    stage(importer, path)
    return importer._pair


def answers(front, id):
    session = front.session(id)
    kept = {entry.name: front.kept(id, entry) for entry in SOURCES}
    return dict(
        session=replace(session, next_part=session.next_index()),
        sessions=[drive.id for drive in front.sessions()],
        pages=[front.page(id, entry, after, limit) for entry in SOURCES
               for after in (0, 2, 1000) for limit in (1, 2000)],
        kept={name: (list(read), read.damaged, read.next_cursor) for name, read in kept.items()},
        parts=[list(front.rows(id, OBSERVATIONS, part=part.index)) for part in session.parts],
        area=[front.area(WORLD, session=session, limit=limit)
              for session in (None, id) for limit in (2000, 2)],
    )


@pytest.mark.parametrize("make", STAGED)
def test_the_two_homes_of_a_staged_drive_answer_alike(tmp_path, importer, make):
    path = make(tmp_path)
    with protect(path):
        pair = paired(importer, path)
        folder, copy = homes(pair)
        assert (folder.home(path.name), copy.home(path.name)) == (Home.FOLDER, Home.DATABASE)
        assert answers(folder, path.name) == answers(copy, path.name)
        assert folder.revision(path.name) == folder.revision(path.name)
        assert untouched.inventory(path, pair.staged.files) == ()


@pytest.mark.parametrize("make", STAGED)
def test_each_page_of_the_page_check_is_equal_through_the_homes(tmp_path, importer, make):
    path = make(tmp_path)
    pair = paired(importer, path)
    assert page_check.check(pair).differences == ()
    for front in homes(pair):
        for entry in SOURCES:
            for limit in (1, 2000, 4096):
                cursor = 0
                for page in page_check.iter_pages(pair.folder, entry.name, limit):
                    assert front.page(path.name, entry, cursor, limit) == page
                    cursor = page.next_cursor


def test_rows_only_the_journal_had_are_in_both(tmp_path, importer):
    path = drives.crash_after_journal(tmp_path)
    pair = paired(importer, path)
    saved = SessionStore(tmp_path).read(path.name, "observations", 0, 100).rows
    for front in homes(pair):
        assert len(list(front.rows(path.name, OBSERVATIONS))) == len(saved) + 1
        assert front.session(path.name).state == "incomplete"


def test_a_change_to_the_copy_alone_shows(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    pair = paired(importer, path)
    folder, copy = homes(pair)
    before = answers(folder, path.name)
    row = next(folder.rows(path.name, TRACK))
    pair.staged.store.append(path.name, TRACK, [TRACK.record.from_json(dict(row, lat=1.0))])
    pair.staged.store.rename(path.name, "renamed")
    changed = answers(copy, path.name)
    assert answers(folder, path.name) == before
    assert {name for name in before if before[name] != changed[name]} == {
        "session", "pages", "kept"}


def test_neither_home_answers_for_the_other(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    other = drives.clean_full(tmp_path)
    folder, copy = homes(paired(importer, path))
    for front in (folder, copy):
        assert [drive.id for drive in front.sessions()] == [path.name]
        assert front.catalogue()[1] == {}
        with pytest.raises(FileNotFoundError, match="^unknown session$"):
            front.session(other.name)
    assert folder.database is None
    monkeypatch.setattr(copy.database, "revision", lambda id: (_ for _ in ()).throw(
        FileNotFoundError("unknown session")))
    with pytest.raises(FileNotFoundError, match="^unknown session$"):
        copy.session(path.name)


def test_the_folder_home_can_find_one_device(tmp_path, importer):
    path = drives.torn_partial(tmp_path)
    folder, _ = homes(paired(importer, path))
    rows = list(folder.rows(path.name, OBSERVATIONS))
    address = rows[1]["address"]
    found = list(folder.folders.lines_with(path.name, "observations", (address.lower().encode(),)))
    assert found == [(1, rows[1])]
    assert json.dumps(rows[1]).count(address) == 1


@pytest.mark.parametrize("make", [drives.clean_full, drives.damaged_middle])
def test_the_folder_home_opens_the_files_the_store_does(tmp_path, importer, make):
    path = make(tmp_path)
    store = importer.store
    source = store.add_original(path.name, "upload.csv", b"one\n")
    (path / "originals" / "unlisted.csv").write_bytes(b"two\n")
    store.save(replace(store.load(path.name), files=(source,)))
    folder, copy = homes(paired(importer, path))
    for group, name in (("originals", "upload.csv"), ("parts", "part-00001.jsonl")):
        assert folder.read_file(path.name, group, name) == store.read_file(path.name, group, name)
        with pytest.raises(FilesNotHere):
            copy.read_file(path.name, group, name)
    for group, name in (("originals", "unlisted.csv"), ("exports", "upload.csv")):
        with pytest.raises(FileNotFoundError, match="^unknown session file$"):
            folder.read_file(path.name, group, name)


def test_a_part_is_numbered_from_the_journal_too(tmp_path, importer):
    path = drives.crash_after_journal(tmp_path)
    for front in homes(paired(importer, path)):
        assert [[one.ord for one in front.kept(path.name, OBSERVATIONS, part=part)]
                for part in (1, 2)] == [[1, 2], [3]]


def mixed(tmp_path, change=lambda row: row):
    """Two recorder parts of two rows, then an imported file. Its count runs over them all."""
    path = drives.clean_full(tmp_path)
    store = SessionStore(tmp_path)
    session = store.load(path.name)
    store.append(path.name, "observations", [imported(), imported(2)])
    parts = []
    for part in session.parts:
        file = path / part.filename
        file.write_bytes(b"".join(map(changed(change), file.read_bytes().splitlines())))
        parts.append(replace(part, bytes=file.stat().st_size,
                             sha256=sha256(file.read_bytes()).hexdigest()))
    file = path / "observations.jsonl"
    file.write_bytes(b"".join(map(changed(change), file.read_bytes().splitlines())))
    store.save(replace(session, parts=(*parts, DrivePart(
        3, "3.csv", FileKind.WIGLE, 6, 0, None, "complete", 1200))))
    return path


def changed(change):
    return lambda line: json.dumps(change(json.loads(line))).encode() + b"\n"


def of_part(front, id, part):
    kept = front.kept(id, OBSERVATIONS, part=part)
    records = front.records(id, OBSERVATIONS, part=part)
    found = list(kept)
    assert ([one.record for one in found], kept.damaged) == (list(records), records.damaged)
    after, paged = 0, []
    while page := list(read := front.kept(id, OBSERVATIONS, after, 1, part=part)) or read.damaged:
        paged += page if isinstance(page, list) else []
        after = read.next_cursor
    assert paged == found
    return [(one.ord, one.row) for one in found], kept.damaged, list(
        front.rows(id, OBSERVATIONS, part=part))


def without_number(row):
    return dict(row, seq=None)


FAULTS = {
    "not text": lambda line: [b"\xff\n"],
    "empty": lambda line: [b"\n"],
    "cut": lambda line: [line[:len(line) // 2] + b"\n"],
    "a list": lambda line: [b"[" + line[:-1] + b"]\n"],
    "one more": lambda line: [b"\xff\n", line],
    "two more": lambda line: [line[:9] + b"\n", b"{\n", line],
    "refused": lambda line: [changed(lambda row: dict(row, rssi=1))(line)],
    "no number": lambda line: [changed(without_number)(line)],
    "no such number": lambda line: [changed(lambda row: dict(row, seq="x"))(line)],
    "number zero": lambda line: [changed(lambda row: dict(row, seq=0))(line)],
    "not ended": lambda line: [line[:-1]],
}


@pytest.mark.parametrize("numbered", [True, False])
@pytest.mark.parametrize("fault, at", [
    (fault, at) for fault in FAULTS for at in range(6) if fault != "not ended" or at == 5])
def test_a_bad_line_is_the_same_to_every_reader_of_a_part(
        tmp_path, importer, fault, at, numbered):
    path = mixed(tmp_path, dict if numbered else without_number)
    file = path / "observations.jsonl"
    lines = file.read_bytes().splitlines(keepends=True)
    bad = FAULTS[fault](lines[at])
    file.write_bytes(b"".join([*lines[:at], *bad, *lines[at + 1:]]))
    folder, copy = homes(paired(importer, path))
    for part in (1, 2, 3):
        assert of_part(folder, path.name, part) == of_part(copy, path.name, part)

    real = Front(importer.store, None, "")
    assert of_part(real, path.name, 3) == of_part(copy, path.name, 3)
    places = [number + (len(bad) - 1) * (number > at) for number in range(1, 5)]
    for part in (1, 2):
        rows = [json.loads(line) for line in
                (path / f"part-0000{part}.jsonl").read_bytes().splitlines()]
        assert of_part(real, path.name, part) == (
            list(zip(places[part * 2 - 2:part * 2], rows)), 0, rows)


@pytest.mark.parametrize("fault, at", [
    (fault, at) for fault in FAULTS for at in range(4) if fault != "not ended" or at == 3])
def test_a_bad_line_is_the_same_to_every_reader_of_an_imported_file(tmp_path, importer, fault, at):
    path = wigle(tmp_path)
    file = path / "observations.jsonl"
    lines = file.read_bytes().splitlines(keepends=True)
    file.write_bytes(b"".join([*lines[:at], *FAULTS[fault](lines[at]), *lines[at + 1:]]))
    folder, copy = homes(paired(importer, path))
    found = [of_part(copy, path.name, part) for part in (1, 2)]
    assert any(rows for _, _, rows in found)
    for front in (folder, Front(importer.store, None, "")):
        assert [of_part(front, path.name, part) for part in (1, 2)] == found


def test_a_row_that_repeats_an_earlier_one_is_found_where_that_one_is_damaged():
    one, other = {"heard_at": 1.0, "name": "a"}, {"heard_at": 2.0, "name": "b"}
    rows = [one, other, one]
    assert _places(rows, 1, enumerate([None, other, one], 1)) == [1, 2, 3]
    assert _places(rows, 1, enumerate([one, None, other, one], 1)) == [1, 3, 4]


@pytest.mark.parametrize("change", [
    without_number,
    lambda row: dict(row, seq=None, heard_at=1700000000.0, address="02:00:00:00:00:01")])
def test_rows_without_numbers_stand_where_the_stream_has_them(tmp_path, importer, change):
    path = mixed(tmp_path, change)
    for front in (Front(importer.store, None, ""), *homes(paired(importer, path))):
        assert [[one.ord for one in front.kept(path.name, OBSERVATIONS, part=part)]
                for part in (1, 2, 3)] == [[1, 2], [3, 4], [5, 6]]


@pytest.mark.parametrize("numbered", [True, False])
@pytest.mark.parametrize("gone", [{0}, {1}, {2}, {3}, {0, 1}, {1, 2}, {0, 2, 3}])
def test_lines_missing_from_the_stream_cost_a_part_no_row(tmp_path, importer, gone, numbered):
    path = mixed(tmp_path, dict if numbered else without_number)
    file = path / "observations.jsonl"
    lines = file.read_bytes().splitlines(keepends=True)
    file.write_bytes(b"".join(line for at, line in enumerate(lines) if at not in gone))
    front = Front(importer.store, None, "")
    for part in (1, 2):
        kept, damaged, rows = of_part(front, path.name, part)
        assert ([row for _, row in kept], damaged) == (rows, 0)
        assert len(rows) == 2
