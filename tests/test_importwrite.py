import gzip
import json
import os
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest

from src.core.aircraft.files import preview_recovery
from src.core.drive import exports, import_writer, session_files
from src.core.drive.front import Front, Home
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.source import FileKind, SourceFile
from src.core.wardrive_import import read_wigle_file
from src.integrations.quartermaster.importer import Importer, ReviewRequired
from src.ui.web.field_wiring import FieldContext
from src.ui.web.workspace.handlers import parity_radio_log_files as radio
from tests import test_folder_checks as checks
from tests.test_qm_import import HEADER, LOG, NAME, STAMP, STEM, WHEN, WIFI
from tests.workspace import test_parity_radio_log_files as radio_page
from tests.workspace.test_parity_radio_log_files import aircraft, journal

folder_reader = checks.importer
protection = checks.protection
radio_opened = radio_page.opened


@pytest.fixture
def front(tmp_path):
    return Front(SessionStore(tmp_path / "drives"), None, "Folders only.")


def pair():
    return radio._plan(*radio._stage([journal(1)], saved=True))


@pytest.mark.parametrize("entry", ["log", "aircraft"])
def test_save_through_linked_drive_root(front, tmp_path, entry):
    target = tmp_path / "storage"
    target.mkdir()
    link = front.folders.root
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)

    if entry == "log":
        importer = Importer(front, tmp_path)
        saved = importer.commit([importer.stage(NAME, LOG)["id"]], {})
        originals = {NAME: LOG}
    else:
        plan = preview_recovery([aircraft(1)], front)
        saved = plan.save(front)
        originals = {name: item.data for name, item in plan.missing.items()}

    store = SessionStore(target)
    assert store.list() == [saved]
    for name, data in originals.items():
        assert store.read_file(saved.id, "originals", name) == data


def test_folder_import_refuses_id_held_by_database(front, monkeypatch):
    monkeypatch.setattr("time.time", WHEN.timestamp)
    database = SimpleNamespace(revision=lambda key: {STAMP: 1}[key])
    view = Front(front.folders, database, "")
    with pytest.raises(ValueError, match="recording id is already in use"):
        import_writer.begin(view, Home.FOLDER, "Review", ())
    assert front.folders.list() == []


def test_radio_preview_refuses_failed_survey_service(radio_opened, monkeypatch):
    invoke, store = radio_opened
    monkeypatch.setattr(FieldContext, "service_error",
                        lambda self, name: "Failed" if name == "survey" else None)
    reply = invoke(radio.PREVIEW, radio_page.staged(journal(1)))
    assert reply.status_code == 503
    assert reply.json["error"] == "Recording storage is unavailable."
    assert store.list() == []


def test_import_rechecks_preview_counts_with_unchanged_bytes(front, tmp_path):
    importer = Importer(front, tmp_path)
    key = importer.stage(NAME, LOG)["id"]
    path = importer.staged / key / "preview.json"
    preview = json.loads(path.read_bytes())
    preview["rows_ok"] += 1
    path.write_text(json.dumps(preview), encoding="utf-8")
    with pytest.raises(ReviewRequired, match="The preview changed"):
        importer.commit([key], {})
    assert front.sessions() == []
    assert (path.parent / "original").read_bytes() == LOG


def test_writer_refuses_database_before_allocating_a_folder(front):
    with pytest.raises(ValueError, match=r"^Imports cannot be saved to the database yet\.$"):
        import_writer.begin(front, Home.DATABASE, "Review", ())
    assert not front.folders.root.exists()


@pytest.mark.parametrize("entry", ["import", "aircraft", "radio"])
def test_no_database_destination_or_folder_fallback(front, tmp_path, entry):
    importer = Importer(front.folders, tmp_path)
    staged = importer.stage(NAME, LOG)
    recovery = preview_recovery([aircraft(1)], [])
    planned = pair()
    with pytest.raises(ValueError, match=r"^Imports cannot be saved to the database yet\.$"):
        if entry == "import":
            importer.commit([staged["id"]], {}, home=Home.DATABASE)
        elif entry == "aircraft":
            recovery.save(front, home=Home.DATABASE)
        else:
            planned.save(front, home=Home.DATABASE)
    assert not front.folders.root.exists()


