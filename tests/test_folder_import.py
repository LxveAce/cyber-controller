import copy
import errno
import json
import os
import sqlite3
from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import file_digest
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import pytest

from src.core.drive import folder_import as imp
from src.core.drive import legacy_folder as old
from src.core.drive.checks import untouched
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field import survey_keep as keep
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.security import win_acl
from tests import drive_folders as drives
from tests.test_folder_checks import passes, protect, real, stage
from tests.test_surveydb_write import ask

IN_FOLDER = " The drive stays in its folder."


class Database(sqlite3.Connection):
    """A connection whose next commit can fail, or can be kept without its answer coming back."""

    wal = True
    commit = None

    def execute(self, sql, *args):
        if sql == "COMMIT" and Database.commit:
            failing, Database.commit = Database.commit, None
            if failing == "kept":
                super().execute(sql)
            raise sqlite3.OperationalError("private-name")
        return super().execute(
            sql if Database.wal else sql.replace("journal_mode = WAL", "journal_mode"), *args)


@pytest.fixture(autouse=True)
def protection(monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture(params=["wal", "rollback"])
def journal(request, monkeypatch):
    connect = sqlite3.connect
    monkeypatch.setattr(Database, "wal", request.param == "wal")
    monkeypatch.setattr(Database, "commit", None)
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kw:
                        connect(*args, **{"factory": Database, **kw}))
    return request.param


def opened(root):
    survey = open_survey(root, app_version="1")
    return imp.FolderImporter(survey, SessionStore(root, app_version="1"))


@pytest.fixture
def importer(tmp_path):
    made = opened(tmp_path)
    try:
        yield made
    finally:
        made.close()
        made.survey.close()


def states(importer):
    return {state.session_id: state.state for state in importer.folders()}


def no_scratch(importer):
    staging = importer.survey.folder / "survey" / "staging"
    assert not staging.exists() or not list(staging.iterdir())


def not_moved(importer, *receipts):
    no_scratch(importer)
    assert importer.survey.sessions() == []
    assert keep.receipt_ids(importer.survey) == receipts


def same_rows(importer, path):
    folder = old.read_folder(path)
    for name in old.ROW_FILES[:-1]:
        assert importer.survey.page(path.name, streams.stream(name)) == old.old_page(
            folder, name, 0, 4096)


def verified(importer, path):
    result = importer.compare(stage(importer, path))
    assert isinstance(result, keep.Verified), result
    return result


def wigle(root):
    path = drives.imported_wigle(root)
    store = SessionStore(root)
    drive = store.load(path.name)
    store.save(replace(drive, parts=tuple(replace(p, index=p.index + 1) for p in drive.parts)))
    return path


def test_every_drive_has_one_home(tmp_path, monkeypatch, journal):
    full, few, tagged, torn = moving = [make(tmp_path) for make in (
        drives.clean_full, drives.clean_representative, wigle, drives.torn_partial)]
    lost, unread, busy, wrong = [make(tmp_path) for make in (
        drives.damaged_middle, drives.clean_full, drives.clean_full, drives.clean_full)]
    (unread / "session.json").write_bytes(b"{")
    passes(monkeypatch)
    alone = imp.MODULES["map"].check
    fault = keep.Difference("map", "folder", None, None, None)
    monkeypatch.setattr(imp.MODULES["map"], "check", lambda pair: keep.CheckResult(
        (fault,)) if pair.staged.session == wrong.name else alone(pair))
    expected = {**dict.fromkeys([p.name for p in moving], "admitted"), lost.name: "refused",
                wrong.name: "refused", unread.name: "unreadable", busy.name: "waiting"}
    with protect(tmp_path / "sessions"):
        importer = opened(tmp_path)
        assert importer.survey.opened.journal == journal
        with importer.store.claim(busy.name):
            done = importer.import_all()
        assert {s.session_id: s.state for s in done} == expected
        assert [s.session_id for s in done] == sorted(expected)
        assert "recording" in next(s.say for s in done if s.session_id == busy.name)
        no_scratch(importer)
        importer.survey.close()
        importer = opened(tmp_path)
        try:
            assert states(importer) == expected
            assert {d.id for d in importer.survey.sessions()} == {p.name for p in moving}
            assert set(keep.receipt_ids(importer.survey)) == {
                name for name, state in expected.items() if state in ("admitted", "refused")}
            for path in moving:
                assert keep.receipt(importer.survey, path.name).state == "admitted"
                same_rows(importer, path)
            kept = importer.survey.lines(torn.name, streams.OBSERVATIONS, part=2)
            assert [json.loads(line.text)["seq"] for line in kept] == [3]

            first = keep.receipt(importer.survey, lost.name)
            assert isinstance(importer.import_folder(lost.name), imp.Refused)
            assert keep.receipt(importer.survey, lost.name).differences == first.differences
            monkeypatch.setattr(imp.MODULES["map"], "check", alone)
            importer.import_all()
            assert states(importer) == {**expected, busy.name: "admitted"}
            assert importer.import_folder(wrong.name) == importer.survey.session(wrong.name)
            assert states(importer)[wrong.name] == "admitted"
            no_scratch(importer)
        finally:
            importer.survey.close()


