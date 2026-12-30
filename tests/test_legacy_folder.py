import builtins
import json
import shutil
import stat
import sys
from copy import copy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.core.drive.exports import _wigle
from src.core.drive.front import Front
from src.core.drive.legacy_folder import (
    RECOVERED,
    ROW_FILES,
    FolderUnreadable,
    file_lines,
    old_page,
    part_of,
    read_folder,
    recovered_manifest,
    recovered_rows,
)
from src.core.drive.recorder import recover
from src.core.drive.service import _finished_files, saved_boards
from src.core.drive.store import SessionStore
from src.core.field.drive import DriveWarning
from src.core.field.lines import Line
from src.core.field.observation import Observation
from src.core.field.source import FileKind
from src.core.field.streams import OBSERVATIONS
from tests import drive_folders as drives

CLEAN = (drives.clean_representative, drives.clean_full, drives.damaged_middle,
         drives.part_removed, drives.imported_wigle, drives.missing_part_file, drives.missing_track)
INTERRUPTED = (
    drives.crash_after_part_file, drives.crash_after_snapshots, drives.crash_after_journal,
    drives.crash_after_appends, drives.crash_after_manifest, drives.torn_partial,
    drives.torn_whole, drives.journal_conflict, drives.journal_not_json, drives.board_totals,
)
STREAMS = ("observations", "track", "mesh_packets", "alerts", "aircraft", "mesh_nodes")
NOW = 1700001000.0


def _snapshot(path):
    return {p.relative_to(path).as_posix(): (p.read_bytes(), p.stat().st_size, p.stat().st_mtime_ns)
            for p in path.rglob("*") if p.is_file()}


def _copy_and_recover(path):
    store = SessionStore(path.parent.parent / "copy")
    shutil.copytree(path, store.root / "sessions" / path.name)
    with patch("time.time", return_value=NOW):
        manifest = recover(store, path.name)
    return store, manifest


def _with_journal_copy(folder, store, reason="The journal could not be read."):
    # A read-only projection cannot promise a backup. Only recovery writes it.
    manifest = recovered_manifest(folder, now=NOW)
    backup = store.session_dir(folder.manifest.id) / "journal.1.bak"
    assert backup.read_bytes() == (folder.path / "journal.json").read_bytes()
    text = reason + " The original journal is saved as a .bak file in this drive folder."
    notice = DriveWarning("storage", text, NOW, False, True)
    return replace(manifest, warnings=(*manifest.warnings, notice))


@pytest.mark.parametrize(("manifest_mark", "journal_mark"), [(5, 3), (3, 5)])
def test_recovery_keeps_the_higher_next_part(tmp_path, manifest_mark, journal_mark):
    path = drives.crash_after_journal(tmp_path)
    store = SessionStore(tmp_path)
    store.save(replace(store.load(path.name), next_part=manifest_mark))
    journal = path / "journal.json"
    record = json.loads(journal.read_bytes())
    record["session"]["next_part"] = journal_mark
    journal.write_text(json.dumps(record), encoding="utf-8")

    projected = recovered_manifest(read_folder(path), now=NOW)
    assert projected.next_part == 5
    _, recovered = _copy_and_recover(path)
    assert recovered == projected


def test_torn_whole_object_is_shown_once_from_the_journal(tmp_path):
    path = drives.torn_whole(tmp_path)
    copy, _ = _copy_and_recover(path)
    rows = copy.read(path.name, "observations", 0, 10).rows
    assert [r["seq"] for r in rows] == [1, 2, 3, 3]
    page = old_page(read_folder(path), "observations", 0, 10)
    assert [r["seq"] for r in page.rows] == [1, 2, 3]
    assert (page.next_cursor, page.dropped) == (4, 1)


def test_second_stream_conflict_keeps_only_observations_and_original_manifest(tmp_path):
    path = drives.journal_conflict(tmp_path)
    folder = read_folder(path)
    assert len(recovered_rows(folder, "observations")) == 1
    assert recovered_rows(folder, "alerts") == ()
    assert recovered_rows(folder, "mesh_packets") == recovered_rows(folder, "track") == ()
    assert recovered_manifest(folder, now=NOW).parts == folder.manifest.parts