def test_mixed_group_preserves_review_and_placed_parts(front, tmp_path, monkeypatch):
    now = WHEN.timestamp()
    monkeypatch.setattr("time.time", lambda: now)
    unplaced = WIFI.replace(",1,2,3,4,", ",,,,,")
    alert = dict(time=now, transport="wifi", category="other", confidence="low", alert=True)
    alerts = "".join(json.dumps(dict(alert, address=key)) + "\n" for key in ("one", "two"))
    planes = dict(now=now, aircraft=[{"hex": "abc123", "seen": 1}, {"hex": "abc123", "seen": 0}])
    peer = dict(node_id="1234abcd", heard=1, first_seen=now, last_seen=now)
    mesh = dict(now=now, format="quartermaster-mesh-1",
                nodes=[dict(peer, network="meshtastic"),
                       dict(peer, network="meshcore", node_id="1234abcd1234abcd")])
    inputs = {
        NAME: (HEADER + unplaced + WIFI + "bad\n").encode(),
        STEM + "-1.wigle.csv": LOG.replace(b"2412", b"5955"),
        "recon_" + STAMP + ".jsonl": alerts.encode(),
        STEM + ".aircraft.json.gz": gzip.compress(json.dumps(planes).encode()),
        STEM + ".mesh.json.gz": gzip.compress(json.dumps(mesh).encode()),
    }
    importer = Importer(front, tmp_path)
    stages = [importer.stage(name, data, origin="handheld", host_label="local")
              for name, data in inputs.items()]
    saved = importer.commit([item["id"] for item in stages], {})
    assert front.session(saved.id) == saved
    assert saved.id == STAMP and saved.started_at == saved.stopped_at == now
    assert (saved.origin, saved.state, saved.row_policy) == ("import", "stopped", "full")
    assert saved.files == tuple(map(SourceFile.from_json, stages))
    assert saved.files[0].rows_bad == 1
    assert saved.counts == dict(wifi=3, ble=0, bt=0, rows=3, placed=2, unplaced=1,
                                aircraft=1, mesh=2, alerts=2)
    for item in saved.files:
        assert front.folders.read_file(saved.id, "originals", item.name) == inputs[item.name]
    assert len(saved.parts) == 2
    for part, item in zip(saved.parts, saved.files[:2], strict=True):
        assert (part.filename, part.kind, part.rows, part.bytes, part.sha256, part.created_at) == (
            item.name, item.kind, 1, item.bytes, item.sha256, item.imported_at)
        download = exports.export(front.folders, saved.id, "wigle", part=part.index)[1]
        row, = read_wigle_file(download.decode()).rows
        assert row["Frequency"] == ("2412" if part.index == 1 else "5955")
    rows = list(front.records(saved.id, streams.OBSERVATIONS))
    assert [(r.seq, r.lat, r.frequency_mhz) for r in rows] == [
        (1, None, 2412), (2, 1, 2412), (3, 1, 5955)]
    events = list(front.records(saved.id, streams.ALERTS))
    assert [r.key for r in events] == ["one", "two"]
    assert all(r.session_id == saved.id for r in rows + events)
    assert [r["icao"] for r in front.rows(saved.id, streams.AIRCRAFT)] == ["ABC123"]
    assert [(r["network"], r["node_id"]) for r in front.rows(saved.id, streams.MESH_NODES)] == [
        ("meshtastic", "1234abcd"), ("meshcore", "1234abcd1234abcd")]


def test_history_and_recovery_include_the_other_home(front, tmp_path):
    importer = Importer(front.folders, tmp_path)
    staged = importer.stage(NAME, LOG)
    earlier = importer.commit([staged["id"]], {})
    source = aircraft(1)
    plan = preview_recovery([source], [])
    csv, gz = plan.missing
    companion = plan.missing[csv]
    file = import_writer.companion(csv, FileKind.AIRCRAFT_CSV, companion.data, companion.rows,
                                   "Recovered aircraft")
    elsewhere = replace(earlier, files=(*earlier.files, file))
    other = SimpleNamespace(sessions=lambda: [elsewhere], revision=lambda key: 1)
    view = Front(SessionStore(tmp_path / "empty"), other, "")
    assert Importer(view, tmp_path).stage(NAME, LOG)["duplicate"]
    recovery = preview_recovery([source], view)
    assert recovery.present == [csv] and list(recovery.missing) == [gz]
    saved = recovery.save(front)
    assert saved.counts == {"rows": 0, "aircraft": 1}
    assert saved.sources[0].via == "recovery"
    assert saved.files[0].name == gz and saved.files[0].rows_ok == 2
    assert sha256(source[1]).hexdigest() in saved.files[0].notes[0]
    assert front.folders.read_file(saved.id, "originals", gz) == plan.missing[gz].data