def test_a_refusal_reads_the_same_after_a_restart(tmp_path):
    clean, lost = drives.clean_full(tmp_path), drives.damaged_middle(tmp_path)
    importer = opened(tmp_path)
    with patch.object(imp, "refuse", wraps=keep.refuse) as refuse:
        assert isinstance(importer.import_folder(clean.name), imp.Refused)
        assert isinstance(importer.import_folder(lost.name), imp.Refused)
    assert refuse.call_count == 2
    importer.survey.close()
    importer = opened(tmp_path)
    try:
        first, second = importer.folders()
        assert (first.state, second.state) == ("refused", "refused")
        assert first.say == "The finished files check is not ready." + IN_FOLDER
        assert second.say == ("The parts check found a difference in part 1, line 2."
                              " There are 4 more." + IN_FOLDER)
        assert keep.receipt(importer.survey, lost.name).notes == (keep.PartNote("short", 1),)
        assert importer.survey.sessions() == []
    finally:
        importer.survey.close()


@pytest.mark.parametrize("change", ["same", "content", "added", "missing", "case", "link",
                                    "during"])
def test_final_inventory_and_commit_share_the_writer_lock(tmp_path, importer, monkeypatch, change):
    path = drives.clean_full(tmp_path)
    file = path / "track.jsonl"
    other = path / "extra.txt"
    other.write_bytes(b"original")
    passes(monkeypatch)
    proof = verified(importer, path)
    before = other.stat()

    def write(data):
        other.write_bytes(data)
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))

    if change == "same":
        other.rename(tmp_path / "aside")
        write(b"original")
    elif change == "content":
        write(b"modified")
    elif change == "added":
        (path / "new.txt").write_bytes(b"")
    elif change == "missing":
        other.unlink()
    elif change == "case":
        file.rename(path / "TRACK.jsonl")
    elif change == "link":
        linked = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == other or linked(p))
    else:
        def changed(handle, algorithm):
            result = file_digest(handle, algorithm)
            if Path(handle.name) == other:
                write(b"modified and longer")
            return result
        monkeypatch.setattr(untouched, "file_digest", changed)
    with patch.object(imp, "admit_from", side_effect=AssertionError("copied a changed drive")):
        result = importer.admit(proof)
    assert {check for check, _, _ in real(result)} == {"untouched"}
    assert result.files == proof.staged.files
    not_moved(importer)


def in_thread(run):
    found = []
    thread = Thread(target=lambda: found.append(run()))
    thread.start()
    thread.join(30)
    assert found, "the store was locked"
    return found[0]


def in_use(store, path):
    try:
        with store.claim(path.name):
            return False
    except ValueError:
        return True


def test_a_writer_waits_from_the_last_check_to_the_commit(tmp_path, importer, monkeypatch):
    path, other = drives.clean_full(tmp_path), drives.clean_full(tmp_path)
    store, main = importer.store, importer.survey
    passes(monkeypatch)
    seen = []

    def free():
        taken = store._io.acquire(blocking=False)
        if taken:
            store._io.release()
        return taken

    def write():
        store.append(other.name, "track", [{"late": True}])
        seen.append("written")

    def compared(pair):
        in_thread(lambda: (store.append(other.name, "track", [{"early": True}]), True))
        seen.append("compared")
        return keep.CheckResult(())

    monkeypatch.setattr(imp.MODULES["map"], "check", compared)
    proof = verified(importer, path)
    writer = Thread(target=write)
    inventory, admit, discard = untouched.inventory, imp.admit_from, importer._discard

    def checked(*args):
        writer.start()
        assert not in_thread(free) and in_use(store, path)
        seen.append("checked")
        return inventory(*args)

    def admitted(*args):
        assert not in_thread(free) and in_use(store, path)
        drive = admit(*args)
        assert not in_thread(free) and in_use(store, path)
        assert main.session(path.name) == drive
        seen.append("admitted")
        return drive

    def discarded():
        assert not in_use(store, path)
        writer.join(30)
        seen.append("discarded")
        discard()

    monkeypatch.setattr(untouched, "inventory", checked)
    monkeypatch.setattr(imp, "admit_from", admitted)
    monkeypatch.setattr(importer, "_discard", discarded)
    assert importer.admit(proof).id == path.name
    assert seen == ["compared", "checked", "admitted", "written", "discarded"]


