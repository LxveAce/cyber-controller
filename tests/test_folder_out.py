import errno
import json
import os
import shutil
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.core.drive import recorder
from src.core.drive.checks import Comparison, parts
from src.core.drive.folder_out import DriveChanged, rebuild, write_folder
from src.core.drive.legacy_folder import (
    ROW_FILES,
    FolderUnreadable,
    file_lines,
    old_page,
    read_folder,
)
from src.core.drive.store import SessionStore
from src.core.field import files, streams
from src.core.field.lines import Line
from src.core.field.source import FileKind
from src.core.field.survey_keep import KeepError, admit_from, receipt
from src.core.field.survey_rows import Batch, PartWrite
from src.core.field.surveydb import open_survey
from tests import drive_folders as drives
from tests.test_field_scaffold import assert_owner_only
from tests.test_survey_keep import NOW, PAGED, agreed, projected, staged_folder
from tests.test_surveydb_write import ap, database, fix, make, plane, raw

UNCHANGED = {
    drives.clean_representative: 6, drives.clean_full: 6, drives.crash_after_part_file: 6,
    drives.crash_after_snapshots: 6, drives.crash_after_appends: 6, drives.crash_after_manifest: 6,
    drives.damaged_middle: 6, drives.part_removed: 6, drives.missing_track: 5,
    drives.journal_not_json: 6, drives.missing_part_file: 6,
}
RECOVERED = (
    drives.crash_after_journal, drives.torn_partial, drives.journal_conflict,
    drives.board_totals, drives.torn_whole,
)
ROW_NAMES = {f"{name}.jsonl" for name in ROW_FILES}


@pytest.fixture
def survey(tmp_path):
    home = tmp_path / "drive"
    home.mkdir()
    with closing(open_survey(home, app_version="2.1.0")) as store:
        yield store


def admit(survey, path, *, damaged=False):
    scratch = survey.folder / "staging"
    scratch.mkdir()
    with closing(open_survey(scratch, app_version="2.1.0")) as staging:
        folder = read_folder(path)
        staged = staged_folder(survey, staging, folder)
        if damaged:
            result = parts.check(Comparison(folder, projected(folder), staged))
            assert [(d.file, d.line) for d in result.differences] == [("part-1", 2)]
        # Seven comparisons are still pending, so only this test agreement can admit a drive.
        return admit_from(survey, agreed(staged))


def snapshot(path):
    if not path.exists():
        return None
    return {p.relative_to(path): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in (path, *path.rglob("*"))}


def source(survey, id, original):
    return (sha256(database(survey.folder).read_bytes()).digest(), survey.revision(id),
            receipt(survey, id), snapshot(original))


def pages(survey, folder, name, *, gap=None):
    for limit in (1, 2, 2000, 4096):
        old = new = 0
        while True:
            left = old_page(folder, name, old, limit)
            right = survey.page(folder.manifest.id, streams.stream(name), new, limit)
            assert (left.rows, left.dropped) == (right.rows, right.dropped)
            if gap is None:
                assert left.next_cursor == right.next_cursor
            if not left.rows and not left.dropped:
                assert (left.next_cursor, right.next_cursor) == (old, new)
                break
            assert left.next_cursor > old and right.next_cursor > new
            old, new = left.next_cursor, right.next_cursor
        if gap is not None:
            assert (old, new) == gap