def test_completed_folder_checks_on_each_save(folder_reader, tmp_path):
    front = Front(folder_reader.store, None, "Folders only.")
    importer = Importer(front, tmp_path / "imports")
    staged = importer.stage(NAME, LOG)
    saved = importer.commit([staged["id"]], {})
    recovered = preview_recovery([aircraft(1)], front).save(front)
    radio_id = pair().save(front)
    for key in (saved.id, recovered.id, radio_id):
        path = front.folders.session_dir(key)
        with checks.protect(path):
            staged_drive = checks.stage(folder_reader, path)
            result = folder_reader.compare(staged_drive)
            assert checks.real(result) == []
            assert tuple(d.check for d in result.differences) == checks.PENDING


def test_radio_pair_reopens_twice_and_rejects_extra_link(front):
    planned = pair()
    key = planned.save(front)
    saved = front.session(key)
    assert saved.sources[0].via == "radio"
    assert all(planned.review["proof"] in item.notes[0] for item in saved.files)
    for _ in range(2):
        assert radio._reopen(front, key).files == planned.files
        assert radio._existing(front, planned) == key
    folder = front.folders.session_dir(key) / "originals"
    (folder / "another").hardlink_to(folder / saved.files[0].name)
    with pytest.raises(ValueError):
        radio._reopen(front, key)


def test_changed_staged_bytes_and_radio_hash_stay_hidden(front, tmp_path):
    importer = Importer(front, tmp_path)
    key = importer.stage(NAME, LOG)["id"]
    (importer.staged / key / "original").write_bytes(LOG + b"x")
    with pytest.raises(ReviewRequired, match="staged file changed"):
        importer.commit([key], {})
    planned = pair()
    planned.files["csv"] += b"x"
    with pytest.raises(OSError):
        planned.save(front)
    assert front.catalogue() == ([], {})


def test_conflicting_original_is_never_replaced(front, tmp_path):
    staged = Importer(front, tmp_path).stage(NAME, LOG)
    writer = import_writer.begin(front, Home.FOLDER, "Review", ())
    path = front.folders.session_dir(writer.session.id) / "originals" / NAME
    path.write_bytes(b"x" * len(LOG))
    with pytest.raises(FileExistsError):
        writer.original(SourceFile.from_json(staged), LOG)
    assert path.read_bytes() == b"x" * len(LOG)
    assert front.catalogue() == ([], {})


def test_short_snapshot_keeps_recovery_available(front, monkeypatch):
    staged = [aircraft(1)]
    plan = preview_recovery(staged, front)
    with monkeypatch.context() as patch:
        patch.setattr(front.folders, "write_snapshot", lambda *args: 0)
        with pytest.raises(OSError, match="snapshot"):
            plan.save(front)
    assert front.sessions() == []
    retry = preview_recovery(staged, front)
    assert retry.preview() == plan.preview()
    saved = retry.save(front)
    assert front.sessions() == [saved]


@pytest.mark.parametrize("fault", [
    "publish", "size", "digest", "later", "short", "snapshot", "save",
])
def test_failed_import_is_hidden_and_retry_saves_once(front, tmp_path, monkeypatch, fault):
    store = front.folders
    importer = Importer(store, tmp_path)
    previous = importer.commit([importer.stage(NAME, LOG)["id"]], {})
    staged = importer.stage(STEM + "-1.wigle.csv", (HEADER + WIFI * 1025).encode())
    batches = []
    append = store.append
    publish = session_files.publish

    def fail(*args):
        raise OSError("interrupted")

    def original(*args):
        result = publish(*args)
        return replace(result, size=0) if fault == "size" else replace(result, sha256="0" * 64)

    def write(key, name, rows):
        batches.append(len(rows))
        if len(batches) == 2:
            if fault == "later":
                fail()
            return 0
        return append(key, name, rows)

    with monkeypatch.context() as patch:
        if fault in ("size", "digest", "publish"):
            patch.setattr(session_files, "publish", fail if fault == "publish" else original)
        elif fault in ("later", "short"):
            patch.setattr(store, "append", write)
        else:
            patch.setattr(store, "save" if fault == "save" else "write_snapshot", fail)
        with pytest.raises(OSError):
            importer.commit([staged["id"]], {})
    if fault in ("later", "short"):
        assert batches == [1024, 1]
    assert front.catalogue() == ([previous], {})
    assert importer.state()["last_counts"] == previous.counts
    saved = importer.commit([staged["id"]], {})
    assert len(front.sessions()) == 2
    assert [r.seq for r in front.records(saved.id, streams.OBSERVATIONS)] == list(range(1, 1026))
    assert importer.stage(staged["name"], (HEADER + WIFI * 1025).encode())["duplicate"]