@pytest.mark.parametrize("held", ["claim", "active"])
def test_a_recording_that_starts_after_the_comparison_waits(tmp_path, importer, monkeypatch, held):
    path = drives.clean_full(tmp_path)
    passes(monkeypatch)
    proof = verified(importer, path)
    with protect(path), monkeypatch.context() as patched:
        with patch.object(imp, "admit_from", side_effect=AssertionError("copied")), \
                pytest.raises(imp.ImportWaiting) as caught:
            if held == "claim":
                with importer.store.claim(path.name):
                    importer.admit(proof)
            else:
                # A recording can begin until the claim is taken, so it is asked about after.
                patched.setattr(imp.DriveRecorder, "active", lambda s, name: in_use(s, path))
                importer.admit(proof)
        assert caught.value.reason == "recording"
    not_moved(importer)
    assert importer.import_folder(path.name).id == path.name


@pytest.mark.parametrize("fault", ["stage", "write", "full", "commit", "kept", "cleanup", "refusal",
                                   "collision", "readonly", "source"])
def test_no_partial_admission_or_stray_stage(tmp_path, monkeypatch, caplog, journal, fault):
    path, earlier = drives.clean_full(tmp_path), drives.damaged_middle(tmp_path)
    importer = opened(tmp_path)
    main = importer.survey
    passes(monkeypatch)
    importer.import_folder(earlier.name)
    before = keep.receipt(main, earlier.name)
    sibling = tmp_path / "survey" / "staging" / "other"
    sibling.mkdir()
    (sibling / "keep").write_bytes(b"keep")
    try:
        with protect(tmp_path / "sessions", sibling):
            proof = verified(importer, path)
            if fault == "stage":
                proof.staged.store.rename(path.name, "changed")
                result = importer.admit(proof)
                assert real(result) == [("untouched", "folder", None)]
            elif fault == "cleanup":
                with patch.object(Path, "rmdir", side_effect=OSError("private-name")):
                    assert importer.admit(proof) == main.session(path.name)
                assert "Could not clean up" in caplog.text
            elif fault == "refusal":
                importer.close()
                with monkeypatch.context() as once:
                    once.setattr(imp.MODULES["map"], "check", lambda pair: keep.CheckResult(
                        (keep.Difference("map", "folder", None, None, None),)))
                    with patch.object(keep, "_keep_receipt", side_effect=OSError("private-name")), \
                            pytest.raises(OSError, match="Could not read or write"):
                        importer.import_folder(path.name)
            else:
                error, target = OSError, (keep, "_keep_receipt")
                raised = sqlite3.OperationalError("private-name")
                if fault == "full":
                    raised.sqlite_errorcode = sqlite3.SQLITE_FULL
                    error = imp.ImportWaiting
                elif fault in ("commit", "kept"):
                    target = None
                    monkeypatch.setattr(Database, "commit", fault)
                elif fault == "collision":
                    error, target = old.FolderUnreadable, (keep, "_refuse_taken")
                    raised = FileExistsError("private-name")
                elif fault == "readonly":
                    error, target = SurveyReadOnly, None
                    main.opened = replace(main.opened, read_only="read only")
                elif fault == "source":
                    target, raised = (untouched, "_unchanged"), PermissionError("private-name")
                with pytest.raises(error) as caught:
                    if target:
                        with patch.object(*target, side_effect=raised):
                            importer.admit(proof)
                    else:
                        importer.admit(proof)
                assert "private-name" not in str(caught.value)
                main.opened = replace(main.opened, read_only="")
            moved = fault in ("cleanup", "kept")
            assert [d.id for d in main.sessions()] == ([path.name] if moved else [])
            receipts = {earlier.name, *([path.name] if moved else [])}
            assert set(keep.receipt_ids(main)) == receipts
            assert keep.receipt(main, earlier.name) == before
            with pytest.raises(ValueError):
                importer.admit(proof)
            if moved:
                assert states(importer)[path.name] == "admitted"
                with patch.object(imp, "adopt", side_effect=AssertionError("copied twice")), \
                        pytest.raises(old.FolderUnreadable, match="already moved"):
                    importer.import_folder(path.name)
            else:
                assert importer.import_folder(path.name).id == path.name
            assert [d.id for d in main.sessions()] == [path.name]
            children = list(sibling.parent.iterdir())
            assert len(children) == (2 if fault == "cleanup" else 1) and sibling in children
        assert "private-name" not in caplog.text
    finally:
        importer.close()
        main.close()