def _exercise(folder):
    select = part_of(folder)
    for name in STREAMS:
        old_page(folder, name, 0, 2000)
    for name in ROW_FILES:
        recovered_rows(folder, name)
        for line in file_lines(folder, name):
            if name == "observations":
                select(line)
    recovered_manifest(folder, now=NOW)


@pytest.mark.parametrize("make", CLEAN + INTERRUPTED)
def test_reader_preserves_every_byte_size_and_mtime(tmp_path, make):
    path = make(tmp_path)
    before = _snapshot(path)
    folder = read_folder(path)
    _exercise(folder)
    after = _snapshot(path)
    assert after.keys() == before.keys()
    for name, (data, size, modified) in before.items():
        assert after[name][0] == data, name
        assert after[name][1:] == (size, modified), name


@pytest.mark.parametrize("make", CLEAN + INTERRUPTED)
def test_every_open_under_drive_is_read_only(tmp_path, make, monkeypatch):
    path = make(tmp_path)

    def guarded(opener):
        def check(file, mode="r", *args, **kwargs):
            if isinstance(file, (str, Path)) and Path(file).is_relative_to(path):
                assert mode in ("r", "rb", "rt"), (file, mode)
            return opener(file, mode, *args, **kwargs)
        return check

    monkeypatch.setattr(builtins, "open", guarded(builtins.open))
    monkeypatch.setattr(Path, "open", guarded(Path.open))
    folder = read_folder(path)
    _exercise(folder)


@pytest.mark.parametrize("make", CLEAN + INTERRUPTED)
def test_inventory_and_physical_lines_round_trip(tmp_path, make):
    path = make(tmp_path)
    before = _snapshot(path)
    folder = read_folder(path)
    assert folder.path == path
    assert folder.interrupted == (make in INTERRUPTED)
    assert folder.manifest == SessionStore(tmp_path).load(path.name)
    assert [entry.name for entry in folder.files] == sorted(before)
    assert ROW_FILES == (*STREAMS, "evidence")
    assert RECOVERED == ("observations", "alerts", "mesh_packets", "track")
    files = {entry.name: entry for entry in folder.files}
    for name, entry in files.items():
        data, size, modified = before[name]
        assert entry.identity == (size, modified, (path / name).stat().st_ino)
        assert entry.size == size and entry.sha256 == sha256(data).hexdigest()
        if name.removesuffix(".jsonl") not in ROW_FILES:
            assert (entry.lines, entry.damaged, entry.torn) == (0, 0, False)
    for name in ROW_FILES:
        lines = list(file_lines(folder, name))
        entry = files.get(name + ".jsonl")
        if entry is None:
            assert lines == []
            continue
        digest = sha256()
        for i, line in enumerate(lines, 1):
            assert line.ord == i
            digest.update(line.text.encode() if line.text is not None else line.raw)
            if line.ended:
                digest.update(b"\n")
        assert digest.hexdigest() == entry.sha256
        assert entry.lines == len(lines)
        assert entry.damaged == sum(line.raw is not None for line in lines)
        assert entry.torn == bool(lines and not lines[-1].ended)


