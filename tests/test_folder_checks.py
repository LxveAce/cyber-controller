import builtins
import copy
import errno
import io
import json
import os
import sqlite3
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from hashlib import file_digest
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.drive import folder_import as imp
from src.core.drive import legacy_folder as old
from src.core.drive.checks import pages, untouched
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field import survey_keep as keep
from src.core.field.drive import DriveWarning
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.security import win_acl
from tests import drive_folders as drives
from tests.test_surveydb_write import WithoutWal, ask


def no_cache(*args):
    pytest.fail("recovery retained the physical stream")


def test_projection_reads_only_the_overlap(tmp_path, monkeypatch):
    folder = old.read_folder(drives.journal_conflict(tmp_path))
    monkeypatch.setattr(old, "_physical", no_cache)
    assert len(old.recovered_rows(folder, "observations")) == 1
    assert old.recovered_rows(folder, "alerts") == ()
    assert old.recovered_rows(folder, "mesh_packets") == ()
    assert old.recovered_manifest(folder, now=1700001000).parts == folder.manifest.parts
    assert not old._cache_for(folder).streams


def test_projected_part_selector(tmp_path):
    folder = old.read_folder(drives.crash_after_journal(tmp_path))
    manifest = old.recovered_manifest(folder, now=1700001000)
    original = old.part_of(folder)
    select = old.part_of(folder, manifest=manifest)
    lines = [*old.file_lines(folder, "observations")]
    lines.append(old.Line(3, old.recovered_rows(folder, "observations")[0]))
    assert list(map(original, lines)) == [1, 1, None]
    assert list(map(select, lines)) == [1, 1, 2]
    with pytest.raises(ValueError, match="read_folder"):
        old.part_of(copy.copy(folder))
    with pytest.raises(ValueError):
        old.part_of(folder, manifest=replace(manifest, id="20261201-000000"))


PENDING = ("finished_files", "alerts", "evidence", "boards")
CRASHES = (drives.crash_after_part_file, drives.crash_after_snapshots, drives.crash_after_journal,
           drives.crash_after_appends, drives.crash_after_manifest)