def test_only_the_current_comparison_can_move(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    passes(monkeypatch)
    proof = verified(importer, path)
    with pytest.raises(ValueError):
        importer.admit(copy.copy(proof))
    with pytest.raises(ValueError):
        imp.FolderImporter(importer.survey, importer.store).admit(proof)
    with pytest.raises(imp.ImportWaiting, match="busy"):
        importer.import_folder(path.name)
    assert proof.staged.store.session(path.name).id == path.name
    importer.close()
    with pytest.raises(ValueError):
        importer.admit(proof)
    not_moved(importer)
    proof = verified(importer, path)
    assert importer.admit(proof).id == path.name
    with pytest.raises(ValueError):
        importer.admit(proof)


def test_folders_retry_cancel_and_order(tmp_path, importer, monkeypatch):
    store = importer.store
    late, early, twin, busy, large = paths = [drives.clean_full(tmp_path) for _ in range(5)]
    for path, started in zip(paths, (400, 100, 100, 50, 200)):
        store.save(replace(store.load(path.name), started_at=float(started)))
    passes(monkeypatch)
    tried, checks = [], []
    run, adopt = importer._stage, imp.adopt

    def attempt(name):
        tried.append(name)
        return run(name)

    def full(main, scratch, drive, files):
        if drive.id == large.name:
            raise OSError(28, "private-name")
        return adopt(main, scratch, drive, files)

    def cancel():
        checks.append(len(tried))
        return len(tried) == 2

    monkeypatch.setattr(importer, "_stage", attempt)
    monkeypatch.setattr(imp, "adopt", full)
    monkeypatch.setattr(imp.DriveRecorder, "active", lambda s, name: name == busy.name or None)
    done = {s.session_id: s for s in importer.import_all(cancelled=cancel)}
    # The active drive's manifest is not read, so its start is not known.
    assert tried == [busy.name, early.name] and checks == [0, 1, 2]
    assert list(done) == sorted(p.name for p in paths)
    assert done[early.name].state == "admitted"
    assert {done[p.name].state for p in (late, twin, busy, large)} == {"waiting"}
    assert "recording" in done[busy.name].say

    tried.clear()
    done = {s.session_id: s for s in importer.import_all()}
    assert tried == [busy.name, twin.name, large.name, late.name]
    assert done[large.name].say == "Not enough room to move this drive."
    assert done[large.name].state == "waiting" and done[late.name].state == "admitted"
    assert keep.receipt(importer.survey, large.name) is None
    no_scratch(importer)

    monkeypatch.setattr(imp, "adopt", adopt)
    with patch.object(importer.survey, "revision", side_effect=OSError("private-name")), \
            pytest.raises(OSError, match="Could not read or write"):
        importer.import_all()


def test_folders_tell_what_became_of_each(tmp_path, importer, monkeypatch):
    main, store = importer.survey, importer.store
    with patch("time.time", lambda: 1700000000.0):
        hidden = main.create(name="", origin="import", sources=(), row_policy="full")
    taken = drives.clean_full(tmp_path)
    assert taken.name == hidden.id and not main.sessions()
    same, gone, edited, changed, linked, returned, retired, refused, dead = [
        drives.clean_full(tmp_path) for _ in range(9)]
    passes(monkeypatch)
    for path in (same, gone, edited, changed, linked, returned, retired):
        importer.import_folder(path.name)
    keep.refuse(main, refused.name, (keep.FileStamp("session.json", 1, "0" * 64, (1, 1, 1),
                                                    0, 0, False),),
                (keep.Difference("bytes", "file-1", None, None, None),
                 keep.Difference("boards", "pending", None, None, None)))
    gone.rename(tmp_path / "aside")
    main.rename(edited.name, "new name")
    with (changed / "track.jsonl").open("ab") as file:
        file.write(b"{}\n")
    with closing(sqlite3.connect(tmp_path / "survey" / "survey.db")) as db, db:
        for path, state in ((returned, "returned"), (retired, "retired")):
            db.execute("DELETE FROM session WHERE id = ?", (path.name,))
            db.execute("UPDATE import_receipt SET state = ? WHERE session = ?", (state, path.name))
    (dead / "session.json").unlink()
    (tmp_path / "sessions" / "notes.txt").write_bytes(b"")
    (tmp_path / "sessions" / "private-name").mkdir()
    fresh = store.create("live", "")
    is_link = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == linked or is_link(p))
    monkeypatch.setattr(imp.DriveRecorder, "active", lambda s, name: name == fresh.id or None)

    before = [keep.receipt(main, id) for id in keep.receipt_ids(main)]
    changes = ask(tmp_path, "SELECT id, revision FROM session")
    with protect(tmp_path / "sessions"), \
            patch.object(store, "claim", side_effect=AssertionError("claimed")), \
            patch.object(imp, "open_survey", side_effect=AssertionError("staged")), \
            patch.object(untouched, "file_digest", side_effect=AssertionError("hashed")):
        found = importer.folders()
    assert [s.session_id for s in found] == sorted(s.session_id for s in found)
    assert {s.session_id: s.state for s in found} == {
        taken.name: "unreadable", same.name: "admitted", gone.name: "changed",
        edited.name: "admitted", changed.name: "changed", linked.name: "changed",
        returned.name: "returned", retired.name: "retired", refused.name: "refused",
        dead.name: "unreadable", "private-name": "unreadable", fresh.id: "waiting"}
    say = {s.session_id: s.say for s in found}
    assert say[refused.name] == ("The bytes check found a difference in file 1."
                                 " There is 1 more." + IN_FOLDER)
    assert "already exists" in say[taken.name] and "recording" in say[fresh.id]
    assert "session.json is missing" in say[dead.name]
    for state in found:
        assert state.path == tmp_path / "sessions" / state.session_id
        assert "private-name" not in state.say and str(tmp_path) not in state.say

    for path in (taken, same, gone, returned, retired):
        with patch.object(imp, "adopt", side_effect=AssertionError("copied")), \
                pytest.raises(old.FolderUnreadable):
            importer.import_folder(path.name)
    assert [keep.receipt(main, id) for id in keep.receipt_ids(main)] == before
    assert ask(tmp_path, "SELECT id, revision FROM session") == changes

    # The first answer can be older than a move that ends between the two reads.
    answers = [None]
    with patch.object(imp, "receipt", lambda *args: (
            answers.pop() if answers else keep.receipt(*args))):
        assert importer._look(same.name, same)[1].state == "admitted"
    with closing(sqlite3.connect(tmp_path / "survey" / "survey.db")) as db, db:
        db.execute("DELETE FROM session WHERE id = ?", (same.name,))
    with pytest.raises(OSError, match="Could not read or write"):
        importer.folders()


