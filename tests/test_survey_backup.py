import os
import shutil
import sqlite3
import stat
from contextlib import ExitStack, closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.core.field import files, survey_schema, surveydb
from src.core.field import survey_backup as backup
from src.core.field.streams import TRACK
from src.security import win_acl
from tests.support import win_rights
from tests.test_surveydb_write import database, fix, make, raw, without_wal

NOW = 1_790_000_000_000_000_000
DAY = 86_400_000_000_000
real_acl = win_acl._run_icacls


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=10**10))
    monkeypatch.setattr(surveydb.time, "time", lambda: NOW / 10**9)


@pytest.fixture
def folder(tmp_path):
    place = tmp_path / "drives #1"
    place.mkdir()
    return place


def copies(folder):
    return folder / "survey" / "backups"


def name(sequence, when=NOW):
    return f"survey-{sequence:020d}-{when:020d}.db"


@pytest.mark.parametrize("journal", ["wal", "rollback"])
def test_first_copy_stands_alone_and_holds_only_committed_rows(folder, tmp_path, monkeypatch,
                                                               journal):
    if journal == "rollback":
        without_wal(monkeypatch)
    with closing(surveydb.open_survey(folder, app_version="2")) as store:
        assert store.opened.journal == journal
        drive = make(store, state="stopped")
        if journal == "wal":
            with closing(raw(folder)) as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        store.append(drive.id, TRACK, [fix(1.0), fix(2.0)])
        if journal == "wal":
            main = surveydb._uri(database(folder), "ro&immutable=1")
            with closing(sqlite3.connect(main, uri=True)) as db:
                assert db.execute("SELECT count(*) FROM event").fetchone() == (0,)
        with closing(raw(folder)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE session SET name = 'uncommitted'")
            result = backup.at_start(store, now_ns=NOW)
            assert result == backup.Backup("made", NOW, ())
            assert writer.in_transaction

        saved = copies(folder) / name(1)
        with closing(sqlite3.connect(surveydb._uri(saved, "ro"), uri=True)) as db:
            assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            assert db.execute("SELECT name FROM session").fetchall() == [(drive.name,)]
            with closing(raw(folder)) as live:
                for query in ("SELECT CAST(body AS BLOB) FROM event ORDER BY id",
                              "SELECT * FROM sqlite_sequence ORDER BY name"):
                    assert db.execute(query).fetchall() == live.execute(query).fetchall()
        assert list(copies(folder).iterdir()) == [saved]
        fresh = tmp_path / "fresh"
        database(fresh).parent.mkdir(parents=True)
        shutil.copyfile(saved, database(fresh))
        with closing(surveydb.open_survey(fresh, app_version="2")) as restored:
            assert restored.session(drive.id) == store.session(drive.id)
            assert list(restored.rows(drive.id, TRACK)) == list(store.rows(drive.id, TRACK))
            assert list(restored.lines(drive.id, TRACK)) == list(store.lines(drive.id, TRACK))
            assert restored.check(drive.id) == ()
        assert store.append(drive.id, TRACK, [fix(3.0)]) == 1
        assert store.check(drive.id) == ()


@pytest.fixture
def store(folder):
    with closing(surveydb.open_survey(folder, app_version="2")) as live:
        yield live


def force(folder, when=NOW):
    return backup.before_schema(folder, version=survey_schema.SCHEMA, now_ns=when)


def snapshot(folder):
    return {p.name: p.read_bytes() for p in copies(folder).iterdir()}


@pytest.mark.parametrize("insert", [
    "INSERT INTO removal (session, kind, at, open) VALUES ('a', 'removed', 1, 0)",
    "INSERT INTO import_receipt (session, folder, state, imported_at, files)"
    " VALUES ('a', 'old', 'refused', 1, '[]')",
])
def test_empty_until_a_receipt_or_removal_survives_on_its_own(store, folder, insert):
    assert backup.at_start(store, now_ns=NOW) == backup.Backup("empty", None, ())
    assert not copies(folder).exists()
    with closing(raw(folder)) as db:
        db.execute(insert)
    assert backup.at_start(store, now_ns=NOW).state == "made"


def test_age_boundary_and_clock_reversal_follow_sequence(store, folder):
    make(store)
    assert backup.at_start(store, now_ns=NOW).state == "made"
    for age in (0, DAY - 1, DAY):
        assert backup.at_start(store, now_ns=NOW + age) == backup.Backup("recent", NOW, ())
    later = NOW + DAY + 1
    assert backup.at_start(store, now_ns=later) == backup.Backup("made", later, ())
    assert backup.at_start(store, now_ns=NOW) == backup.Backup("made", NOW, (
        "This computer's clock is earlier than the date of the last survey backup.",))
    assert set(snapshot(folder)) == {name(1), name(2, later), name(3)}
    assert backup.at_start(store, now_ns=NOW + 1) == backup.Backup("recent", NOW, ())


def test_forced_even_when_empty_and_recent_and_only_then_migrate(store, folder, monkeypatch):
    def migrate():
        result = force(folder)
        if result.state == "made":
            with closing(raw(folder)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("PRAGMA user_version = 2")
                db.commit()
        return result

    assert force(folder) == backup.Backup("made", NOW, ())
    mismatch = backup.before_schema(folder, version=2, now_ns=NOW)
    assert mismatch.state == "failed" and mismatch.say and mismatch.latest_ns == NOW
    space = SimpleNamespace(free=0)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: space)
    assert migrate().state == "space"
    with closing(raw(folder)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
    space.free = 10**9
    assert migrate() == backup.Backup("made", NOW, ())
    assert set(snapshot(folder)) == {name(1), name(2)}
    with closing(raw(folder)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
    with closing(sqlite3.connect(copies(folder) / name(2))) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


def test_free_space_uses_the_page_count_in_the_log_too(store, folder, monkeypatch):
    drive = make(store)
    store.append(drive.id, TRACK, [fix(float(i)) for i in range(1000)])
    with closing(raw(folder)) as db:
        size = db.execute("PRAGMA page_size").fetchone()[0]
        needed = 2 * size * db.execute("PRAGMA page_count").fetchone()[0]
    space = SimpleNamespace(free=needed - 1)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: space)
    assert backup.at_start(store, now_ns=NOW) == backup.Backup("space", None, (
        "Survey backup skipped. Free space equal to twice the database size is required.",))
    assert not copies(folder).exists() or not list(copies(folder).iterdir())
    space.free += 1
    assert backup.at_start(store, now_ns=NOW).state == "made"


@pytest.mark.parametrize("reason", ["read_only", "unprotected"])
def test_no_writes_or_acl_changes_when_store_cannot_write_privately(
        store, folder, monkeypatch, reason):
    assert force(folder).state == "made"
    before = snapshot(folder)
    store.opened = replace(store.opened, read_only="busy" if reason == "read_only" else "",
                           private=reason != "unprotected")
    monkeypatch.setattr(win_acl, "owner_only", lambda *a, **kw: pytest.fail("changed ACL"))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened a database"))
    result = backup.at_start(store, now_ns=NOW + DAY + 1)
    assert result.state == reason and result.latest_ns == NOW and result.say
    assert snapshot(folder) == before


def use_connections(monkeypatch, factory):
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=factory, **kw))