@pytest.mark.parametrize("make", CLEAN + INTERRUPTED)
def test_pages_manifest_and_append_bytes_match_store(tmp_path, make):
    path = make(tmp_path)
    folder = read_folder(path)
    store = SessionStore(tmp_path)
    if make in INTERRUPTED:
        store, expected = _copy_and_recover(path)
        if make is drives.journal_conflict:
            reason = "The journal conflicts with saved rows."
            assert _with_journal_copy(folder, store, reason) == expected
        elif make is drives.journal_not_json:
            assert _with_journal_copy(folder, store) == expected
        else:
            assert recovered_manifest(folder, now=NOW) == expected
        for name in RECOVERED:
            source = path / f"{name}.jsonl"
            data = source.read_bytes()
            extra = b"".join(row.encode() + b"\n" for row in recovered_rows(folder, name))
            if extra and data and not data.endswith(b"\n"):
                data += b"\n"
            assert (store.session_dir(path.name) / source.name).read_bytes() == data + extra
    else:
        assert recovered_manifest(folder, now=NOW) == folder.manifest
        assert all(recovered_rows(folder, name) == () for name in ROW_FILES)
    assert recovered_rows(folder, "evidence") == ()
    for name in STREAMS:
        if make is drives.torn_whole and name == "observations":
            continue
        for limit in (2000, 4096, 2):
            cursor = 0
            while True:
                page = store.read(path.name, name, cursor, limit)
                assert old_page(folder, name, cursor, limit) == page
                if page.next_cursor == cursor:
                    break
                cursor = page.next_cursor


@pytest.mark.parametrize("make", [drives.clean_representative, drives.clean_full,
                                  drives.part_removed, drives.imported_wigle])
def test_parts_match_finished_files_and_wigle_slices(tmp_path, make):
    path = make(tmp_path)
    folder = read_folder(path)
    session = folder.manifest
    select = part_of(folder)
    lines = list(file_lines(folder, "observations"))
    indexes = [select(line) for line in lines]
    if make is drives.part_removed:
        assert indexes == [1, 1, None, None, 3, 3]
    rows = [Observation.from_json(json.loads(line.text)) for line in lines]
    exports = dict(_finished_files(Front(SessionStore(tmp_path), None, ""), session, 0))
    if make is drives.imported_wigle:
        assert not exports
        assert indexes == [None, 0, None, 1]
    for part in session.parts:
        selected = [row for index, row in zip(indexes, rows) if index == part.index]
        assert len(selected) == part.rows
        if part.kind == FileKind.WIGLE:
            front = Front(SessionStore(tmp_path), None, "")
            records = front.records(session.id, OBSERVATIONS, part=part.index)
            assert _wigle(session, selected, None) == _wigle(session, records, part.index)
        else:
            recorded = (path / part.filename).read_bytes().splitlines()
            assert [json.loads(line) for line in recorded] == [row.to_json() for row in selected]
            assert _wigle(session, selected, None).encode() == exports[
                f"{session.id}-{part.index}.wigle.csv"
            ]


@pytest.mark.parametrize("make", [drives.missing_part_file, drives.clean_full])
def test_part_without_a_sequence_continues_the_previous_count(tmp_path, make):
    path = make(tmp_path)
    if make is drives.clean_full:
        (path / "part-00002.jsonl").write_bytes(b"{}\n{}\n")
    folder = read_folder(path)
    select = part_of(folder)
    assert [select(line) for line in file_lines(folder, "observations")] == [1, 1, 2, 2]


def test_recorder_part_counts_preceding_wigle_rows(tmp_path):
    path = drives.clean_full(tmp_path)
    store = SessionStore(tmp_path)
    session = store.load(path.name)
    first, second = session.parts
    session = replace(session, parts=(replace(first, kind=FileKind.WIGLE), second))
    store.save(session)
    folder = read_folder(path)
    select = part_of(folder)
    selected = [json.loads(line.text) for line in file_lines(folder, "observations")
                if select(line) == second.index]
    expected = store.read(path.name, "observations", first.rows, second.rows)
    assert [row["seq"] for row in selected] == [row["seq"] for row in expected.rows]
    assert selected == expected.rows


def test_mixed_parts_count_placed_rows_even_under_recorder_parts(tmp_path):
    path = drives.imported_wigle(tmp_path)
    store = SessionStore(tmp_path)
    session = store.load(path.name)
    first, second = session.parts
    recorder = replace(first, index=5, kind=FileKind.CC_JSON, rows=2)
    store.save(replace(session, parts=(recorder, first, second)))
    folder = read_folder(path)
    select = part_of(folder)
    assert select(Line(1, None, b"broken")) == 5
    rows = list(file_lines(folder, "observations"))
    assert select(rows[1]) == 5
    assert select(Line(3, "{}")) is None
    assert select(rows[3]) == 1