@pytest.mark.parametrize("fault", ["manifest", "id", "case", "inner link", "root link", "empty"])
def test_a_listing_reads_no_more_than_it_may(tmp_path, importer, monkeypatch, fault):
    if fault == "empty":
        assert importer.folders() == importer.import_all() == []
        return
    path = drives.clean_full(tmp_path)
    reason = "invalid session.json"
    if fault == "manifest":
        (path / "session.json").write_bytes(b'{"private-name"')
    elif fault == "id":
        data = json.loads((path / "session.json").read_bytes())
        (path / "session.json").write_text(json.dumps(dict(data, id="20010101-120000")))
    elif fault == "case":
        (path / "track.jsonl").rename(path / "TRACK.jsonl")
        reason = "unexpected spelling of a recording file"
    else:
        target = path / "track.jsonl" if fault == "inner link" else path.parent
        reason = "unexpected link at track.jsonl"
        original = Path.is_junction
        monkeypatch.setattr(Path, "is_junction", lambda p: p == target or original(p))
    with protect(path):
        if fault == "root link":
            with pytest.raises(old.FolderUnreadable):
                importer.folders()
            return
        found, = importer.folders()
        assert found == imp.FolderState(path.name, path, "unreadable",
                                        f"This drive stays in its folder: {reason}.")
        assert importer.import_all() == [found]
    not_moved(importer)