def test_read_stays_on_the_first_snapshot_across_a_commit_between_steps(store, folder, monkeypatch):
    assert store.opened.journal == "wal"
    drive = make(store)
    store.append(drive.id, TRACK, [fix(float(i)) for i in range(3000)])
    remaining = []

    class Interleaved(sqlite3.Connection):
        def backup(self, target, *, pages, progress, **options):
            assert self.in_transaction and pages > 0
            assert self.execute("PRAGMA query_only").fetchone() == (1,)

            def between(status, left, total):
                progress(status, left, total)
                if not remaining:
                    assert left > 0
                    store.rename(drive.id, "later")
                remaining.append(left)

            super().backup(target, pages=pages, progress=between, **options)

    use_connections(monkeypatch, Interleaved)
    assert backup.at_start(store, now_ns=NOW).state == "made"
    assert len(remaining) > 1 and remaining[-1] == 0
    assert remaining == sorted(remaining, reverse=True)
    assert store.session(drive.id).name == "later"
    with closing(sqlite3.connect(copies(folder) / name(1))) as db:
        assert db.execute("SELECT name FROM session").fetchall() == [(drive.name,)]


def test_each_copy_checked_once_and_removal_rotates_out(store, folder, monkeypatch):
    drive = make(store)
    checks = []

    class Counting(sqlite3.Connection):
        def execute(self, sql, *args):
            if "quick_check" in sql.lower():
                checks.append(sql)
            return super().execute(sql, *args)

    use_connections(monkeypatch, Counting)
    assert backup.at_start(store, now_ns=NOW).state == "made"
    with closing(raw(folder)) as db:
        db.execute("INSERT INTO removal (session, kind, at, open) VALUES (?, 'removed', 1, 0)",
                   (drive.id,))
        db.execute("DELETE FROM session")
    assert backup.at_start(store, now_ns=NOW + 1).state == "recent"
    for i in range(1, 4):
        assert backup.at_start(store, now_ns=NOW + i * (DAY + 1)).state == "made"
    assert len(checks) == 4
    assert set(snapshot(folder)) == {name(i + 1, NOW + i * (DAY + 1)) for i in range(1, 4)}
    for path in copies(folder).iterdir():
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT id FROM session").fetchall() == []
            assert db.execute("SELECT session FROM removal").fetchall() == [(drive.id,)]