@pytest.mark.parametrize("make", [drives.torn_partial, drives.torn_whole])
@pytest.mark.parametrize("recovered", [False, True])
def test_a_torn_line_does_not_move_later_rows_to_another_part(tmp_path, make, recovered):
    path = make(tmp_path)
    if recovered:
        store, _ = _copy_and_recover(path)
        path = store.session_dir(path.name)
    folder = read_folder(path)
    select = part_of(folder, manifest=recovered_manifest(folder, now=NOW))
    texts = [line.text for line in file_lines(folder, "observations")]
    texts += recovered_rows(folder, "observations")
    lines = [Line(i, text) if text else Line(i, None, b"torn") for i, text in enumerate(texts, 1)]
    rows = [(json.loads(line.text)["seq"], index) for line in lines
            if (index := select(line)) and line.text]
    assert rows == [(1, 1), (2, 1), (3, 2)]


def test_rows_after_a_completed_torn_line_stay_in_their_own_parts(tmp_path):
    path = drives.clean_full(tmp_path)
    file = path / "observations.jsonl"
    lines = file.read_bytes().splitlines(keepends=True)
    lines.insert(1, lines[1][:20] + b"\n")
    file.write_bytes(b"".join(lines))
    folder = read_folder(path)
    select = part_of(folder)
    rows = [select(line) for line in file_lines(folder, "observations") if line.text]
    assert rows == [1, 1, 2, 2]


@pytest.mark.parametrize("make", [drives.board_totals, drives.clean_full])
def test_board_totals_match_saved_boards(tmp_path, make):
    path = make(tmp_path)
    store = SessionStore(tmp_path)
    folder = read_folder(path)
    assert folder.boards == tuple(saved_boards(Front(store, None, ""), folder.manifest))
    if make is drives.board_totals:
        assert folder.boards[0]["wifi"] == 3
    else:
        assert recovered_rows(folder, "alerts") == ()


@pytest.mark.parametrize("bad", ["port", "session", "count"])
def test_boards_require_matching_session_ports_and_valid_counts(tmp_path, bad):
    path = drives.board_totals(tmp_path)
    file = path / "journal.json"
    record = json.loads(file.read_bytes())
    if bad == "port":
        record["boards"][0]["port"] = "other"
    elif bad == "session":
        record["session"]["id"] += "-1"
    else:
        record["boards"][0]["wifi"] = True
    file.write_text(json.dumps(record))
    folder = read_folder(path)
    front = Front(SessionStore(tmp_path), None, "")
    assert folder.boards == tuple(saved_boards(front, folder.manifest)) == ()
    assert recovered_rows(folder, "aircraft") == ()


@pytest.mark.parametrize(("origin", "state", "interrupted"), [
    ("import", "running", False),
    ("live", "stopping", True),
    ("live", "waiting", True),
])
def test_interruption_matches_recovery(tmp_path, origin, state, interrupted):
    path = drives.crash_after_journal(tmp_path)
    store = SessionStore(tmp_path)
    store.save(replace(store.load(path.name), origin=origin, state=state))
    folder = read_folder(path)
    copy, expected = _copy_and_recover(path)
    assert folder.interrupted == interrupted
    assert recovered_manifest(folder, now=NOW) == expected
    for name in RECOVERED:
        assert old_page(folder, name, 0, 10) == copy.read(path.name, name, 0, 10)


def test_empty_alerts_still_require_a_cursor(tmp_path):
    path = drives.crash_after_journal(tmp_path)
    file = path / "journal.json"
    record = json.loads(file.read_bytes())
    record["alerts"] = []
    del record["cursors"]["alerts"]
    file.write_text(json.dumps(record))
    folder = read_folder(path)
    copy, expected = _copy_and_recover(path)
    assert [len(recovered_rows(folder, name)) for name in RECOVERED] == [1, 0, 0, 0]
    assert _with_journal_copy(folder, copy) == expected
    for name in RECOVERED:
        assert old_page(folder, name, 0, 10) == copy.read(path.name, name, 0, 10)


