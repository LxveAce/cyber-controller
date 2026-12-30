import gzip
import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from werkzeug.exceptions import RequestEntityTooLarge

from src.core.drive import service, session_files
from src.core.drive.checks import finished, homes
from src.core.drive.front import Home
from src.core.drive.service import _finished_files
from src.core.field.codec import Page
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.source import FileKind
from src.core.field.streams import MESH_NODES, OBSERVATIONS
from src.core.field.survey_rows import Batch
from src.ui.web.workspace.handlers import parity_aircraft_viewer as viewer
from src.ui.web.workspace.handlers import parity_radio_file_sharing as sharing
from src.ui.web.workspace.handlers import wire_library as library
from src.ui.web.workspace.handlers import wire_topology as topology
from tests import drive_folders as drives
from tests.test_check_homes import paired
from tests.test_drive_front import both, move, protection, store
from tests.test_drive_recorder import sighting
from tests.test_folder_checks import importer, protect

__all__ = ["both", "importer", "protection", "store"]


def test_a_verified_part_keeps_the_rows_that_can_be_read(tmp_path, both, store):
    path = drives.refused_row(tmp_path)
    session = store.load(path.name)
    assert len(store.part_rows(path.name, session.parts[0])) == 2
    files = dict(_finished_files(both, session, 1))
    first = f"{path.name}-1.wigle.csv"
    assert len(files[first].splitlines()) == 3
    assert first not in dict(_finished_files(both, session, 2))
    assert isinstance(move(both, path.name), DriveSession)
    assert dict(_finished_files(both, both.session(path.name), 1)) == files


@pytest.mark.parametrize("database", [False, True])
def test_damage_survives_reopening_only_once_and_offers_are_lazy(tmp_path, both, database):
    path = drives.refused_row(tmp_path)
    if database:
        assert isinstance(move(both, path.name), DriveSession)
    saved = both.session(path.name)
    queue = Mock()
    uploads = service._DriveUploads(queue, both, replace(saved, parts=(), next_part=1))
    queue.offer.return_value = {"mode": "manual"}
    assert uploads.offer(saved, 0) == saved
    assert not list((path / "exports").iterdir())
    queue.offer.side_effect = lambda files, **kw: {"offered": list(files)}
    with patch.object(session_files, "derived", wraps=session_files.derived) as derived:
        result = uploads.offer(saved, 0)
    assert derived.called == database
    for call in derived.call_args_list:
        folder, name, _ = call.args
        assert call.kwargs["sha256"] == sha256((folder / name).read_bytes()).hexdigest()
    assert result == both.session(saved.id)
    warning, = result.warnings
    assert warning.lasting and warning.code == "storage"
    assert warning.text == "Some saved rows could not be read."
    assert uploads.offer(result, 0) == both.session(saved.id) == result
    queue.offer.reset_mock()
    uploads.offer(replace(result, origin="import"), 0)
    queue.offer.assert_not_called()


def test_live_does_not_decode_an_unrelated_field():
    obs = sighting(100, 1)
    label = replace(obs, kind="ble", address="", label="Example")
    rows = [dict(one.to_json(), rssi=1) for one in (obs, label)]
    drive = service.DriveService(None)
    drive._active = SimpleNamespace(recorder=Mock())
    drive._active.recorder.recent.return_value = Page(rows, 2, 0)
    assert [r["key"] for r in drive.live(0, 2)["rows"]] == [obs.key, label.key]


def test_boards_never_borrow_totals_from_a_shadow(tmp_path, importer):
    path = drives.board_totals(tmp_path)
    folder, database = homes(paired(importer, path))
    session = folder.session(path.name)
    totals = service.saved_boards(folder, session)
    assert [(row["port"], row["wifi"]) for row in totals] == [("receiver", 3)]
    assert service.saved_boards(database, session) == []
    shadow = replace(database, folders=importer.store)
    assert service.saved_boards(shadow, session) == []