def test_bad_headers_and_other_files_neither_count_nor_get_rotated(store, folder):
    make(store)
    for _ in range(3):
        assert force(folder).state == "made"
    place = copies(folder)
    good = (place / name(3)).read_bytes()
    (place / name(3)).write_bytes(good[:-1])
    (place / name(4)).write_bytes(b"broken")
    (place / name(5)).write_bytes(good[:68] + bytes(4) + good[72:])
    (place / name(6)).write_bytes(good[:60] + (2).to_bytes(4) + good[64:])
    (place / "manual.db").write_bytes(good)
    (place / "unrelated.part").write_bytes(b"pending")
    (place / name(7)).hardlink_to(place / "manual.db")
    before = snapshot(folder)
    result = backup.at_start(store, now_ns=NOW + 1)
    assert result.state == "recent" and result.latest_ns == NOW and result.say
    assert force(folder).state == "made"
    assert snapshot(folder).keys() == before.keys() | {name(8)}
    assert force(folder).state == "made"
    after = snapshot(folder)
    assert after.keys() == (before.keys() - {name(1)}) | {name(8), name(9)}
    assert all(after[k] == v for k, v in before.items() if k != name(1))


def test_truncated_newest_does_not_hide_an_overdue_copy(store, folder):
    make(store)
    assert force(folder, NOW - DAY - 1).state == "made"
    assert force(folder).state == "made"
    newest = copies(folder) / name(2)
    data = newest.read_bytes()
    page = int.from_bytes(data[16:18])
    newest.write_bytes(data[:-page])
    result = backup.at_start(store, now_ns=NOW)
    assert result.state == "made" and result.latest_ns == NOW and result.say
    assert newest.read_bytes() == data[:-page]
    assert (copies(folder) / name(3)).exists()


@pytest.mark.parametrize("fault", [
    "probe", "copy", "busy", "check", "extra_row", "version", "sync", "publish", "folder_sync",
])
def test_failure_preserves_every_prior_copy_and_date(store, folder, monkeypatch, fault):
    for _ in range(3):
        assert force(folder).state == "made"
    before = snapshot(folder)

    def refused(*args, **kwargs):
        raise OSError("private detail")

    class Fault(sqlite3.Connection):
        def backup(self, target, **options):
            if fault == "copy":
                raise sqlite3.OperationalError("private detail")
            if fault == "busy":
                for _ in range(100):
                    options["progress"](sqlite3.SQLITE_BUSY, 0, 0)
                pytest.fail("unbounded retries")
            super().backup(target, **options)
            if fault == "version":
                target.execute("PRAGMA user_version = 0")

        def execute(self, sql, *args):
            if "quick_check" in sql.lower():
                if fault == "check":
                    return super().execute("SELECT 'private detail'")
                if fault == "extra_row":
                    return super().execute("SELECT 'ok' UNION ALL SELECT 'ok'")
            return super().execute(sql, *args)

    use_connections(monkeypatch, Fault)
    for key, module, attr in [("probe", shutil, "disk_usage"), ("sync", os, "fsync"),
                              ("publish", files, "promote"), ("folder_sync", files, "sync_folder")]:
        if fault == key:
            monkeypatch.setattr(module, attr, refused)
    result = force(folder, NOW + 1)
    assert result.state == "failed" and result.latest_ns == NOW and result.say
    assert "private detail" not in str(result.say) and str(folder) not in str(result.say)
    after = snapshot(folder)
    if fault == "folder_sync":
        assert after.pop(name(4, NOW + 1))
    assert after == before


def test_failed_prune_waits_for_another_successful_copy(store, folder, monkeypatch):
    make(store)
    for _ in range(3):
        assert force(folder).state == "made"
    before = snapshot(folder)
    with monkeypatch.context() as patch:
        def refused(path, *, reason):
            assert reason and path.name == name(1)
            raise PermissionError

        patch.setattr(files, "remove_file", refused)
        result = force(folder)
        assert result.state == "made" and result.latest_ns == NOW and result.say
    assert backup.at_start(store, now_ns=NOW).state == "recent"
    after = snapshot(folder)
    assert after.pop(name(4)) and after == before
    assert force(folder).state == "made"
    assert set(snapshot(folder)) == {name(i) for i in range(3, 6)}


@pytest.mark.parametrize("damage", ["missing", "foreign", "newer", "broken", "busy"])
def test_bad_source_is_left_alone_and_prior_date_known(store, folder, damage):
    assert force(folder).state == "made"
    before = snapshot(folder)
    store.close()
    path = database(folder)
    if damage == "missing":
        path.rename(path.with_suffix(".away"))
    elif damage == "broken":
        path.write_bytes(b"broken")
    with ExitStack() as stack:
        if damage in ("foreign", "newer", "busy"):
            db = stack.enter_context(closing(raw(folder)))
            db.execute("PRAGMA journal_mode = DELETE")
            db.execute({"foreign": "PRAGMA application_id = 0", "newer": "PRAGMA user_version = 2",
                        "busy": "BEGIN EXCLUSIVE"}[damage])
        original = None if damage == "missing" else path.read_bytes()
        result = force(folder)
        assert result.state == "failed" and result.latest_ns == NOW and result.say
        assert snapshot(folder) == before
        assert (path.read_bytes() if path.exists() else None) == original