@pytest.mark.parametrize("bad", ["missing", "session", "other", "import", "stream",
                                 "cursor", "invalid_cursor"])
def test_recovery_validates_the_journal_before_taking_cursors_in_order(tmp_path, bad):
    path = drives.crash_after_journal(tmp_path)
    file = path / "journal.json"
    record = json.loads(file.read_bytes())
    if bad == "session":
        del record["session"]
    elif bad == "other":
        record["session"]["id"] += "-1"
    elif bad == "import":
        record["session"]["origin"] = "import"
    elif bad == "stream":
        del record["track"]
    elif bad == "cursor":
        del record["cursors"]["mesh_packets"]
    elif bad == "invalid_cursor":
        record["cursors"]["mesh_packets"] = False
    if bad == "missing":
        file.unlink()
    else:
        file.write_text(json.dumps(record))
    folder = read_folder(path)
    copy, expected = _copy_and_recover(path)
    if bad == "missing":
        assert recovered_manifest(folder, now=NOW) == expected
    else:
        assert _with_journal_copy(folder, copy) == expected
    for name in RECOVERED:
        assert old_page(folder, name, 0, 10) == copy.read(path.name, name, 0, 10)
        kept = bad.endswith("cursor") and name in ("observations", "alerts")
        assert bool(recovered_rows(folder, name)) == kept


def test_live_recovery_salvages_a_checkpoint_the_legacy_reader_rejected(tmp_path):
    path = drives.crash_after_journal(tmp_path)
    journal = path / "journal.json"
    record = json.loads(journal.read_bytes())
    journal.write_text(json.dumps(dict(record, track=[{}])))
    folder = read_folder(path)
    assert all(not recovered_rows(folder, name) for name in RECOVERED)
    assert recovered_manifest(folder, now=NOW).parts == folder.manifest.parts
    store, saved = _copy_and_recover(path)
    assert (store.session_dir(path.name) / "journal.1.bak").read_bytes() == journal.read_bytes()
    journal.write_text(json.dumps(dict(record, track=[])))
    readable = read_folder(path)
    projected = recovered_manifest(readable, now=NOW)
    text = ("1 journal row could not be read. "
            "The original journal is saved as a .bak file in this drive folder.")
    notice = DriveWarning("storage", text, NOW, False, True)
    assert saved == replace(projected, warnings=(*projected.warnings, notice))
    for name in RECOVERED:
        assert old_page(readable, name, 0, 10) == store.read(path.name, name, 0, 10)


def test_line_requires_exactly_one_payload():
    with pytest.raises(ValueError):
        Line(1, None)
    with pytest.raises(ValueError):
        Line(1, "{}", b"{}")
    with pytest.raises(ValueError):
        Line(1, "{}", ended=False)


def test_exact_line_bytes_recursive_inventory_and_stream_names(tmp_path):
    path = drives.clean_full(tmp_path)
    nested = path / "exports" / "subfolder"
    nested.mkdir()
    (nested / "track.jsonl").write_bytes(b"unrelated")
    (path / "evidence.jsonl").write_bytes(
        b' { "name": "\xc3\xa9" }\r\n\n[]\n42\n\xff\n{}'
    )
    folder = read_folder(path)
    assert list(file_lines(folder, "evidence")) == [
        Line(1, ' { "name": "\u00e9" }\r'), Line(2, None, b""), Line(3, None, b"[]"),
        Line(4, None, b"42"), Line(5, None, b"\xff"), Line(6, None, b"{}", False),
    ]
    files = {entry.name: entry for entry in folder.files}
    assert files["exports/subfolder/track.jsonl"].lines == 0
    assert files["evidence.jsonl"].damaged == 5
    assert files["evidence.jsonl"].torn
    with pytest.raises(ValueError):
        list(file_lines(folder, "other"))
    for name in ("evidence", "other"):
        with pytest.raises(ValueError, match="^invalid session stream$"):
            old_page(folder, name, 0, 1)
    for cursor, limit in ((-1, 1), (0, 0), (False, 1)):
        with pytest.raises(ValueError):
            old_page(folder, "alerts", cursor, limit)