@pytest.mark.parametrize("make", [drives.clean_full, drives.refused_row, drives.board_totals])
def test_finished_comparison_reads_only_and_notices_a_staged_file_change(tmp_path, importer, make):
    path = make(tmp_path)
    with protect(path):
        pair = paired(importer, path)
        assert finished.check(pair).differences == ()
        survey = pair.staged.store
        read = survey.lines

        def altered(id, stream, *, part=None):
            for line in read(id, stream, part=part):
                if stream is OBSERVATIONS and part == 1 and line.ord == 1:
                    yield replace(line, text=json.dumps(dict(json.loads(line.text), name="other")))
                else:
                    yield line

        with patch.object(survey, "lines", altered):
            difference, = finished.check(pair).differences
        assert difference.check == "finished_files" and difference.file != "pending"
        assert difference.expected != difference.found


def test_database_part_does_not_trust_the_shadow_file(tmp_path, both):
    path = drives.clean_full(tmp_path)
    part = path / "part-00001.jsonl"
    data = part.read_bytes()
    assert isinstance(move(both, path.name), DriveSession)
    part.write_bytes(b"changed")
    assert both.read_file(path.name, "parts", part.name) == data
    with patch("src.core.drive.folder_out.rebuild", return_value=[b"!" * len(data)]):
        with pytest.raises(OSError):
            both.read_file(path.name, "parts", part.name)
    with pytest.raises(FileNotFoundError):
        both.read_file(path.name, "parts", "session.json")


def test_a_rebuilt_preview_stops_at_the_listed_size(tmp_path, both):
    path = drives.clean_full(tmp_path)
    session = move(both, path.name)
    part = session.parts[0]

    def larger(*args):
        yield b"x" * (part.bytes + 1)
        pytest.fail("read past the declared size")

    with patch("src.core.drive.folder_out.rebuild", larger):
        with pytest.raises(session_files.SessionFileChanged):
            both.read_file(path.name, "parts", part.filename)


