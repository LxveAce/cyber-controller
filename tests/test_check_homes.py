import json
from dataclasses import replace

import pytest

from src.core.drive.checks import homes, untouched
from src.core.drive.checks import pages as page_check
from src.core.drive.front import FilesNotHere, Home
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.streams import OBSERVATIONS, TRACK
from src.core.field.survey_area import Bounds
from src.core.geo import layers
from tests import drive_folders as drives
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