def test_backup_permissions_include_inheritance(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", real_acl)
    with closing(surveydb.open_survey(folder, app_version="2")) as store:
        make(store)
        assert backup.at_start(store, now_ns=NOW).state == "made"
        place = copies(folder)
        saved = place / name(1)
        child = place / "child"
        child.touch()
        if os.name == "nt":
            for path in (place, saved, child):
                acl = win_rights.access_list(path, tmp_path / "acl.txt")
                assert win_rights.allowed(acl) == {win_acl._current_user_sid(), "S-1-5-18"}
        else:
            assert stat.S_IMODE(place.stat().st_mode) == 0o700
            assert stat.S_IMODE(saved.stat().st_mode) == 0o600


@pytest.mark.parametrize("directory", [True, False])
def test_no_data_if_protection_refused(store, folder, monkeypatch, directory):
    if os.name == "nt":
        def protect(path, *, is_dir=False):
            if not is_dir:
                assert path.stat().st_size == 0
            return SimpleNamespace(applied=is_dir != directory)

        monkeypatch.setattr(win_acl, "owner_only", protect)
    else:
        chmod = os.fchmod

        def protect(fd, mode):
            if stat.S_ISDIR(os.fstat(fd).st_mode) == directory:
                raise PermissionError
            chmod(fd, mode)

        monkeypatch.setattr(os, "fchmod", protect)
    result = force(folder)
    assert result.state == "failed" and result.say
    assert snapshot(folder) == {}


def test_scratch_swap_is_reported_and_never_cleaned_up_as_ours(store, folder, monkeypatch):
    def swap(source, target):
        source.rename(source.with_suffix(".elsewhere"))
        source.write_bytes(b"another file")
        raise PermissionError

    monkeypatch.setattr(files, "promote", swap)
    result = force(folder)
    assert result.state == "failed" and len(result.say) >= 2
    assert next(copies(folder).glob("*.part")).read_bytes() == b"another file"


def test_link_swap_during_sync_stops_pruning(store, folder, monkeypatch):
    for _ in range(3):
        assert force(folder).state == "made"
    place = copies(folder)
    oldest = place / name(1)
    manual = place / "manual"
    manual.write_bytes(b"keep")

    def swap(path):
        oldest.rename(place / "moved")
        oldest.hardlink_to(manual)
        return True

    monkeypatch.setattr(files, "sync_folder", swap)
    result = force(folder)
    assert result.state == "made" and result.say
    assert oldest.read_bytes() == manual.read_bytes() == b"keep"
    assert (place / name(4)).is_file()


def test_directory_swap_during_space_probe_is_refused(store, folder, monkeypatch):
    assert force(folder).state == "made"
    saved = copies(folder)
    before = snapshot(folder)

    def swap(path):
        saved.rename(folder / "moved")
        saved.mkdir()
        return SimpleNamespace(free=10**9)

    monkeypatch.setattr(shutil, "disk_usage", swap)
    result = force(folder)
    assert result.state == "failed" and result.say and result.latest_ns == NOW
    assert snapshot(folder) == {}
    assert (folder / "moved" / name(1)).read_bytes() == before[name(1)]


@pytest.mark.parametrize("stage", ["scratch", "final"])
def test_publication_never_replaces_a_competing_file(store, folder, monkeypatch, stage):
    assert force(folder).state == "made"
    place = copies(folder)
    first = (place / name(1)).read_bytes()
    if stage == "scratch":
        monkeypatch.setattr(backup.secrets, "token_hex", lambda n: "ab" * n)
        other = place / ("ab" * 16 + ".part")
        other.write_bytes(b"keep")
    else:
        other = place / name(2)
        promote = files.promote

        def compete(source, target):
            assert target == other
            other.write_bytes(b"keep")
            promote(source, target)

        monkeypatch.setattr(files, "promote", compete)
    result = force(folder)
    assert result.state == "failed" and result.latest_ns == NOW and result.say
    assert snapshot(folder) == {name(1): first, other.name: b"keep"}


def test_no_copy_if_the_database_has_another_link(store, folder):
    store.close()
    other = folder / "second"
    other.hardlink_to(database(folder))
    before = other.read_bytes()
    result = force(folder)
    assert result.state == "failed" and result.latest_ns is None and result.say
    assert other.read_bytes() == before
    assert not copies(folder).exists()