def test_pages_read_each_stream_once_and_keep_physical_cursors(tmp_path, monkeypatch):
    path = drives.crash_after_journal(tmp_path)
    source = path / "observations.jsonl"
    with source.open("ab") as stream:
        stream.write(b"bad\n" + b'{"seq":7}\n' * 4100)
    store, _ = _copy_and_recover(path)
    opened = []
    original = Path.open

    def counted(file, *args, **kwargs):
        if file == source:
            opened.append(file)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted)
    folder = read_folder(path)
    assert len(opened) == 1
    for cursor, limit in ((0, 2000), (2001, 2000), (4001, 4096), (0, 4096), (5000, 2)):
        expected = store.read(path.name, "observations", cursor, limit)
        assert old_page(folder, "observations", cursor, limit) == expected
    assert len(opened) <= 2


def _assert_private_error(error):
    assert error.reason
    for message in (error.reason, str(error), repr(error)):
        assert "private-marker" not in message


@pytest.mark.parametrize(("problem", "reason"), [
    ("missing", "session.json is missing or unreadable"),
    ("json", "invalid session.json"),
    ("record", "invalid session.json"),
    ("id", "session id mismatch"),
    ("link", "unexpected link at journal.json"),
], ids=["missing", "json", "record", "id", "link"])
def test_unreadable_folder_has_reason(tmp_path, problem, reason):
    tmp_path = tmp_path / "private-marker"
    if problem == "link":
        path = drives.journal_link(tmp_path)
    elif problem == "missing":
        path = drives.missing_manifest(tmp_path)
    else:
        path = drives.clean_full(tmp_path)
        file = path / "session.json"
        record = json.loads(file.read_bytes())
        record["id"] += "-1"
        invalid = {"json": b"private-marker", "record": b'{"id":"private-marker"}',
                   "id": json.dumps(record).encode()}
        file.write_bytes(invalid[problem])
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)
    assert exc.value.reason == reason


@pytest.mark.parametrize(("name", "reason"), [
    ("originals/private-marker.csv", "unexpected link in session storage"),
    ("session.json", "unexpected link at session.json"),
    ("journal.json", "unexpected link at journal.json"),
    ("track.jsonl", "unexpected link at track.jsonl"),
])
def test_link_error_omits_original_name(tmp_path, monkeypatch, name, reason):
    path = drives.clean_full(tmp_path / "private-marker")
    original = path / name
    original.touch()
    monkeypatch.setattr(Path, "is_symlink", lambda file: file == original)
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)
    assert exc.value.reason == reason


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction")
def test_junction_anywhere_in_folder_is_refused(tmp_path):
    import _winapi

    path = drives.clean_full(tmp_path / "private-marker")
    target = tmp_path / "outside"
    target.mkdir()
    _winapi.CreateJunction(str(target), str(path / "originals" / "private-marker"))
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)


def test_reading_the_same_folder_twice_keeps_both_page_caches_alive(tmp_path):
    path = drives.crash_after_journal(tmp_path)
    first = read_folder(path)
    expected = old_page(first, "observations", 0, 10)
    second = read_folder(path)
    assert old_page(second, "observations", 0, 10) == expected
    del first
    assert old_page(second, "observations", 0, 10) == expected


@pytest.mark.parametrize("name", [
    "session.json", "journal.json", "part-00001.jsonl", *(f"{n}.jsonl" for n in ROW_FILES),
])
def test_directory_cannot_stand_in_for_a_drive_file(tmp_path, name):
    path = drives.clean_full(tmp_path / "private-marker")
    file = path / name
    if file.exists():
        file.rename(path / "private-marker.saved")
    file.mkdir()
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)
    role = "recording part" if name.startswith("part-") else name
    assert exc.value.reason == f"expected a regular file for {role}"


