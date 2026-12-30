import json
from contextlib import closing
from dataclasses import replace

import pytest

from src.core.aircraft.files import preview_recovery
from src.core.drive import import_writer, session_files
from src.core.drive.front import FilesNotHere, Front, Home
from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.streams import AIRCRAFT, ALERTS, MESH_NODES, OBSERVATIONS
from src.core.field.surveydb import SurveyReadOnly
from src.integrations.quartermaster import importer
from src.integrations.quartermaster.importer import Importer, ReviewRequired
from src.ui.web.workspace.handlers import parity_radio_log_files as radio
from tests import test_importparts as parts
from tests.test_folder_out import link_to
from tests.test_importparts import FIRST, LARGE, NOW, NOWHERE, SECOND, csv, opened, original
from tests.test_importwrite import pair
from tests.test_qm_import import STAMP, STEM
from tests.test_survey_keep import unmarked
from tests.test_surveydb_write import ask, dump
from tests.workspace.test_parity_radio_log_files import aircraft

fixed = parts.fixed
survey = parts.survey
RECON = "recon_" + STAMP + ".jsonl"
ALERT = json.dumps(dict(time=NOW, transport="wifi", category="other",
                        address="one", confidence="low", alert=True)).encode() + b"\n"


@pytest.fixture
def front(survey):
    return Front(SessionStore(survey.folder, app_version="2.1.0"), survey, "")


def stage(view, inputs):
    load = Importer(view, view.folders.root / "imports")
    return load, [load.stage(name, data)["id"] for name, data in inputs.items()]


def test_same_reviewed_files_and_records_in_both_homes(front, tmp_path):
    recovery = preview_recovery([aircraft(1)], [])
    inputs = {FIRST: LARGE, RECON: ALERT,
              **{name: item.data for name, item in recovery.missing.items()},
              STEM + ".mesh.json.gz": pair().files[radio.GZ], SECOND: NOWHERE}
    old = Front(SessionStore(tmp_path / "old", app_version="2.1.0"), None, "")
    folder, ids = stage(old, inputs)
    before = folder.commit(ids, {"name": "Trip"})
    database, ids = stage(front, inputs)
    saved = database.commit(ids, {"name": "Trip"}, home=Home.DATABASE)
    assert unmarked(saved) == before and front.sessions() == [saved]
    assert [part.rows for part in saved.parts] == [1000, 0]
    assert front.database.check(saved.id) == ()
    for source, part in [(OBSERVATIONS, None), (OBSERVATIONS, 1), (OBSERVATIONS, 2),
                         (ALERTS, None), (AIRCRAFT, None), (MESH_NODES, None)]:
        left = old.records(before.id, source, part=part)
        right = front.records(saved.id, source, part=part)
        assert list(left) == list(right)
        assert left.damaged == right.damaged == 0
    directory = front.folders.folder(saved.id)
    assert not (directory / "session.json").exists()
    for file in saved.files:
        assert session_files.open_original(directory / "originals", file) == inputs[file.name]
        assert old.read_file(before.id, "originals", file.name) == inputs[file.name]
        with pytest.raises(FilesNotHere):
            front.read_file(saved.id, "originals", file.name)
    for part in saved.parts:
        with pytest.raises(FileNotFoundError):
            old.read_file(before.id, "parts", part.filename)
        with pytest.raises(FilesNotHere):
            front.read_file(saved.id, "parts", part.filename)