def refusing(pair):
    return keep.CheckResult((keep.Difference("map", "folder", None, None, None),))


def busy(attempt, *args):
    try:
        attempt(*args)
    except imp.ImportWaiting as exc:
        return exc.reason
    return "ran"


def test_an_unfinished_file_import_waits_until_it_ends(tmp_path, importer, monkeypatch):
    path = wigle(tmp_path)
    store = importer.store
    done = store.load(path.name)
    passes(monkeypatch)
    for state in ("waiting", "running", "stopping"):
        store.save(replace(done, state=state))
        with protect(path):
            found, = importer.import_all()
            assert found.state == "waiting" and "importing" in found.say
            assert importer.folders() == [found]
            assert busy(importer.import_folder, path.name) == "recording"
        not_moved(importer)
    store.save(done)
    assert [found.state for found in importer.import_all()] == ["admitted"]


def test_a_drive_refused_since_the_list_was_made_is_left_alone(tmp_path, importer, monkeypatch):
    path, moved = drives.clean_full(tmp_path), drives.clean_full(tmp_path)
    passes(monkeypatch)
    other = imp.FolderImporter(importer.survey, importer.store)

    def cancelled():
        if not keep.receipt_ids(importer.survey):
            other.import_folder(moved.name)
            with patch.object(imp.MODULES["map"], "check", refusing):
                other.import_folder(path.name)
        return False

    with protect(tmp_path / "sessions"), \
            patch.object(importer, "_stage", side_effect=AssertionError("tried again")):
        done = importer.import_all(cancelled=cancelled)
    assert [state.state for state in done] == ["refused", "admitted"]
    assert "map check found" in done[0].say
    assert done == importer.folders()


@pytest.mark.parametrize("phase", ["_compared", "_admit"])
@pytest.mark.parametrize("method", ["iterdir", "stat", "open"])
@pytest.mark.parametrize("often", ["once", "always"])
def test_a_failed_read_is_no_difference(tmp_path, importer, monkeypatch, phase, method, often):
    path = drives.clean_full(tmp_path)
    passes(monkeypatch)
    with patch.object(imp.MODULES["map"], "check", refusing):
        importer.import_folder(path.name)
    before = keep.receipt(importer.survey, path.name)
    run, check = getattr(importer, phase), untouched.inventory
    target = path if method == "iterdir" else path / "track.jsonl"
    original, hits = getattr(Path, method), []

    def fail(file, *args, **kwargs):
        if file == target and (often == "always" or not hits):
            hits.append(file)
            raise OSError(errno.EIO, "private-name")
        return original(file, *args, **kwargs)

    def checked(*args):
        with patch.object(Path, method, fail):
            return check(*args)

    def attempt(handle):
        with patch.object(untouched, "inventory", checked):
            return run(handle)

    monkeypatch.setattr(importer, phase, attempt)
    with protect(path), pytest.raises(OSError, match="Could not read or write"):
        importer.import_folder(path.name)
    assert hits
    not_moved(importer, path.name)
    assert keep.receipt(importer.survey, path.name) == before