def written(tmp_path, survey, id, original=None):
    old = SessionStore(tmp_path / "copy")
    original = original or survey.folder / "sessions" / id
    before = source(survey, id, original)
    write_folder(survey, id, old.root / "sessions")
    assert source(survey, id, original) == before
    folder = read_folder(old.folder(id))
    manifest = survey.session(id)
    assert folder.manifest == old.load(id) == manifest
    assert not folder.interrupted
    encoded = json.dumps(manifest.to_json(), ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode()
    assert (folder.path / "session.json").read_bytes() == encoded
    assert not (folder.path / "journal.json").exists()
    assert not (folder.path / "originals").exists()
    assert not (folder.path / "exports").exists()
    before = snapshot(folder.path)
    recorder.recover(old, id, restore_parts=True)
    assert snapshot(folder.path) == before
    old.recover_interrupted(recorder.recover)
    assert snapshot(folder.path) == before
    return old, folder


def check_readers(survey, old, folder, *, damaged=False):
    id = folder.manifest.id
    for name in PAGED:
        pages(survey, folder, name)
    assert list(file_lines(folder, "evidence")) == list(survey.lines(id, streams.EVIDENCE))
    for part in folder.manifest.parts:
        path = folder.path / part.filename
        if part.kind != FileKind.CC_JSON:
            assert not path.exists()
            continue
        rows = list(survey.rows(id, streams.OBSERVATIONS, part=part.index))
        if damaged and part.index == 1:
            # Forced admission cannot put the lost second observation back into the part.
            assert len(rows) == 1 and part.rows == 2
            data = path.read_bytes()
            assert [json.loads(data)] == rows
            line, = survey.lines(id, streams.OBSERVATIONS, part=part.index)
            assert data == line.text.encode() + b"\n"
            assert len(data) < part.bytes and sha256(data).hexdigest() != part.sha256
            with pytest.raises(ValueError, match="Incomplete drive part"):
                old.part_rows(id, part)
        elif part.state == "complete":
            data = path.read_bytes()
            assert (len(data), sha256(data).hexdigest()) == (part.bytes, part.sha256)
            assert old.part_rows(id, part) == rows
        else:
            assert path.exists() == bool(rows)
            if rows:
                assert [json.loads(line) for line in path.read_bytes().splitlines()] == rows


def test_a_written_folder_opens_in_the_older_reader(tmp_path, survey):
    drive = make(survey, name="Café")
    saved = survey.flush(Batch(
        drive.id, None, state="stopped", stopped_at=drive.started_at,
        parts=[PartWrite(1, rows=[ap()], created_at=1, closes="complete"),
               PartWrite(2, created_at=2, closes="complete"),
               PartWrite(3, created_at=3, closes="incomplete")],
        rows={streams.TRACK: [fix(n) for n in range(4101)],
              streams.EVIDENCE: [{"id": "private"}]})).session
    old, folder = written(tmp_path, survey, drive.id)
    assert folder.manifest == saved
    assert len(list(survey.lines(drive.id, streams.TRACK))) == 4101
    assert_owner_only(folder.path / "evidence.jsonl")
    check_readers(survey, old, folder)


@pytest.mark.parametrize("fixture", UNCHANGED)
def test_unchanged_row_files_match_their_receipts(tmp_path, survey, fixture):
    path = fixture(tmp_path / "old")
    damaged = fixture is drives.damaged_middle
    drive = admit(survey, path, damaged=damaged)
    old, folder = written(tmp_path, survey, drive.id, path)
    stamps = {f.name: f for f in receipt(survey, drive.id).files if f.name in ROW_NAMES}
    found = {f.name: f for f in folder.files if f.name in ROW_NAMES}
    assert len(UNCHANGED) == 11 and sum(UNCHANGED.values()) == 65
    assert len(stamps) == UNCHANGED[fixture]
    assert found.keys() == stamps.keys()
    for name, stamp in stamps.items():
        assert (folder.path / name).read_bytes() == (path / name).read_bytes()
        file = found[name]
        assert (file.size, file.sha256, file.lines, file.damaged, file.torn) == (
            stamp.size, stamp.sha256, stamp.lines, stamp.damaged, stamp.torn)
    check_readers(survey, old, folder, damaged=damaged)


@pytest.mark.parametrize("fixture", RECOVERED)
def test_interrupted_rows_match_recovery_except_the_duplicate(tmp_path, survey, fixture):
    path = fixture(tmp_path / "old")
    drive = admit(survey, path)
    old, folder = written(tmp_path, survey, drive.id, path)
    recovered = SessionStore(tmp_path / "recovered")
    shutil.copytree(path, recovered.folder(drive.id))
    with patch("time.time", return_value=NOW):
        recorder.recover(recovered, drive.id)
    comparison = recovered.folder(drive.id)
    names = {p.name for p in comparison.iterdir()} & ROW_NAMES
    assert len(RECOVERED) == 5 and len(names) * len(RECOVERED) == 30
    assert {f.name for f in folder.files} & ROW_NAMES == names
    for name in names:
        expected = (comparison / name).read_bytes()
        if fixture is drives.torn_whole and name == "observations.jsonl":
            lines = expected.splitlines(keepends=True)
            assert lines[2] == lines[3]
            lines[2] = b"!" + lines[2]
            expected = b"".join(lines)
        assert (folder.path / name).read_bytes() == expected
    check_readers(survey, old, folder)


@pytest.mark.parametrize(("fixture", "reason"), [
    (drives.missing_manifest, "session.json is missing or unreadable"),
    (drives.journal_link, "unexpected link at journal.json"),
])
def test_unreadable_folders_cannot_be_admitted(tmp_path, survey, fixture, reason):
    path = fixture(tmp_path / "old")
    with pytest.raises(FolderUnreadable) as caught:
        admit(survey, path)
    assert caught.value.reason == reason


def test_imported_wigle_needs_part_numbers_from_one(tmp_path, survey):
    path = drives.imported_wigle(tmp_path / "old")
    with pytest.raises(KeepError) as caught:
        admit(survey, path)
    diff = caught.value.difference
    assert (diff.check, diff.file) == ("parts", "part-0")


def test_wigle_metadata_survives_without_side_files(tmp_path, survey):
    store = SessionStore(tmp_path / "old")
    path = drives.imported_wigle(store.root)
    drive = store.load(path.name)
    parts = tuple(replace(part, index=i) for i, part in enumerate(drive.parts, 1))
    store.save(replace(drive, parts=parts))
    admit(survey, path)
    old, folder = written(tmp_path, survey, drive.id, path)
    assert folder.manifest.parts == parts
    check_readers(survey, old, folder)


def test_appends_keep_a_torn_tail_and_an_empty_file(tmp_path, survey):
    path = drives.clean_full(tmp_path / "old")
    data = b' \t{"id":"one"}  \r\n\xff\r\n{"id":"end"}'
    (path / "evidence.jsonl").write_bytes(data)
    (path / "mesh_packets.jsonl").write_bytes(b"")
    drive = admit(survey, path)
    survey.append(drive.id, streams.TRACK, [fix(1), fix(2)])
    old, folder = written(tmp_path, survey, drive.id, path)
    assert (folder.path / "mesh_packets.jsonl").read_bytes() == b""
    evidence = folder.path / "evidence.jsonl"
    assert evidence.read_bytes() == data
    assert_owner_only(evidence)
    check_readers(survey, old, folder)


def test_dropped_key_leaves_a_gap_only_in_the_database(tmp_path, survey):
    id = make(survey).id
    survey.flush(Batch(id, None, tables={streams.AIRCRAFT: [plane(n) for n in "ABC"]}))
    survey.flush(Batch(id, None, dropped={streams.AIRCRAFT: ["B"]}, state="stopped"))
    _, folder = written(tmp_path, survey, id)
    pages(survey, folder, "aircraft", gap=(2, 3))


def test_held_part_leaves_a_gap_only_in_the_database(tmp_path, survey):
    id = make(survey).id
    survey.flush(Batch(id, None, state="stopped", parts=[
        PartWrite(n, rows=[ap(n), ap(n)], created_at=n, closes="complete") for n in (1, 2, 3)]))
    with closing(raw(survey.folder)) as db:
        db.execute("UPDATE part SET held = idx = 2")
    _, folder = written(tmp_path, survey, id)
    assert (folder.path / "part-00002.jsonl").read_bytes() == b""
    pages(survey, folder, "observations", gap=(4, 6))


def test_rebuild_looks_ahead_only_at_a_torn_line():
    def lines():
        yield Line(1, " {} \r")
        assert received == [b" {} \r\n"]
        yield Line(2, None, b"\xff")
        yield Line(3, None, b"[]", False)
        yield Line(4, None, b"{}", False)
        yield Line(5, None, b'{"end":1}', False)

    received = []
    survey = Mock()
    survey.lines.return_value = lines()
    chunks = rebuild(survey, "saved", "track.jsonl")
    survey.lines.assert_not_called()
    for chunk in chunks:
        received.append(chunk)
    assert received == [b" {} \r\n", b"\xff\n", b"[]\n", b"!{}\n", b'{"end":1}']
    survey.lines.assert_called_once_with("saved", streams.TRACK)


@pytest.fixture
def original(tmp_path, survey):
    path = drives.clean_full(tmp_path / "old")
    (path / "evidence.jsonl").write_bytes(b'{"id":"private"}\n')
    admit(survey, path)
    return path


@pytest.mark.parametrize(("case", "error", "message"), [
    ("missing", FileNotFoundError, "unknown session"),
    ("running", ValueError, "finish recording before writing this drive as a folder"),
    ("occupied", ValueError, "the folder to write into has to be empty"),
    ("file", ValueError, "the folder to write into has to be empty"),
    ("inside", ValueError, "a drive is not written into the app's own storage"),
    ("nested", ValueError, "a drive is not written into another drive's folder"),
])
def test_refused_before_writing(tmp_path, survey, original, case, error, message):
    target = tmp_path / "target"
    id = original.name
    if case == "missing":
        id = "../unknown"
    if case == "running":
        id = make(survey).id
    if case in ("missing", "running", "occupied"):
        target = survey.folder / "occupied"
        target.mkdir()
        (target / "session.json").write_bytes(b"mine")
    if case == "file":
        target.write_bytes(b"mine")
    if case == "inside":
        target = survey.folder / "sessions" / "copy"
    if case == "nested":
        target = original / "more" / "copies"
    before = source(survey, original.name, original)
    contents = snapshot(target)
    with pytest.raises(error) as caught:
        write_folder(survey, id, target)
    assert str(caught.value) == message
    assert snapshot(target) == contents
    assert source(survey, original.name, original) == before


@pytest.mark.parametrize("name", [
    "../x.jsonl", "session.json", "part-00001.jsonl", "part-00002.jsonl",
    "part-00000.jsonl/../x.jsonl",
])
def test_rebuild_refuses_unknown_files(survey, original, name):
    id = make(survey).id
    if name == "part-00002.jsonl":
        survey.flush(Batch(id, None, state="stopped", parts=[
            PartWrite(1, created_at=1, closes="complete"),
            PartWrite(2, created_at=2, kind=FileKind.WIGLE)]))
    before = source(survey, original.name, original)
    with patch.object(survey, "lines") as lines, patch.object(
            survey, "session", wraps=survey.session) as session:
        with pytest.raises(ValueError, match="^unknown drive file$"):
            list(rebuild(survey, id, name))
        lines.assert_not_called()
        if name not in ("part-00001.jsonl", "part-00002.jsonl"):
            session.assert_not_called()
    assert source(survey, original.name, original) == before


@pytest.mark.parametrize("name", ["track.jsonl", "part-00001.jsonl"])
def test_rebuild_needs_a_known_drive(survey, name):
    with pytest.raises(FileNotFoundError):
        list(rebuild(survey, "missing", name))


def link_to(link, directory):
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(directory), str(link))
        else:
            link.symlink_to(directory, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Cannot make a directory link: {exc}")


def test_follow_the_link_before_judging_the_destination(tmp_path, survey, original):
    before = source(survey, original.name, original)
    link = tmp_path / "redirected"
    link_to(link, survey.folder)
    with pytest.raises(ValueError, match="a drive is not written into the app's own storage"):
        write_folder(survey, original.name, link / "sub" / "copy")
    assert not (survey.folder / "sub").exists()
    assert source(survey, original.name, original) == before

    documents = tmp_path / "documents"
    documents.mkdir()
    outside = tmp_path / "outside"
    link_to(outside, documents)
    write_folder(survey, original.name, outside / "copy")
    assert read_folder(documents / "copy" / original.name).manifest == survey.session(original.name)
    assert source(survey, original.name, original) == before


@pytest.mark.parametrize("existing", [True, False])
def test_another_writers_drive_is_left_alone(tmp_path, survey, original, existing, monkeypatch):
    target = tmp_path / "target"
    if existing:
        target.mkdir()
    folder = target / original.name
    before = source(survey, original.name, original)
    mkdir = Path.mkdir
    other = {}

    def compete(path, *args, **kwargs):
        if path == folder:
            mkdir(folder)
            (folder / "mine").write_bytes(b"other")
            other.update(snapshot(target))
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", compete)
    with pytest.raises(FileExistsError) as caught:
        write_folder(survey, original.name, target)
    assert str(target) not in str(caught.value)
    assert other and snapshot(target) == other
    assert source(survey, original.name, original) == before


@pytest.mark.parametrize("existing", [True, False])
def test_a_save_during_the_copy_leaves_only_that_save(tmp_path, survey, original, existing):
    id = original.name
    target = tmp_path / "target"
    if existing:
        target.mkdir()
    before = source(survey, id, original)
    private = files.atomic_write_private
    saved = []

    def save(path, data):
        private(path, data)
        assert survey.append(id, streams.TRACK, [fix(77)]) == 1
        saved.append(source(survey, id, original))

    with patch.object(files, "atomic_write_private", save), pytest.raises(DriveChanged):
        write_folder(survey, id, target)
    assert saved == [source(survey, id, original)]
    assert saved[0][1] == before[1] + 1 and saved[0][2:] == before[2:]
    assert target.exists() == existing
    assert not existing or not list(target.iterdir())


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize(("failure", "role"), [
    ("third", "mesh packets file"), ("private", "evidence file"),
    ("publish", "drive manifest"), ("sync", "drive manifest"),
])
def test_failed_write_leaves_nothing(tmp_path, survey, original, failure, role, existing):
    target = tmp_path / "outside" / "target"
    if existing:
        target.mkdir(parents=True)
    before = source(survey, original.name, original)
    error = OSError(errno.ENOSPC, "private row", str(target))
    sync = os.fsync
    writes = []

    def fail_third(fd):
        writes.append(fd)
        if len(writes) == 3:
            raise error
        sync(fd)

    move = files.move_new

    def fail_manifest(temp, final):
        if final.name == "session.json":
            raise error
        move(temp, final)

    if failure == "third":
        fault = patch.object(os, "fsync", fail_third)
    elif failure == "publish":
        fault = patch.object(files, "move_new", fail_manifest)
    else:
        method = {"private": "atomic_write_private", "sync": "sync_folder"}
        fault = patch.object(files, method[failure], side_effect=error)
    with fault, pytest.raises(OSError) as caught:
        write_folder(survey, original.name, target)
    assert caught.value.errno == errno.ENOSPC and role in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert str(target) not in str(caught.value) and "private row" not in str(caught.value)
    assert target.exists() == existing
    assert target.parent.exists() == existing
    assert not existing or not list(target.iterdir())
    assert source(survey, original.name, original) == before


def test_manifest_is_published_last(tmp_path, survey, original, monkeypatch):
    target = tmp_path / "copy"
    folder = target / original.name
    before = source(survey, original.name, original)
    move = files.move_new
    published = []

    def publish(temp, final):
        assert temp.parent == folder and not final.exists()
        with pytest.raises(FolderUnreadable):
            read_folder(folder)
        if final == folder / "session.json":
            published.append({p.name for p in folder.iterdir() if p != temp})
        move(temp, final)

    monkeypatch.setattr(files, "move_new", publish)
    write_folder(survey, original.name, target)
    assert published == [ROW_NAMES | {"part-00001.jsonl", "part-00002.jsonl"}]
    assert {p.name for p in folder.iterdir()} == published[0] | {"session.json"}
    assert source(survey, original.name, original) == before


@pytest.mark.parametrize("name", ["track.jsonl", "evidence.jsonl", "session.json"])
def test_a_competing_file_is_neither_replaced_nor_removed(tmp_path, survey, original, name):
    target = tmp_path / "copy"
    folder = target / original.name
    before = source(survey, original.name, original)
    mkdir = Path.mkdir

    def compete(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path == folder and not kwargs.get("exist_ok"):
            (path / name).write_bytes(b"mine")

    with patch.object(Path, "mkdir", compete), pytest.raises(FileExistsError):
        write_folder(survey, original.name, target)
    assert list(folder.iterdir()) == [folder / name]
    assert (folder / name).read_bytes() == b"mine"
    assert source(survey, original.name, original) == before


def test_cleanup_leaves_a_file_replaced_by_someone_else(tmp_path, survey, original):
    target = tmp_path / "copy"
    folder = target / original.name
    before = source(survey, original.name, original)
    other = tmp_path / "other"
    other.write_bytes(b"mine")

    def interrupted(temp, final):
        other.replace(folder / "track.jsonl")
        raise OSError("interrupted")

    with patch.object(files, "move_new", interrupted), pytest.raises(OSError):
        write_folder(survey, original.name, target)
    assert list(folder.iterdir()) == [folder / "track.jsonl"]
    assert (folder / "track.jsonl").read_bytes() == b"mine"
    assert source(survey, original.name, original) == before


def test_private_write_cannot_replace_a_late_arrival(tmp_path, survey, original):
    target = tmp_path / "copy"
    evidence = target / original.name / "evidence.jsonl"
    before = source(survey, original.name, original)
    private = files.atomic_write_private

    def compete(path, data):
        evidence.write_bytes(b"mine")
        private(path, data)

    with patch.object(files, "atomic_write_private", compete), pytest.raises(FileExistsError):
        write_folder(survey, original.name, target)
    assert list(evidence.parent.iterdir()) == [evidence]
    assert evidence.read_bytes() == b"mine"
    assert source(survey, original.name, original) == before