@pytest.mark.parametrize("name", ["session.json", "journal.json", "track.jsonl",
                                  "originals/private-marker.csv"])
def test_file_access_failure_is_private(tmp_path, name, monkeypatch):
    path = drives.clean_full(tmp_path / "private-marker")
    blocked = path / name
    blocked.touch()
    original = Path.open

    def deny(file, *args, **kwargs):
        if file == blocked:
            raise PermissionError("private-marker")
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)
    if "/" not in name:
        assert name in exc.value.reason


def test_unreadable_subfolder_is_private(tmp_path, monkeypatch):
    path = drives.clean_full(tmp_path / "private-marker")
    original = Path.iterdir

    def deny(folder):
        if folder == path / "originals":
            raise PermissionError("private-marker")
        return original(folder)

    monkeypatch.setattr(Path, "iterdir", deny)
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)


def test_stream_read_failure_after_inventory_is_private(tmp_path):
    path = drives.clean_full(tmp_path / "private-marker")
    folder = read_folder(path)
    with patch.object(Path, "open", side_effect=PermissionError("private-marker")):
        with pytest.raises(FolderUnreadable) as exc:
            old_page(folder, "track", 0, 1)
    _assert_private_error(exc.value)
    assert "track.jsonl" in exc.value.reason


def test_non_regular_entry_is_rejected_before_open(tmp_path, monkeypatch):
    path = drives.clean_full(tmp_path / "private-marker")
    entry = path / "originals" / "private-marker"
    entry.touch()
    original = Path.stat

    def metadata(file, *args, **kwargs):
        if file == entry:
            return Mock(wraps=original(file), st_mode=stat.S_IFIFO)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", metadata)
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)


@pytest.mark.parametrize("name", ROW_FILES)
def test_case_variant_is_an_unnamed_file(tmp_path, name):
    path = drives.clean_full(tmp_path)
    source = path / f"{name}.jsonl"
    if name == "evidence":
        source.write_bytes(b"{}\n")
    renamed = source.rename(path / source.name.capitalize())
    folder = read_folder(path)
    entry = next(item for item in folder.files if item.name == renamed.name)
    assert (entry.lines, entry.damaged, entry.torn) == (0, 0, False)
    assert entry.sha256 == sha256(renamed.read_bytes()).hexdigest()
    assert list(file_lines(folder, name)) == []
    if name in STREAMS:
        page = old_page(folder, name, 0, 10)
        assert (page.rows, page.next_cursor, page.dropped) == ([], 0, 0)


def test_case_variant_journal_is_only_in_inventory(tmp_path):
    path = drives.board_totals(tmp_path)
    (path / "journal.json").rename(path / "Journal.json")
    folder = read_folder(path)
    assert "Journal.json" in {item.name for item in folder.files}
    assert folder.boards == ()
    assert recovered_rows(folder, "observations") == ()
    assert recovered_manifest(folder, now=NOW).parts == folder.manifest.parts


def test_case_variant_manifest_is_missing(tmp_path):
    path = drives.clean_full(tmp_path / "private-marker")
    (path / "session.json").rename(path / "Session.json")
    with pytest.raises(FolderUnreadable) as exc:
        read_folder(path)
    _assert_private_error(exc.value)
    assert exc.value.reason == "session.json is missing or unreadable"


@pytest.mark.parametrize("duplicate", [copy, replace])
@pytest.mark.parametrize("read", [old_page, recovered_rows, recovered_manifest])
def test_copied_snapshot_reports_how_to_reopen(tmp_path, duplicate, read):
    folder = read_folder(drives.crash_after_journal(tmp_path))
    other = duplicate(folder)
    with pytest.raises(ValueError, match="copied snapshot.*read_folder"):
        if read is old_page:
            read(other, "observations", 0, 10)
        elif read is recovered_rows:
            read(other, "observations")
        else:
            read(other, now=NOW)
    assert len(old_page(folder, "observations", 0, 10).rows) == 3