def test_finished_comparison_does_not_follow_a_different_drive_id(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    pair = paired(importer, path)
    staged = pair.staged.store
    changed = replace(staged.session(path.name), id="20000101-000000")
    with patch.object(staged, "session", return_value=changed):
        difference, = finished.check(pair).differences
    assert (difference.check, difference.file) == ("finished_files", "session.json")


def test_originals_without_a_folder_manifest(tmp_path, both, store):
    source = store.add_original(drives.clean_full(tmp_path).name, "one.csv", b"abc")
    db = both.database
    session = db.create(name="drive", origin="import", sources=(), row_policy="full", files=[source])
    folder = store.folder(session.id) / "originals"
    folder.mkdir(parents=True)
    with pytest.raises(ValueError):
        both.read_file(session.id, "originals", source.name)
    db.flush(Batch(session.id, None, state="stopped", stopped_at=session.started_at))
    for content, problem in ((None, "missing"), (b"longer", "changed"), (b"xyz", "changed")):
        if content is not None:
            (folder / source.name).write_bytes(content)
        sessions, files, choices = library._catalogue(both, [session.id], str)
        assert sessions[0]["name"] == "drive"
        preview = library._preview(both, {"data": "", "source": ""}, choices, str)
        assert problem in (files[0].get("error", "") + preview["error"]).lower()
        with pytest.raises(OSError):
            both.read_file(session.id, "originals", source.name)
    (folder / source.name).write_bytes(b"abc")
    assert both.read_file(session.id, "originals", source.name) == b"abc"
    db.detach(session.id, source.name)
    with pytest.raises(FileNotFoundError):
        both.read_file(session.id, "originals", source.name)


@pytest.mark.parametrize("database", [False, True])
def test_a_linked_original_is_not_a_copy(tmp_path, both, store, database):
    path = drives.clean_full(tmp_path)
    source = store.add_original(path.name, "one.csv", b"abc")
    store.save(replace(store.load(path.name), files=(source,)))
    if database:
        assert isinstance(move(both, path.name), DriveSession)
    (tmp_path / "other").hardlink_to(path / "originals" / source.name)
    with pytest.raises((OSError, ValueError)):
        both.read_file(path.name, "originals", source.name)


def test_table_limits_include_damaged_lines(tmp_path, both, monkeypatch):
    path = drives.clean_full(tmp_path)
    for stream in ("mesh_nodes", "aircraft"):
        file = path / f"{stream}.jsonl"
        file.write_bytes(b"bad\n" + file.read_bytes())
    monkeypatch.setattr(topology, "_LIMIT", 1)
    monkeypatch.setattr(viewer, "TRACK_LIMIT", 1)
    for home in Home:
        if home == Home.DATABASE:
            assert isinstance(move(both, path.name), DriveSession)
        assert topology._records(both, path.name, MESH_NODES) == (
            [], {"unreadable": 1, "truncated": True})
        with pytest.raises(RequestEntityTooLarge):
            viewer._drive(both, path.name, 0)
        files = dict(_finished_files(both, both.session(path.name), 1))
        assert len([name for name in files if name.endswith(".gz")]) == 2


def test_database_radio_summary_checks_the_listed_original(tmp_path, both, store):
    path = drives.clean_full(tmp_path)
    data = gzip.compress(b'{"nodes":[]}')
    file = store.add_original(path.name, "source.mesh.json.gz", data)
    source = replace(file, kind=FileKind.MESH_GZ)
    store.save(replace(store.load(path.name), files=(source,)))
    assert isinstance(move(both, path.name), DriveSession)
    item, = sharing._summaries(both)
    assert item.read("wardrift") == (source.sha256, {"nodes": []})
    (path / "originals" / source.name).write_bytes(b"x" * len(data))
    with pytest.raises((OSError, ValueError)):
        item.read("wardrift")


def test_imported_parts_require_the_same_original(both, store):
    session = store.create("import", "file")
    data = b"saved"
    file = replace(store.add_original(session.id, "one.csv", data), kind=FileKind.WIGLE)
    part = DrivePart(1, file.name, file.kind, 1, len(data), file.sha256, "complete", file.imported_at)
    saved = replace(session, state="stopped", files=(file,), parts=(part,))
    store.save(saved)
    assert both.read_file(session.id, "parts", file.name) == data
    for change in (dict(sha256="0" * 64), dict(bytes=2), dict(state="active")):
        store.save(replace(saved, parts=(replace(part, **change),)))
        with pytest.raises(OSError):
            both.read_file(session.id, "parts", file.name)


def test_rebuild_does_not_cross_a_revision(tmp_path, both):
    path = drives.clean_full(tmp_path)
    session = move(both, path.name)
    part = session.parts[0]
    data = (path / part.filename).read_bytes()

    def changed(survey, id, name):
        survey.rename(id, "other")
        yield data

    with patch("src.core.drive.folder_out.rebuild", changed), pytest.raises(ValueError):
        both.read_file(session.id, "parts", part.filename)


def test_a_database_export_refuses_a_different_digest(tmp_path, both):
    path = drives.clean_full(tmp_path)
    session = move(both, path.name)
    offered = []
    queue = Mock()
    queue.offer.side_effect = lambda files, **kw: offered.extend(files)
    batch = service._DriveUploads(queue, both, replace(session, parts=(), next_part=1))
    derive = session_files.derived

    def different(folder, name, make, *, sha256):
        return derive(folder, name, lambda: make() + b"other", sha256=sha256)

    with patch.object(session_files, "derived", different):
        result = batch.offer(session, 0)
    assert result.warnings[-1].text == "Drive saved. Upload preparation failed."
    assert not offered and not list((path / "exports").iterdir())


def test_an_existing_export_cannot_be_a_hard_link(tmp_path, both):
    path = drives.clean_full(tmp_path)
    session = move(both, path.name)
    queue = Mock()
    offered = []
    queue.offer.side_effect = lambda files, **kw: offered.extend(files)
    batch = service._DriveUploads(queue, both, replace(session, parts=(), next_part=1))
    name, data = next(_finished_files(both, session, 1))
    other = tmp_path / "other"
    other.write_bytes(data)
    (path / "exports" / name).hardlink_to(other)
    result = batch.offer(session, 0)
    assert not offered
    assert result.warnings[-1].text == "Drive saved. Upload preparation failed."


def test_a_later_resume_cannot_receive_an_old_offers_warning(tmp_path, both, store):
    path = drives.refused_row(tmp_path)
    session = store.load(path.name)
    queue = Mock()
    batch = service._DriveUploads(queue, both, replace(session, parts=(), next_part=1))
    batch.offer(session, 0)
    files, = queue.offer.call_args.args
    changed = replace(session, name="Renamed")
    store.save(changed)
    with pytest.raises(ValueError):
        list(files)
    assert store.load(path.name) == changed