@pytest.fixture(autouse=True)
def protection(monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture
def importer(tmp_path):
    survey = open_survey(tmp_path, app_version="1")
    reader = imp.FolderImporter(survey, SessionStore(tmp_path, app_version="1"))
    try:
        yield reader
    finally:
        reader.close()
        survey.close()


def snapshot(path):
    found = {}
    for file in [path, *path.glob("**/*")]:
        stat = file.stat()
        digest = None
        if file.is_file():
            with open(file, "rb") as data:
                digest = file_digest(data, "sha256").digest()
        found[file.relative_to(path).as_posix()] = (
            stat.st_ino, stat.st_size, stat.st_mtime_ns, digest)
    return found


@contextmanager
def protect(path, *forbidden):
    before = snapshot(path)
    with pytest.MonkeyPatch.context() as patcher:
        def guard(opener, writes):
            def call(file, *args, **kwargs):
                paths = (file, args[0]) if opener in moves else (file,)
                for name in paths:
                    if isinstance(name, int):
                        continue
                    where = Path(name).absolute()
                    assert not any(where.is_relative_to(p) for p in forbidden)
                    if where.is_relative_to(path):
                        assert not writes(*args, **kwargs), (opener, where)
                return opener(file, *args, **kwargs)
            return call

        moves = (os.rename, os.replace)
        for name in ("rename", "replace", "remove", "unlink", "mkdir", "rmdir", "truncate",
                     "chmod", "utime", "link", "symlink"):
            patcher.setattr(os, name, guard(getattr(os, name), lambda *a, **kw: True))
        mask = os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR | os.O_APPEND
        patcher.setattr(os, "open", guard(os.open, lambda flags, *a, **kw: flags & mask))
        for module in (builtins, io):
            patcher.setattr(module, "open", guard(module.open, lambda mode="r", *a, **kw:
                                                 set(mode) & set("awx+")))
        yield
    assert snapshot(path) == before


def stage(importer, path):
    staged = importer.stage(path.name)
    assert isinstance(staged, keep.Staged), staged
    return staged


def real(result):
    assert isinstance(result, imp.Refused)
    return [(d.check, d.file, d.line) for d in result.differences if d.file != "pending"]


def assert_idle(importer):
    root = importer.survey.folder / "survey" / "staging"
    assert not root.exists() or not list(root.iterdir())
    assert keep.receipt_ids(importer.survey) == ()
    assert not importer.survey.sessions()


@pytest.mark.parametrize("make", [drives.clean_full, drives.clean_representative, None])
def test_all_checks_run_and_seven_refuse(tmp_path, importer, monkeypatch, make):
    quiet(monkeypatch)
    if make:
        path = make(tmp_path)
    else:
        drive = importer.store.create("live", "empty")
        importer.store.save(replace(drive, state="stopped", stopped_at=drive.started_at))
        path = importer.store.folder(drive.id)
    calls = []

    def watched(name, fn):
        def run(pair):
            calls.append((name, id(pair)))
            return fn(pair)
        return run

    assert set(imp.MODULES) == set(keep.CHECKS)
    assert len(set(imp.MODULES.values())) == 13
    for name, module in imp.MODULES.items():
        monkeypatch.setattr(module, "check", watched(name, module.check))
    order = [*keep.CHECKS[1:], "untouched"]
    with protect(path):
        for fault in (False, True):
            calls.clear()
            staged = stage(importer, path)
            if fault:
                staged.store.rename(path.name, "changed")
            result = importer.compare(staged)
            assert [name for name, _ in calls] == order
            assert len({pair for _, pair in calls}) == 1
            assert isinstance(result, imp.Refused)
            expected = tuple(keep.Difference(n, "pending", None, None, None) for n in PENDING)
            if fault:
                assert real(result) == [("manifest", "session.json", None)]
                assert result.differences[0].check == "manifest"
                assert result.differences[1:] == expected
            else:
                assert result.differences == expected
            assert result.files == staged.files
            assert_idle(importer)


def passes(monkeypatch):
    for name in PENDING:
        monkeypatch.setattr(imp.MODULES[name], "check", lambda pair: keep.CheckResult(()))


READERS = ("exports", "finished_files", "report", "map", "alerts", "evidence", "boards")


def quiet(monkeypatch):
    """The readers' checks that are no longer stubs find nothing. A test that changes the copy to
    see what another check says of it is not about them."""
    for name in READERS:
        if name not in PENDING:
            monkeypatch.setattr(imp.MODULES[name], "check", lambda pair: keep.CheckResult(()))


@pytest.mark.parametrize("fault", ["missing", "duplicate", "type", "wrong", "notes", "exception"])
def test_invalid_comparison_cannot_verify(tmp_path, importer, monkeypatch, fault):
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    passes(monkeypatch)
    if fault == "missing":
        monkeypatch.delitem(imp.MODULES, "report")
        assert importer.compare(staged).differences == (
            keep.Difference("report", "pending", None, None, None),)
    elif fault == "duplicate":
        monkeypatch.setitem(imp.MODULES, "report", imp.MODULES["map"])
        with pytest.raises(ValueError):
            importer.compare(staged)
    else:
        def invalid(pair):
            if fault == "exception":
                raise RuntimeError("bug")
            if fault == "type":
                return None
            if fault == "notes":
                return keep.CheckResult((), (keep.PartNote("short", 1),))
            return keep.CheckResult((keep.Difference("bytes", "folder", None, None, None),))

        monkeypatch.setattr(imp.MODULES["report"], "check", invalid)
        with pytest.raises(RuntimeError if fault == "exception" else ValueError):
            importer.compare(staged)
    assert_idle(importer)


def test_two_misassigned_parts_share_one_search(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    lines = staged.store.lines

    def swapped(key, source, *, part=None):
        return lines(key, source, part=3 - part if part else None)
    monkeypatch.setattr(staged.store, "lines", swapped)
    with patch.object(old, "file_lines", wraps=old.file_lines) as read:
        result = imp.MODULES["parts"].check(importer._pair)
    assert [(d.file, d.line) for d in result.differences] == [("part-1", 1), ("part-2", 1)]
    assert read.call_count == 2


def test_compare_does_not_follow_changed_links(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    original = Path.is_symlink
    target = path / "track.jsonl"
    with protect(path, target):
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == target or original(p))
        assert real(importer.compare(staged))[0][0] == "untouched"
    assert_idle(importer)


def test_unlisted_extra_copy_consumes_a_match_only_once(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    (path / "part-00003.jsonl").write_bytes((path / "part-00002.jsonl").read_bytes())
    result = importer.compare(stage(importer, path))
    assert real(result) == [("parts", "part-3", 1)]


def test_changed_while_staging(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    original = imp.adopt

    def change(*args):
        staged = original(*args)
        (path / "track.jsonl").write_bytes(b"{}\n")
        return staged
    monkeypatch.setattr(imp, "adopt", change)
    assert real(importer.stage(path.name))[0][0] == "untouched"
    assert_idle(importer)


def test_stage_probes_without_keeping_the_claim(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    read = old.read_folder
    calls = []

    def claimed(where):
        with importer.store.claim(where.name):
            calls.append(where)
            return read(where)
    monkeypatch.setattr(old, "read_folder", claimed)
    stage(importer, path)
    assert calls == [path]
    with pytest.raises(ValueError):
        imp.FolderImporter(importer.survey, SessionStore(path))


def test_mark_is_taken_before_the_first_check(tmp_path, importer, monkeypatch):
    quiet(monkeypatch)
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    passes(monkeypatch)
    run = imp.MODULES["bytes"].check

    def edit(pair):
        staged.store.rename(path.name, "other")
        return run(pair)
    monkeypatch.setattr(imp.MODULES["bytes"], "check", edit)
    assert real(importer.compare(staged)) == [("manifest", "session.json", None)]
    staged = stage(importer, path)
    before = keep.mark(staged)
    monkeypatch.setattr(imp.MODULES["bytes"], "check", run)

    def late(pair):
        staged.store.rename(path.name, "other")
        return keep.CheckResult(())
    monkeypatch.setattr(imp.MODULES["boards"], "check", late)
    verified = importer.compare(staged)
    assert verified.mark == before != keep.mark(staged)


@pytest.mark.parametrize("make", [*CRASHES, drives.torn_partial, drives.torn_whole,
                                  drives.journal_conflict, drives.journal_not_json,
                                  drives.missing_track, drives.board_totals])
def test_physical_prefix_and_journal_suffix(tmp_path, importer, make):
    path = make(tmp_path)
    (path / "evidence.jsonl").write_bytes(b'\xff\n{"a": 1}\r\n{"b":2}')
    nested = path / "more"
    nested.mkdir()
    (nested / "TRACK.jsonl").write_bytes(b"private")
    with protect(path):
        staged = stage(importer, path)
        assert "more/TRACK.jsonl" in {s.name for s in staged.files}
        assert [line.raw for line in staged.store.lines(path.name, streams.EVIDENCE)] == [
            b"\xff", None, b'{"b":2}']
        if make is drives.missing_track:
            assert "track.jsonl" not in {s.name for s in staged.files}
        if make is drives.torn_whole:
            page = staged.store.page(path.name, streams.OBSERVATIONS)
            assert ([row["seq"] for row in page.rows], page.next_cursor, page.dropped) == (
                [1, 2, 3], 4, 1)
        if make is drives.journal_conflict:
            assert len(staged.store.page(path.name, streams.OBSERVATIONS).rows) == 3
            assert staged.store.session(path.name).parts == old.read_folder(path).manifest.parts
        if make is drives.board_totals:
            assert importer._pair.folder.boards
        result = importer.compare(staged)
        assert [d.check for d in result.differences if d.file == "pending"] == list(PENDING)
        failures = real(result)
        if make in (*CRASHES[:2], drives.journal_not_json):
            assert failures == [("parts", "part-2", 1)]
        else:
            assert failures == []
        assert_idle(importer)


def test_absent_stream_and_empty_stream(tmp_path, importer):
    path = drives.crash_after_journal(tmp_path)
    (path / "track.jsonl").rename(path / "other")
    (path / "evidence.jsonl").write_bytes(b"")
    staged = stage(importer, path)
    sizes = {item.name: item.size for item in staged.files}
    assert "track.jsonl" not in sizes and sizes["evidence.jsonl"] == 0
    head = ask(staged.store.folder, "SELECT h.last_ord FROM head h JOIN stream s"
                                    " ON s.n = h.stream WHERE s.name = ?", streams.EVIDENCE.name)
    assert head == [(0,)]
    assert next(staged.store.lines(path.name, streams.TRACK)).ord == 1
    assert not real(importer.compare(staged))


@pytest.mark.parametrize("changed", ["stopped_at", "since"])
def test_clean_drive_keeps_both_times(tmp_path, importer, monkeypatch, changed):
    quiet(monkeypatch)
    path = drives.clean_full(tmp_path)
    drive = importer.store.load(path.name)
    warning = DriveWarning("storage", "earlier", drive.started_at, False, True)
    importer.store.save(replace(drive, warnings=(warning,)))
    staged = stage(importer, path)
    stored = staged.store.session(path.name)
    if changed == "stopped_at":
        altered = replace(stored, stopped_at=stored.stopped_at + 1000)
    else:
        altered = replace(stored, warnings=(replace(warning, since=warning.since + 1000),))
    monkeypatch.setattr(staged.store, "session", lambda key: altered)
    passes(monkeypatch)
    assert real(importer.compare(staged)) == [("manifest", "session.json", None)]
    assert_idle(importer)


@pytest.mark.parametrize("fault", ["prefix", "suffix", "extra", "part", "started_at", "warning",
                                   "id", "next", "stamps", "old_warning", "cursor", "raw"])
def test_changed_copy_names_the_check(tmp_path, importer, monkeypatch, fault):
    quiet(monkeypatch)
    path = drives.crash_after_journal(tmp_path)
    journal = path / "journal.json"
    saved = json.loads(journal.read_bytes())
    warning = DriveWarning("storage", "earlier", 1700000000., False, True)
    saved["session"]["warnings"].append(warning.to_json())
    journal.write_text(json.dumps(saved))
    (path / "evidence.jsonl").write_bytes(b"bad\n")
    staged = stage(importer, path)
    store = staged.store
    lines, page = store.lines, store.page
    expected = [("manifest", "session.json", None), ("recovery", "session.json", None)]
    if fault in ("prefix", "suffix", "extra", "raw"):
        def changed(key, source, *, part=None):
            for line in lines(key, source, part=part):
                if source == streams.OBSERVATIONS and part is None and (
                        (fault == "prefix" and line.ord == 2) or
                        (fault == "suffix" and line.ord == 3)):
                    changed_text = line.text.replace("2", "8", 1)
                    assert changed_text != line.text and json.loads(changed_text)
                    yield replace(line, text=changed_text)
                elif source == streams.EVIDENCE and fault == "raw":
                    yield replace(line, raw=b"bag")
                else:
                    yield line
            if source == streams.EVIDENCE and fault == "extra":
                yield old.Line(2, "{}")
        monkeypatch.setattr(store, "lines", changed)
        expected = [{"prefix": ("bytes", "observations.jsonl", 2),
                     "raw": ("bytes", "evidence.jsonl", 1),
                     "suffix": ("recovery", "observations.jsonl", 3),
                     "extra": ("recovery", "evidence.jsonl", 2)}[fault]]
    elif fault == "cursor":
        def drift(key, source, after, limit):
            result = page(key, source, after, limit)
            if source == streams.AIRCRAFT and not after:
                return replace(result, next_cursor=result.next_cursor + 1)
            return result
        monkeypatch.setattr(store, "page", drift)
        expected = [("pages", "aircraft.jsonl", 1)]
    else:
        drive = store.session(path.name)
        first, last = drive.warnings
        changed = {
            "part": dict(parts=drive.parts[:1]),
            "started_at": dict(started_at=drive.started_at + 1),
            "id": dict(id="20000101-000000"),
            "next": dict(next_part=99),
            "warning": dict(warnings=(first, replace(last, text="different"))),
            "old_warning": dict(warnings=(replace(first, since=first.since + 1), last)),
            "stamps": dict(warnings=(first, replace(last, since=last.since + 1)),
                           stopped_at=drive.stopped_at + 1),
        }
        monkeypatch.setattr(store, "session", lambda key: replace(drive, **changed[fault]))
        if fault == "stamps":
            expected = []
    assert real(importer.compare(staged)) == expected


@pytest.mark.parametrize("case", ["lost", "changed", "repeat", "spacing", "gap", "malformed",
                                  "unlisted", "incomplete", "shift", "miss", "mismatch",
                                  "unknown", "short", "zero", "wigle", "torn", "wrong_type"])
def test_parts_account_for_every_file_row(tmp_path, importer, case, monkeypatch):
    make = {"lost": drives.damaged_middle, "gap": drives.part_removed,
            "zero": drives.imported_wigle, "wigle": drives.imported_wigle,
            "torn": drives.torn_whole}.get(case, drives.clean_full)
    path = make(tmp_path)
    drive = importer.store.load(path.name)
    first = drive.parts[0]
    second = drive.parts[-1]
    expected, notes = [], ()
    if case in ("changed", "spacing", "repeat", "incomplete", "malformed", "wrong_type"):
        file = path / first.filename
        one, two = file.read_bytes().splitlines()
        if case == "repeat":
            two = one
        elif case == "malformed":
            two = b"{"
        elif case == "wrong_type":
            two = json.dumps(dict(json.loads(two), seq=2.0)).encode()
        elif case in ("changed", "incomplete"):
            two = json.dumps(dict(json.loads(two), seq=99)).encode()
            if case == "incomplete":
                importer.store.save(replace(drive, parts=(replace(first, state="incomplete"),
                                                          second)))
        else:
            two = json.dumps(json.loads(two), sort_keys=True).encode()
        file.write_bytes(one + b"\n" + two + b"\n")
    if case in ("lost", "changed", "repeat", "malformed", "wrong_type"):
        expected = [("parts", "part-1", 2)]
    if case == "lost":
        notes = (keep.PartNote("short", 1),)
    if case == "unlisted":
        (path / "part-00003.jsonl").write_bytes((path / first.filename).read_bytes())
        expected = [("parts", "part-3", 1)]
    if case in ("miss", "mismatch", "unknown", "short"):
        (path / first.filename).rename(path / "aside")
        kind = "missing_match"
        if case in ("mismatch", "unknown"):
            kind = "missing_" + case
            first = replace(first, sha256="0" * 64 if case == "mismatch" else None)
            importer.store.save(replace(drive, parts=(first, second)))
        if case == "short":
            (path / second.filename).rename(path / "other")
            obs = path / "observations.jsonl"
            obs.write_bytes(b"".join(obs.read_bytes().splitlines(keepends=True)[:3]))
            notes = (keep.PartNote("missing_mismatch", 2), keep.PartNote("short", 2))
        notes = (keep.PartNote(kind, 1), *notes)
    if case == "zero":
        assert real(importer.stage(path.name)) == [("parts", "part-0", None)]
        assert_idle(importer)
        return
    if case == "wigle":
        importer.store.save(replace(drive, parts=(replace(first, index=1),
                                                  replace(second, index=2))))
    with protect(path):
        staged = stage(importer, path)
        lines = staged.store.lines
        if case in ("gap", "wigle"):
            assigned = {line.ord: p.index for p in staged.store.session(path.name).parts
                        for line in lines(path.name, streams.OBSERVATIONS, part=p.index)}
            if case == "gap":
                assert [assigned.get(i) for i in range(1, 7)] == [1, 1, None, None, 3, 3]
                notes = (keep.PartNote("unassigned", None, 3),)
            else:
                assert [assigned.get(i) for i in range(1, 5)] == [None, 1, None, 2]
        if case == "shift":
            def moved(key, source, *, part=None):
                for line in lines(key, source, part=part):
                    yield replace(line, ord=line.ord + 1) if part == 2 else line
            monkeypatch.setattr(staged.store, "lines", moved)
            expected = [("parts", "part-2", 3)]
        result = importer.compare(staged)
        assert real(result) == expected
        if case != "torn":
            assert result.notes == notes
        assert_idle(importer)
    if notes:
        keep.refuse(importer.survey, path.name, result.files, result.differences,
                    notes=result.notes)
        importer.survey.close()
        reopened = open_survey(tmp_path, app_version="1")
        try:
            assert keep.receipt(reopened, path.name).notes == notes
        finally:
            reopened.close()


@pytest.mark.parametrize("make", [drives.clean_full, drives.torn_whole, drives.damaged_middle,
                                  drives.journal_conflict, drives.missing_track])
def test_bounded_pages_match_the_reader(tmp_path, make):
    folder = old.read_folder(make(tmp_path))
    for name in old.ROW_FILES[:-1]:
        for limit in (1, 2, 2000, 4096):
            cursor = 0
            seen = []
            for new in pages.iter_pages(folder, name, limit):
                assert new == old.old_page(folder, name, cursor, limit)
                seen.append(new)
                cursor = new.next_cursor
            assert seen[-1] == old.Page([], cursor, 0)


@pytest.mark.parametrize("make", [drives.clean_full, drives.crash_after_journal])
def test_page_boundaries_and_open_counts(tmp_path, importer, monkeypatch, make):
    quiet(monkeypatch)
    path = make(tmp_path)
    source = path / "observations.jsonl"
    with source.open("ab") as output:
        for i in range(3 if make in CRASHES else 5, 8193):
            if i in (2000, 2001, 4096, 4097):
                output.write(b"bad\n")
            output.write(b'{"seq":%d,"extra":true}\n' % i)
        output.write(b"bad\n\xff\n")
    opened = Counter()
    original = Path.open

    def counted(file, *args, **kwargs):
        if file.parent == path:
            opened[file.name] += 1
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted)
    monkeypatch.setattr(old, "_physical", no_cache)
    staged = stage(importer, path)
    page = staged.store.page
    seen = {}

    def recorded(key, stream, after, limit):
        result = page(key, stream, after, limit)
        calls = seen.setdefault((stream.name, limit), [])
        assert after == (calls[-1][1] if calls else 0)
        calls.append((len(result.rows), result.next_cursor, result.dropped))
        return result

    monkeypatch.setattr(staged.store, "page", recorded)
    assert real(importer.compare(staged)) == (
        [("parts", "part-2", 1)] if make in CRASHES else [])
    assert set(seen) == {(n, limit) for n in old.ROW_FILES[:-1] for limit in (2000, 4096)}
    for calls in seen.values():
        assert calls[-1] == (0, calls[-2][1], 0)
    assert seen["observations", 4096] == [
        (4096, 4099, 3), (4096, 8196, 1), (0, 8198, 2), (0, 8198, 0)]
    assert seen["observations", 2000] == [
        (2000, 2001, 1), (2000, 4002, 1), (2000, 6004, 2), (2000, 8004, 0),
        (192, 8198, 2), (0, 8198, 0)]
    assert 5 <= opened[source.name] <= 9
    assert max(opened.values()) <= 10


@pytest.mark.parametrize("fault", ["rows", "drop", "absent", "stationary"])
def test_bad_page_at_second_limit(tmp_path, importer, monkeypatch, fault):
    path = drives.clean_full(tmp_path)
    (path / "track.jsonl").write_bytes(b'{"key":1}\n')
    staged = stage(importer, path)
    page = staged.store.page

    def wrong(key, source, after, limit):
        result = page(key, source, after, limit)
        if source == streams.TRACK and limit == 4096:
            if fault == "stationary":
                return replace(result, dropped=1) if after else result
            if not after:
                if fault == "drop":
                    return replace(result, dropped=1)
                row = {"key": True} if fault == "rows" else {"key": 1, "null": None}
                return replace(result, rows=[row])
        return result

    monkeypatch.setattr(staged.store, "page", wrong)
    assert real(importer.compare(staged)) == [
        ("pages", "track.jsonl", 2 if fault == "stationary" else 1)]


@pytest.mark.parametrize("fault", ["missing", "manifest", "id", "case", "part_case", "junction",
                                   "special", "link", "private", "main", "scratch", "locked",
                                   "readonly", "duplicate", "space", "collision", "held", "active"])
def test_unreadable_and_private_inputs(tmp_path, importer, monkeypatch, caplog, fault):
    path = (drives.missing_manifest if fault == "missing" else drives.clean_full)(tmp_path)
    target = path / "private-name"
    target.write_bytes(b"private-body")
    forbidden = []
    error, reason = old.FolderUnreadable, None
    if fault == "manifest":
        (path / "session.json").write_bytes(b"{")
    if fault == "id":
        data = importer.store.load(path.name)
        wrong = replace(data, id="20010101-120000")
        (path / "session.json").write_text(json.dumps(wrong.to_json()))
    if fault in ("case", "part_case"):
        name = "track.jsonl" if fault == "case" else "part-00001.jsonl"
        (path / name).rename(path / name.upper())
    if fault in ("link", "junction", "special"):
        forbidden.append(target)
        if fault == "special":
            stat = Path.stat
            monkeypatch.setattr(Path, "stat", lambda p, *a, **kw:
                                os.stat_result((0,) * 10) if p == target else stat(p, *a, **kw))
        else:
            method = "is_symlink" if fault == "link" else "is_junction"
            original = getattr(Path, method)
            monkeypatch.setattr(Path, method, lambda p: p == target or original(p))
    if fault == "private":
        original = Path.open

        def deny(p, *args, **kwargs):
            if p == target:
                raise OSError(str(target))
            return original(p, *args, **kwargs)
        monkeypatch.setattr(Path, "open", deny)
    if fault == "duplicate":
        file = path / "aircraft.jsonl"
        file.write_bytes(file.read_bytes() * 2)
        assert real(importer.stage(path.name)) == [("pages", "aircraft.jsonl", 2)]
        assert_idle(importer)
        return
    if fault in ("main", "scratch"):
        (path / "evidence.jsonl").write_bytes(b"\xffprivate-body")
        error = PermissionError
        if fault == "main":
            importer.survey.opened = replace(importer.survey.opened, private=False)
        else:
            def unprotected(*args, **kwargs):
                survey = open_survey(*args, **kwargs)
                survey.opened = replace(survey.opened, private=False)
                return survey
            monkeypatch.setattr(imp, "open_survey", unprotected)
    if fault == "readonly":
        importer.survey.opened = replace(importer.survey.opened, read_only="read only")
        error = SurveyReadOnly
    if fault == "collision":
        monkeypatch.setattr(importer.survey, "revision", lambda key: 0)
    if fault == "space":
        monkeypatch.setattr(imp.shutil, "disk_usage", lambda root: type("Disk", (), {"free": 0}))
        error, reason = imp.ImportWaiting, "space"
    if fault == "active":
        monkeypatch.setattr(imp.DriveRecorder, "active", lambda *a: True)
        error, reason = imp.ImportWaiting, "recording"
    if fault == "locked":
        def lock_error(key):
            raise OSError(str(target))
        monkeypatch.setattr(importer.store, "claim", lock_error)
        error = OSError
    if fault == "held":
        with importer.store.claim(path.name), pytest.raises(imp.ImportWaiting) as caught:
            importer.stage(path.name)
        assert caught.value.reason == "recording"
        assert_idle(importer)
        return
    with protect(path, *forbidden), pytest.raises(error) as caught:
        importer.stage(path.name)
    if reason:
        assert caught.value.reason == reason
    assert "private-" not in repr(caught.value) + caplog.text
    assert_idle(importer)


@pytest.mark.parametrize("journal", ["wal", "rollback"])
def test_no_partial_admission_or_stray_stage(tmp_path, monkeypatch, caplog, journal):
    if journal == "rollback":
        connect = sqlite3.connect
        monkeypatch.setattr(sqlite3, "connect", lambda *args, **kw:
                            connect(*args, **{"factory": WithoutWal, **kw}))
    path = drives.clean_full(tmp_path)
    main = open_survey(tmp_path, app_version="1")
    importer = imp.FolderImporter(main, SessionStore(tmp_path))
    sibling = tmp_path / "survey" / "staging" / "other"
    sibling.mkdir(parents=True)
    marker = sibling / "keep"
    marker.write_bytes(b"keep")

    def owned_only(remove):
        def call(target, *args, **kwargs):
            assert target.is_relative_to(importer._owner[0])
            assert target != sibling.parent
            return remove(target, *args, **kwargs)
        return call

    for name in ("unlink", "rmdir"):
        monkeypatch.setattr(Path, name, owned_only(getattr(Path, name)))
    try:
        with protect(path, sibling):
            staged = stage(importer, path)
            assert main.opened.journal == staged.store.opened.journal == journal
            with pytest.raises(imp.ImportWaiting, match="busy"):
                importer.stage(path.name)
            with pytest.raises(ValueError):
                importer.compare(copy.copy(staged))
            with pytest.raises(ValueError):
                imp.FolderImporter(main, importer.store).compare(staged)
            assert staged.store.session(path.name)
            importer.close()
            importer.close()
            assert not staged.store.folder.exists()
            with pytest.raises(ValueError):
                importer.compare(staged)
            staged = stage(importer, path)
            passes(monkeypatch)
            before = keep.mark(staged)
            verified = importer.compare(staged)
            assert isinstance(verified, keep.Verified)
            assert verified.mark == before
            with pytest.raises(ValueError):
                importer.compare(staged)
            with patch.object(Path, "rmdir", side_effect=OSError("private-name")):
                importer.close()
            assert "clean" in caplog.text.lower() and "private-name" not in caplog.text
            with pytest.raises(OSError):
                staged.store.session(path.name)
            assert not keep.receipt_ids(main) and not main.sessions()
        assert marker.read_bytes() == b"keep"
    finally:
        importer.close()
        main.close()


@pytest.mark.parametrize("fault", ["identity", "link", "parent", "io", "space", "read"])
def test_cleanup_respects_ownership(tmp_path, importer, monkeypatch, fault):
    path = drives.clean_full(tmp_path)
    if fault in ("io", "space"):
        error = OSError(errno.ENOSPC if fault == "space" else errno.EIO, "private-name")
        with patch.object(imp, "open_survey", side_effect=error):
            with pytest.raises(imp.ImportWaiting if fault == "space" else OSError) as caught:
                stage(importer, path)
        assert "private-name" not in str(caught.value)
        assert_idle(importer)
        return
    staged = stage(importer, path)
    child = staged.store.folder
    if fault == "read":
        with patch.object(staged.store, "page", side_effect=OSError("private-name")):
            with pytest.raises(OSError) as caught:
                importer.compare(staged)
        assert "private-name" not in str(caught.value)
        assert_idle(importer)
        return
    staged.store.close()
    if fault == "link":
        original = Path.is_junction
        monkeypatch.setattr(Path, "is_junction", lambda p: p == child or original(p))
    else:
        directory = child if fault == "identity" else child.parent
        directory.rename(directory.with_name("original"))
        child.mkdir(parents=True)
    with patch.object(Path, "rmdir", side_effect=AssertionError("foreign target")), \
            patch.object(Path, "unlink", side_effect=AssertionError("foreign target")):
        importer.close()
    assert child.is_dir()


@pytest.mark.parametrize("change", ["same", "added", "case", "missing", "content", "during"])
def test_untouched_checks_the_whole_folder(tmp_path, importer, change, monkeypatch):
    path = drives.clean_full(tmp_path)
    nested = path / "nested"
    nested.mkdir()
    file = nested / "private-name"
    file.write_bytes(b"original")
    staged = stage(importer, path)
    before = file.stat()

    def rewrite():
        file.write_bytes(b"modified")
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))

    if change == "same":
        file.rename(tmp_path / "aside")
        file.write_bytes(b"original")
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    if change == "case":
        file.rename(nested / "PRIVATE-NAME")
    if change == "missing":
        file.rename(tmp_path / "aside")
    if change == "added":
        (path / "extra").write_bytes(b"")
    if change == "content":
        rewrite()
    if change == "during":
        def changed(handle, *args):
            result = file_digest(handle, *args)
            if Path(handle.name) == file:
                file.write_bytes(b"longer than before")
            return result
        monkeypatch.setattr(untouched, "file_digest", changed)
    result = importer.compare(staged)
    assert real(result)[0][0] == "untouched"
    assert "private-name" not in repr(result)
    assert_idle(importer)


def test_part_added_during_hashing_refuses_the_folder(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    added = path / "part-00009.jsonl"

    def add_part(handle, algorithm):
        if Path(handle.name) == path / "session.json":
            added.write_bytes(b"{}\n")
        return file_digest(handle, algorithm)

    monkeypatch.setattr(untouched, "file_digest", add_part)
    passes(monkeypatch)
    result = importer.compare(staged)
    assert added.is_file()
    assert real(result) == [("untouched", "folder", None)]
    assert_idle(importer)


def test_byte_check_distinguishes_empty_from_missing(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    (path / "evidence.jsonl").write_bytes(b"")
    staged = stage(importer, path)
    files = tuple(f for f in staged.files if f.name != "evidence.jsonl")
    with patch.dict(vars(staged), files=files):
        result = imp.MODULES["bytes"].check(importer._pair)
        assert result.differences == (keep.Difference("bytes", "evidence.jsonl", None, None, None),)


def test_scratch_permission_failure_is_an_io_error(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    with patch.object(imp, "open_survey", side_effect=PermissionError("private-name")):
        with pytest.raises(OSError, match="Could not read or write"):
            importer.stage(path.name)
    assert_idle(importer)


def test_copied_snapshot_is_not_used_to_project_parts(tmp_path, importer, monkeypatch):
    path = drives.crash_after_journal(tmp_path)
    original = old.read_folder(path)
    monkeypatch.setattr(old, "read_folder", lambda p: original)
    staged = stage(importer, path)
    assert importer._pair.folder is original
    assert not real(importer.compare(staged))


def test_raw_damage_cannot_swap_with_text(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    (path / "evidence.jsonl").write_bytes(b'{}\na\n')
    staged = stage(importer, path)
    lines = staged.store.lines

    def altered(key, source, *, part=None):
        if source == streams.EVIDENCE:
            yield old.Line(1, None, b"{}")
            yield old.Line(2, "a")
        else:
            yield from lines(key, source, part=part)

    monkeypatch.setattr(staged.store, "lines", altered)
    assert real(importer.compare(staged)) == [("bytes", "evidence.jsonl", 1)]


def test_invalid_assignment_keeps_other_differences(tmp_path, importer, monkeypatch):
    quiet(monkeypatch)
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    lines = staged.store.lines

    def damaged(key, source, *, part=None):
        for line in lines(key, source, part=part):
            yield old.Line(2, None, b"bad") if part == 1 and line.ord == 2 else line

    monkeypatch.setattr(staged.store, "lines", damaged)
    staged.store.rename(path.name, "changed")
    assert real(importer.compare(staged)) == [
        ("parts", "part-1", 2), ("manifest", "session.json", None)]


def test_a_complete_part_cannot_lose_a_row_at_a_gap(tmp_path, importer):
    path = drives.part_removed(tmp_path)
    file = path / "part-00003.jsonl"
    file.write_bytes(file.read_bytes().splitlines(keepends=True)[0])
    assert real(importer.compare(stage(importer, path))) == [("parts", "part-3", 2)]


def test_replaced_scratch_is_neither_read_nor_removed(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    target = staged.store.folder
    original = Path.is_junction
    monkeypatch.setattr(Path, "is_junction", lambda p: p == target or original(p))
    with patch.object(imp, "mark", side_effect=AssertionError("read foreign store")), \
            patch.object(Path, "unlink", side_effect=AssertionError("foreign target")), \
            patch.object(Path, "rmdir", side_effect=AssertionError("foreign target")):
        with pytest.raises(OSError):
            importer.compare(staged)
    assert target.exists()


@pytest.mark.parametrize("depth", [450, 600])
@pytest.mark.parametrize("opening, closing", [(b"[", b"]"), (b'{"key":', b"}")])
def test_deep_track_comparison(tmp_path, importer, opening, closing, depth):
    path = drives.clean_full(tmp_path)
    track = path / "track.jsonl"
    track.write_bytes(b'{"nested":' + opening * depth + b"1" + closing * depth + b"}\n")
    with protect(path):
        staged = stage(importer, path)
        assert next(staged.store.lines(path.name, streams.TRACK)).text is not None
        result = importer.compare(staged)
        assert real(result) == ([("pages", "track.jsonl", 1)] if depth == 600 else [])
        assert [d.check for d in result.differences if d.file == "pending"] == list(PENDING)
        assert_idle(importer)