def test_a_folder_that_goes_away_is_still_a_difference(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    passes(monkeypatch)
    proof = verified(importer, path)
    path.rename(tmp_path / "aside")
    assert real(importer.admit(proof)) == [("untouched", "folder", None)]


def test_a_change_found_by_the_last_check_is_kept_as_the_reason(tmp_path, monkeypatch, journal):
    path = drives.clean_full(tmp_path)
    importer = opened(tmp_path)
    passes(monkeypatch)
    admit = importer._admit

    def late(proof):
        (path / "extra.txt").write_bytes(b"late")
        return admit(proof)

    monkeypatch.setattr(importer, "_admit", late)
    result = importer.import_folder(path.name)
    importer.survey.close()
    importer = opened(tmp_path)
    try:
        not_moved(importer, path.name)
        kept = keep.receipt(importer.survey, path.name)
        assert (kept.state, kept.differences) == ("refused", result.differences)
        assert importer.folders()[0].say == (
            "The untouched check found a difference in the folder." + IN_FOLDER)
    finally:
        importer.survey.close()


def test_one_attempt_lasts_until_its_refusal_is_kept(tmp_path, importer, monkeypatch):
    path, other = drives.clean_full(tmp_path), drives.clean_full(tmp_path)
    passes(monkeypatch)
    monkeypatch.setattr(imp.MODULES["map"], "check", refusing)
    compare, seen = importer._compared, []

    def overlap():
        for attempt in (importer.import_folder, importer.stage):
            seen.append(in_thread(lambda: busy(attempt, other.name)))
        seen.append(busy(importer.import_folder, other.name))

    def compared(staged):
        result = compare(staged)
        if not seen:
            overlap()
        return result

    def kept(*args, **kwargs):
        if len(seen) == 3:
            overlap()
        assert busy(importer.stage, other.name) == "busy"
        return keep.refuse(*args, **kwargs)

    monkeypatch.setattr(importer, "_compared", compared)
    monkeypatch.setattr(imp, "refuse", kept)
    assert isinstance(importer.import_folder(path.name), imp.Refused)
    assert seen == ["busy"] * 6
    not_moved(importer, path.name)
    monkeypatch.undo()
    assert importer.stage(other.name).session == other.name


@pytest.mark.parametrize("held", ["claim", "active"])
def test_a_recording_that_starts_while_comparing_is_not_refused(
        tmp_path, importer, monkeypatch, held):
    path = drives.clean_full(tmp_path)
    compare = importer._compared
    with ExitStack() as recording:
        def compared(staged):
            if held == "claim":
                recording.enter_context(importer.store.claim(path.name))
            else:
                monkeypatch.setattr(imp.DriveRecorder, "active", lambda s, name: in_use(s, path))
            return compare(staged)

        monkeypatch.setattr(importer, "_compared", compared)
        found, = importer.import_all()
        assert found.state == "waiting" and "recording" in found.say
        not_moved(importer)


def test_a_scratch_folder_that_cannot_be_listed_is_removed(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    staging = importer.survey.folder / "survey" / "staging"
    original = Path.iterdir

    def fail(where):
        if where.parent == staging:
            raise OSError(errno.EIO, "private-name")
        return original(where)

    with patch.object(Path, "iterdir", fail), pytest.raises(OSError):
        importer.stage(path.name)
    not_moved(importer)


@pytest.mark.parametrize("name", ["other", "survey/survey.db", "survey/"])
@pytest.mark.parametrize("listed", [True, False])
def test_a_scratch_folder_with_a_strangers_file_is_left(tmp_path, importer, name, listed):
    path = drives.clean_full(tmp_path)
    staging = importer.survey.folder / "survey" / "staging"
    make, listing = Path.mkdir, Path.iterdir

    def planted(where, *args, **kwargs):
        make(where, *args, **kwargs)
        if where.parent == staging:
            file = where / name
            make(file if name.endswith("/") else file.parent, exist_ok=True)
            if not name.endswith("/"):
                file.write_bytes(b"keep")

    def fail(where):
        if not listed and staging in where.parents:
            raise OSError(errno.EIO, "private-name")
        return listing(where)

    with patch.object(Path, "mkdir", planted), patch.object(Path, "iterdir", fail), \
            pytest.raises(OSError):
        importer.stage(path.name)
    child, = staging.iterdir()
    left = child / name
    assert left.is_dir() if name.endswith("/") else left.read_bytes() == b"keep"


def test_a_database_put_into_the_new_survey_folder_is_left(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    make = Path.mkdir

    def planted(where, *args, **kwargs):
        make(where, *args, **kwargs)
        if where.parent.parent == importer._staging:
            (where / "survey.db").write_bytes(b"keep")

    with patch.object(Path, "mkdir", planted), pytest.raises(OSError):
        importer.stage(path.name)
    child, = importer._staging.iterdir()
    assert (child / "survey" / "survey.db").read_bytes() == b"keep"


@pytest.mark.parametrize("name", ["other", "survey/other"])
def test_cleanup_leaves_a_file_that_came_later(tmp_path, importer, caplog, name):
    path = drives.clean_full(tmp_path)
    child = stage(importer, path).store.folder
    (child / name).write_bytes(b"keep")
    importer.close()
    assert [p for p in child.rglob("*") if p.is_file()] == [child / name]
    assert (child / name).read_bytes() == b"keep"
    assert "Could not clean up" in caplog.text


def test_cleanup_leaves_a_folder_put_in_place_of_the_survey(tmp_path, importer, caplog):
    path = drives.clean_full(tmp_path)
    staged = stage(importer, path)
    inner = staged.store.folder / "survey"
    staged.store.close()
    inner.rename(inner.with_name("aside"))
    inner.mkdir()
    (inner / "survey.db").write_bytes(b"keep")
    importer.close()
    assert (inner / "survey.db").read_bytes() == b"keep"
    assert "Could not clean up" in caplog.text


@pytest.mark.parametrize("threaded", [False, True])
@pytest.mark.parametrize("phase", ["_look", "_stage", "_compared", "_admit"])
def test_importers_of_one_survey_take_turns(tmp_path, monkeypatch, journal, phase, threaded):
    path = drives.clean_full(tmp_path)
    importer = opened(tmp_path)
    passes(monkeypatch)
    other = imp.FolderImporter(importer.survey, importer.store)
    run, seen, calls = getattr(importer, phase), [], []

    def second():
        with patch.object(imp.MODULES["map"], "check", refusing):
            return [busy(step, path.name) for step in (other.import_folder, other.stage)]

    def first(*args):
        calls.append(args)
        # The first look only makes the list.
        if phase != "_look" or len(calls) == 2:
            seen.extend(in_thread(second) if threaded else second())
        return run(*args)

    monkeypatch.setattr(importer, phase, first)
    try:
        with protect(path):
            assert [found.state for found in importer.import_all()] == ["admitted"]
        assert seen == ["busy", "busy"]
        assert keep.receipt(importer.survey, path.name).state == "admitted"
        monkeypatch.undo()
        assert [found.state for found in other.import_all()] == ["admitted"]
        no_scratch(importer)
    finally:
        importer.survey.close()


class Counted:
    """The survey's lock, counting how often it is taken."""

    def __init__(self, lock):
        self.lock, self.release, self.taken = lock, lock.release, 0

    def acquire(self, *args):
        assert args == (False,), "waited for the lock"
        taken = self.lock.acquire(*args)
        self.taken += taken
        return taken


def test_an_attempt_keeps_its_turn_between_steps(tmp_path, monkeypatch, journal):
    moved, stays = drives.clean_full(tmp_path), drives.clean_full(tmp_path)
    importer = opened(tmp_path)
    passes(monkeypatch)
    monkeypatch.setattr(imp.MODULES["map"], "check", lambda pair: (
        refusing(pair) if pair.staged.session == stays.name else keep.CheckResult(())))
    lock, seen = importer._lock, []
    importer._lock = Counted(lock)

    def free():
        taken = lock.acquire(blocking=False)
        if taken:
            lock.release()
        return taken

    def hook(place, name):
        run = getattr(place, name)

        def asked(*args, **kwargs):
            seen.append((name, in_thread(free)))
            return run(*args, **kwargs)
        monkeypatch.setattr(place, name, asked)

    for name in ("_look", "_stage", "_compared", "_admit"):
        hook(importer, name)
    hook(imp, "refuse")
    try:
        found = {state.session_id: state.state for state in importer.import_all()}
        assert found == {moved.name: "admitted", stays.name: "refused"}
        steps = ("_look", "_stage", "_compared", "_admit", "_look", "_stage", "_compared", "refuse")
        # The list itself is made without the turn.
        assert seen == [("_look", True)] * 2 + [(name, False) for name in steps]
        # Once for each drive, so there is no moment between two steps without it.
        assert importer._lock.taken == 2 and free()
    finally:
        importer.survey.close()


@pytest.mark.parametrize("step", ["_compared", "_admit"])
def test_an_attempt_that_is_stopped_leaves_the_importer_idle(tmp_path, monkeypatch, journal, step):
    path = drives.clean_full(tmp_path)
    importer = opened(tmp_path)
    passes(monkeypatch)
    try:
        with protect(path):
            with patch.object(importer, step, side_effect=RuntimeError("stopped")), \
                    pytest.raises(RuntimeError):
                importer.import_folder(path.name)
            not_moved(importer)
            assert importer.import_folder(path.name).id == path.name
        no_scratch(importer)
    finally:
        importer.survey.close()