def test_database_import_refuses_a_linked_sessions_directory(front, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link_to(front.folders.root / "sessions", target)
    with pytest.raises(ValueError, match="unexpected link in session storage"):
        with import_writer.begin(front, Home.DATABASE, "Trip", ()):
            pytest.fail("The import followed a link.")
    assert list(target.iterdir()) == []
    assert ask(front.database.folder, "SELECT id FROM session") == []
    assert ask(front.database.folder, "SELECT open, files_left FROM removal") == [(0, "[]")]


def test_empty_file_still_has_a_complete_part(front):
    data = csv()
    file, _ = original(FIRST, data)
    part = DrivePart(1, FIRST, file.kind, 0, file.bytes, file.sha256, "complete", file.imported_at)
    with import_writer.begin(front, Home.DATABASE, "Empty", ()) as writer:
        writer.original(file, data)
        saved = writer.finish([part], {"rows": 0})
    assert front.session(saved.id).parts == (part,)


def test_recovery_and_radio_pair_in_the_database(front):
    recovery = preview_recovery([aircraft(1)], front)
    saved = recovery.save(front, home=Home.DATABASE)
    assert front.home(saved.id) is Home.DATABASE
    assert front.session(saved.id) == saved
    assert not preview_recovery([aircraft(1)], front).missing
    planned = pair()
    key = planned.save(front, home=Home.DATABASE)
    assert front.home(key) is Home.DATABASE
    assert list(front.records(key, MESH_NODES)) == planned.rows
    for _ in range(2):
        assert radio._reopen(front, key).files == planned.files
        assert radio._existing(front, planned) == key


@pytest.mark.parametrize("home", list(Home))
def test_duplicate_in_the_other_home_is_refused(front, home):
    load, ids = stage(front, {FIRST: LARGE})
    saved = load.commit(ids, {}, home=home)
    other = Home.DATABASE if home is Home.FOLDER else Home.FOLDER
    again = load.stage(SECOND, LARGE)
    assert again["duplicate"]
    with pytest.raises(ReviewRequired):
        load.commit([again["id"]], {}, home=other)
    assert front.sessions() == [saved]
    fresh = load.stage(SECOND, NOWHERE)
    assert front.home(load.commit([fresh["id"]], {}, home=other).id) is other


@pytest.mark.parametrize("entry", ["logs", "recovery", "radio"])
@pytest.mark.parametrize("missing", [True, False])
def test_unavailable_or_read_only_never_falls_back(front, entry, missing):
    root = front.folders.root
    with closing(opened(root)) as reader:
        view = Front(front.folders, None if missing else reader, "No database here.")
        load, ids = stage(view, {FIRST: NOWHERE})
        before = dump(root)
        with pytest.raises(ValueError if missing else SurveyReadOnly) as error:
            if entry == "logs":
                load.commit(ids, {}, home=Home.DATABASE)
            elif entry == "recovery":
                preview_recovery([aircraft(1)], view).save(view, home=Home.DATABASE)
            else:
                pair().save(view, home=Home.DATABASE)
        assert str(error.value) == (view.unavailable if missing else reader.opened.read_only)
        assert dump(root) == before and not (root / "sessions").exists()


@pytest.mark.parametrize("fault,attached,message", [
    ("publish", 0, "publish failed"), ("size", 0, "does not match"),
    ("attach", 0, "attach failed"), ("later", 1, "later failed"),
    ("lost", 1, "Some imported rows"), ("short", 3, "Some imported rows"),
    ("snapshot", 3, "snapshot is incomplete"), ("parts", 3, "parts do not match"),
    ("stop", 3, "stop failed"), ("changed", 1, "staged file changed"),
    ("collision", 0, "recording id is already in use"),
])
def test_failure_drops_only_rows_then_same_selection_saves_once(
        front, monkeypatch, fault, attached, message):
    inputs = {FIRST: LARGE, RECON: ALERT, SECOND: NOWHERE}
    load, ids = stage(front, inputs)
    db = front.database
    publish, create, send, flush = session_files.publish, db.create, db.import_part, db.flush
    read, session = importer._read, db.session
    offsets = []

    def fail(*args, **kwargs):
        raise OSError(f"{fault} failed")

    def wrong_size(*args):
        return replace(publish(*args), size=0)

    def chunk(key, name, rows, *, offset, token):
        offsets.append(offset)
        if fault == "later" and offset:
            fail()
        result = send(key, name, rows, offset=offset, token=token)
        return replace(result, lost=1) if fault == "lost" else result

    def save(batch):
        if fault == "stop" and batch.state == "stopped":
            fail()
        result = flush(batch)
        return replace(result, lost=1) if fault == "snapshot" and batch.tables else result

    def changed(path):
        data = read(path)
        return data + b"x" if data == ALERT else data

    def collide(**kwargs):
        drive = create(**kwargs)
        folder = front.folders.folder(drive.id)
        folder.mkdir(parents=True)
        (folder / "existing").write_bytes(b"keep")
        return drive

    with monkeypatch.context() as patch:
        if fault in ("publish", "size"):
            patch.setattr(session_files, "publish", fail if fault == "publish" else wrong_size)
        elif fault == "attach":
            patch.setattr(db, "attach", fail)
        elif fault in ("later", "lost"):
            patch.setattr(db, "import_part", chunk)
        elif fault == "short":
            patch.setattr(db, "append", lambda key, stream, rows: 0)
        elif fault in ("snapshot", "stop"):
            patch.setattr(db, "flush", save)
        elif fault == "parts":
            patch.setattr(db, "session", lambda key: replace(session(key), parts=()))
        elif fault == "changed":
            patch.setattr(importer, "_read", changed)
        else:
            patch.setattr(db, "create", collide)
        error = {"collision": ValueError, "changed": ReviewRequired}.get(fault, OSError)
        with pytest.raises(error, match=message):
            load.commit(ids, {}, home=Home.DATABASE)

    if fault == "later":
        assert offsets == [0, 1024]
    assert front.catalogue() == ([], {}) and db.sessions() == []
    assert ask(db.folder, "SELECT id FROM session") == []
    (key, status, left), = ask(db.folder, "SELECT session, open, files_left FROM removal")
    attached_names = list(inputs)[:attached]
    assert status == 0 and json.loads(left) == ["originals/" + name for name in attached_names]
    directory = front.folders.folder(key)
    if fault == "collision":
        assert (directory / "existing").read_bytes() == b"keep"
    for name in attached_names:
        assert (directory / "originals" / name).read_bytes() == inputs[name]
    for stage_id, data in zip(ids, inputs.values(), strict=True):
        assert (load.staged / stage_id / "original").read_bytes() == data
    assert load.preview(ids)["duplicates"] == 0
    saved = load.commit(ids, {}, home=Home.DATABASE)
    assert saved.id != key and front.sessions() == [saved]
    assert saved.counts["rows"] == 1502 and db.check(saved.id) == ()


@pytest.mark.parametrize("fault", ["abandoned", "no_file", "short_file"])
def test_exit_before_finish_drops_the_import(front, fault):
    with import_writer.begin(front, Home.DATABASE, "Trip", ()) as writer:
        if fault == "no_file":
            with pytest.raises(ValueError):
                writer.append(OBSERVATIONS, [])
        elif fault == "short_file":
            file, rows = original(FIRST, LARGE)
            writer.original(file, LARGE)
            writer.append(OBSERVATIONS, parts.of(writer.session.id, rows[:1]))
            with pytest.raises(OSError, match="Some imported rows"):
                writer.snapshot(AIRCRAFT, [])
    assert ask(front.database.folder, "SELECT id FROM session") == []
    assert ask(front.database.folder, "SELECT open FROM removal") == [(0,)]


def test_drop_failure_keeps_first_error_and_logs_the_second(front, monkeypatch, caplog):
    def fail(key):
        raise OSError("cannot drop")

    monkeypatch.setattr(front.database, "drop_import", fail, raising=False)
    with pytest.raises(OSError, match="first error"):
        with import_writer.begin(front, Home.DATABASE, "Trip", ()):
            raise OSError("first error")
    assert any(record.exc_info and str(record.exc_info[1]) == "cannot drop"
               for record in caplog.records)
