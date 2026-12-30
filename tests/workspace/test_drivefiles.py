import json
import secrets
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch
from urllib.parse import quote

import pytest

from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind, SourceRef
from src.core.toolkit import survey_files
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import bootstrap, factory, sign_in
from tests.workspace.test_wire_library import survey

PAGE = "/work/capture/library"
READ = "library.recordings"
INSPECT = "library.recording"
NAME = "North & west #1.csv"
FORMATS = ["wigle", "summary", "csv", "geojson", "kml", "gpx", "json", "aircraft", "mesh", "wigle:1"]


def save(store, name):
    session = store.create("live", name)
    original = store.add_original(session.id, NAME, b"original")
    data = b"sample"
    part = DrivePart(1, "part.csv", FileKind.WIGLE, 0, len(data), sha256(data).hexdigest(), "complete", 10)
    (store.session_dir(session.id) / part.filename).write_bytes(data)
    store.save(replace(session, state="stopped", parts=(part,), files=(original,), counts={"rows": 0}))
    store.write_snapshot(session.id, "aircraft", [dict(
        icao="ABC123", callsign="Test", category="", first_seen=10, last_seen=10,
        messages=1, position_valid=False, source="import")])
    store.write_snapshot(session.id, "mesh_nodes", [dict(
        network="meshtastic", node_id="abcdef12", public_key="", name="Peer", short_name="",
        role="", first_seen=10, last_seen=10, heard=1, origin="import", via_mqtt=False)])
    return session.id


@contextmanager
def opened(root):
    store = SessionStore(root)
    first = save(store, "River walk")
    second = save(store, "password=private-text")
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("socket.getaddrinfo", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        field = app.extensions["cc_field"]
        drive = SimpleNamespace(_lock=RLock(), _active=None)

        def resume(key, *, stopped):
            running = replace(store.load(key), state="running")
            drive._active = SimpleNamespace(recorder=SimpleNamespace(session=running))
            return running

        drive.resume = Mock(side_effect=resume)
        drive.preferences = Mock(return_value={"drive": {"part_rows": 1000}})
        receipts = {"sample": {"state": "done"}, "wigle": {"state": "unconfirmed"}}
        field._services["survey"] = Front(store, None, "")
        field._services.update(drive_store=store, drive=drive, uploads=SimpleNamespace(
            outcomes=lambda digest: receipts))
        field.audit = Mock()
        client, headers = sign_in(app)
        yield SimpleNamespace(bench=Bench(client, "library"), client=client, store=store,
                              key=first, other=second, field=field, headers=headers, drive=drive)


@pytest.fixture
def saved(tmp_path):
    with opened(tmp_path) as state:
        yield state


def result(bench, command, **fields):
    sent = bench.send(command, **fields)
    assert sent.state == "done", sent
    return sent.result


def rows(bench):
    return result(bench, READ)["recordings"]["rows"]


def test_recordings_and_files(saved):
    bench = saved.bench
    other, first = rows(bench)
    assert other["id"] == saved.other and first["name"] == "River walk"
    assert "private-text" not in str(other)
    details = result(bench, first["inspect"])
    assert [row["id"] for row in details["exports"]] == FORMATS
    base = f"/api/drive/sessions/{saved.key}"
    for row in details["files"]["rows"]:
        name, group = row["name"], row["group"]
        data = saved.store.read_file(saved.key, group, name)
        digest = sha256(data).hexdigest()
        ref = sha256(f"{saved.key}/{group}/{name}/{digest}".encode()).hexdigest()
        assert row["id"] == ref
        assert row["sent"] == "sample · done, wigle · answered without confirming"
        answer = bench.send(row["save"])
        assert name in answer.review and f"{len(data)} bytes" in answer.review
        url = answer.result["address"]
        assert url == base + "/files/" + group + "/" + quote(name)
        response = saved.client.get(url)
        assert response.data == data and name in response.headers["Content-Disposition"]
        assert name not in str(saved.field.audit.call_args_list)
    for row in details["exports"]:
        answer = bench.send(row["download"])
        assert row["format"] in answer.review and "places and network names" in answer.review
        url = answer.result["address"]
        expected = base + "/export?format=" + row["id"].replace(":", "&part=")
        assert url == expected
        # Both the ZIP members and the enclosed snapshots carry the export time.
        with patch("time.time", return_value=int(time.time())):
            reply = saved.client.get(url)
            original = saved.client.get(expected)
        assert reply.status_code == 200 and reply.headers["Content-Disposition"].startswith("attachment")
        assert reply.headers["Content-Disposition"] == original.headers["Content-Disposition"]
        assert reply.data == original.data


def test_export_head_for_clean_damaged_and_part(saved):
    url = f"/api/drive/sessions/{saved.key}/export?format="
    head = saved.client.head
    assert head(url + "gpx").headers["X-Drive-Damaged-Rows"] == "0"
    assert "X-Drive-Damaged-Rows" not in head(url + "wigle&part=1").headers
    saved.store.append(saved.key, "track", [{"missing": "point"}])
    assert head(url + "gpx").status_code == 409


def test_empty_and_stale_documents(saved):
    with patch.object(saved.store, "catalogue", return_value=([], {})):
        assert rows(Bench(saved.client, "library")) == []
    session = saved.store.load(saved.key)
    saved.store.save(replace(session, name="Revised"))
    assert saved.bench.send("library.download", session=saved.key, format="csv").state == "refused"
    assert saved.bench.send("library.erase", session=saved.key).state == "refused"
    assert saved.bench.send("library.resume", session=saved.key).state == "refused"
    saved.drive.resume.assert_not_called()
    assert saved.store.load(saved.key).name == "Revised"


def test_viewer_and_subset(saved):
    bench = saved.bench
    own = result(bench, INSPECT, session=saved.key)
    foreign = result(bench, INSPECT, session=saved.other)
    _, boot, _ = bootstrap(saved.client, PAGE + "?run=" + saved.key)
    bench.boot = boot
    bench.document = boot["documentId"]
    assert [r["id"] for r in rows(bench)] == [saved.key]
    for command, fields in [(INSPECT, {"session": saved.other}),
                            ("library.file", {"session": saved.key, "ref": foreign["files"]["rows"][0]["id"]}),
                            ("library.download", {"session": saved.other, "format": "csv"})]:
        assert bench.send(command, **fields).state == "refused"
    with patch.object(saved.field, "local_only", False):
        record, = rows(bench)
        files = result(bench, record["inspect"])
        assert not files["exports"] and "$offer" not in str(files)
        assert bench.send(own["files"]["rows"][0]["save"]).state == "refused"


def test_unreadable_library_only(saved):
    key, store = saved.key, saved.store
    held = store.hold("live", "Unpublished")
    old = saved.bench.boot["revision"]
    (store.session_dir(key) / "session.json").write_bytes(b"{")
    sessions, problems = store.catalogue()
    assert problems == {key: "damaged"} and held.id not in problems
    assert store.list() == sessions and [s.id for s in sessions] == [saved.other]
    bench = Bench(saved.client, "library")
    assert bench.boot["revision"] != old
    assert saved.client.get("/work/capture/drive?run=" + key).status_code != 200
    _, boot, _ = bootstrap(saved.client, PAGE + "?run=" + key)
    bench.boot = boot
    bench.document = boot["documentId"]
    row, = rows(bench)
    assert row["state"] == "unreadable" and row["name"] == key and not row["inspect"]
    assert "cannot be read" in row["warnings"]
    index = result(bench, "library.index", selection=0, source="", name="", data="")
    assert index["sessions"] == [{"id": key, "state": "unreadable"}] and index["partial"]
    requests = {
        INSPECT: dict(session=key),
        "library.download": dict(session=key, format="csv"),
        "library.resume": dict(session=key),
        "library.file": dict(session=key, ref="0" * 64),
        "library.eraseFile": dict(session=key, ref="0" * 64),
        "library.previewRadio": dict(recording=key, selection=1, copies=""),
        **{"library." + name: dict(selection="0" * 64, proof="1" * 64)
           for name in ("saveSummary", "quarantineLog", "restoreLog")},
        "library.careList": {},
        "library.carePreview": dict(selection="0" * 64),
    }
    for command, fields in requests.items():
        reply = bench.send(command, **fields)
        assert 400 <= reply.status < 500 and reply.reason, (command, reply)


def test_running_and_active_parts(saved):
    session = saved.store.load(saved.key)
    part = replace(session.parts[0], state="active")
    saved.store.save(replace(session, parts=(part,), state="running"))
    bench = Bench(saved.client, "library")
    contents = result(bench, INSPECT, session=session.id)
    original, active = contents["files"]["rows"]
    assert not active["save"] and original["save"]["blocked"] == "Stop the recording first."
    assert len(contents["exports"]) == len(FORMATS) - 1
    for offer in (original["save"], contents["exports"][0]["download"]):
        assert bench.send(offer).reason == "Stop the recording first."
    saved.store.save(replace(session, parts=(part,)))
    assert bench.send("library.file", session=session.id, ref=active["id"]).state == "refused"


def test_temporary_failure(saved):
    original = saved.store.load

    def busy(key):
        if key == saved.key:
            raise PermissionError
        return original(key)

    with patch.object(saved.store, "load", busy):
        assert saved.store.catalogue()[1] == {saved.key: "not opened now"}
        row = next(r for r in rows(Bench(saved.client, "library")) if r["id"] == saved.key)
        assert "Close programs" in row["warnings"] and not row["inspect"] and not row["erase"]
        assert saved.bench.send("library.erase", session=saved.key).state == "refused"


def snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def erase(saved, *, file=False, legacy=False, confirm=True):
    url = "/api/drive/sessions/" + saved.key
    if file:
        url += "/files/originals/" + quote(NAME)
    if legacy:
        return saved.client.delete(url, headers=saved.headers, json={"confirm": confirm}).status_code
    if file:
        offer = result(saved.bench, INSPECT, session=saved.key)["files"]["rows"][0]["erase"]
    else:
        offer = next(row["erase"] for row in rows(saved.bench) if row["id"] == saved.key)
    return saved.bench.send(offer, confirm=confirm)


@pytest.mark.parametrize("legacy", [True, False])
def test_second_press_after_save_failure(saved, legacy):
    store = saved.store
    with patch.object(store, "save", side_effect=PermissionError):
        failed = erase(saved, file=True, legacy=legacy)
        if legacy:
            assert failed == 503
        else:
            assert "The file is gone. Its entry could not be removed. Press Delete again." in str(failed.result)
    assert not (store.session_dir(saved.key) / "originals" / NAME).exists()
    assert store.load(saved.key).files
    done = erase(saved, file=True, legacy=legacy)
    assert (done if legacy else done.status) == 200
    assert not store.load(saved.key).files


@pytest.mark.parametrize("legacy", [True, False])
def test_second_press_after_locked_file(saved, legacy):
    store = saved.store
    folder = store.session_dir(saved.key)
    stuck = folder / "zz-held.txt"
    stuck.write_bytes(b"held")
    original = files.remove_tree

    def partial(path, **kwargs):
        if path == folder and stuck.exists():
            for child in sorted(folder.iterdir()):
                if child == stuck:
                    raise PermissionError
                if child.is_file():
                    child.unlink()
        original(path, **kwargs)

    unlink = Path.unlink

    def hold(path, *args, **kwargs):
        if path == stuck:
            raise PermissionError
        return unlink(path, *args, **kwargs)

    with patch.object(files, "remove_tree", partial), patch.object(Path, "unlink", hold):
        failed = erase(saved, legacy=legacy)
        if legacy:
            assert failed == 503
        else:
            assert "Close programs that use them and delete again." in str(failed.result)
    assert saved.key in [s.id for s in store.list()]
    done = erase(saved, legacy=legacy)
    assert (done if legacy else done.status) == 200 and not folder.exists()


def test_remove_only_what_was_reviewed(saved):
    store, key = saved.store, saved.key
    before = snapshot(store.root)
    sibling = store.session_dir(saved.other)
    untouched = snapshot(sibling)
    folder = store.session_dir(key)
    for file in (True, False):
        pending = erase(saved, file=file, confirm=False)
        assert pending.status == 428 and NAME in pending.review
        assert "cannot be undone" in pending.review
        assert snapshot(store.root) == before
    pending = erase(saved, file=True)
    assert "Rows imported from it stay." in pending.review and "Quarantine" in pending.review
    assert not store.load(key).files and store.load(key).parts
    assert not (folder / "originals" / NAME).exists()
    assert NAME not in str(saved.field.audit.call_args_list)
    assert erase(saved).status == 200
    assert not folder.exists() and snapshot(sibling) == untouched


def test_damaged_recording_held_by_starting_recorder(saved):
    saved.store.session_dir(saved.key).joinpath("session.json").write_bytes(b"{")
    saved.bench = Bench(saved.client, "library")
    row, = (row for row in rows(saved.bench) if row["recording"] == saved.key)
    assert row["state"] == "unreadable" and not row["erase"]["blocked"]
    with patch.object(DriveRecorder, "active", return_value=object()):
        row, = (row for row in rows(saved.bench) if row["recording"] == saved.key)
        assert row["erase"]["blocked"] == "Stop the recording first."
        assert erase(saved).state == "refused"
    assert saved.store.session_dir(saved.key).exists()


def test_many_files_bound_even_beyond_preview(saved):
    folder = saved.store.session_dir(saved.key)
    for n in range(205):
        (folder / f"entry-{n:03}.txt").write_bytes(b"x")
    answer = erase(saved, confirm=False)
    assert "entry-000.txt" in answer.review and "entry-204.txt" not in answer.review
    assert " more" in answer.review and "files," in answer.review


def test_part_rows_remain(saved):
    store, key = saved.store, saved.key
    data = survey(1).decode().splitlines()
    row = survey_files.read_survey_csv("\n".join(data[:3]) + "\n").rows[0].observation.to_json()
    row.update(seq=1, session_id=key)
    store.append(key, "observations", [row])
    url = f"/api/drive/sessions/{key}/export?format=csv"
    before = saved.client.get(url).data
    assert b"Example" in before
    part = result(saved.bench, INSPECT, session=key)["files"]["rows"][1]
    done = saved.bench.send(part["erase"])
    assert "Its rows stay in this drive's records and in every export." in done.review
    assert done.status == 200 and not store.load(key).parts
    assert saved.client.get(url).data == before


def test_damaged_folder_with_link_and_unreadable_entry(saved):
    folder = saved.store.session_dir(saved.key)
    (folder / "session.json").write_bytes(b"{")
    target = saved.store.root / "outside"
    target.write_bytes(b"unchanged")
    link = folder / "inside"
    try:
        link.symlink_to(target)
    except OSError:
        import _winapi

        directory = saved.store.root / "target"
        directory.mkdir()
        target = directory / "kept"
        target.write_bytes(b"unchanged")
        _winapi.CreateJunction(str(directory), str(link))
    odd = folder / "odd"
    odd.write_bytes(b"unknown")
    original = Path.lstat

    def unreadable(path):
        if path == odd:
            raise PermissionError
        return original(path)

    saved.bench = Bench(saved.client, "library")
    with patch.object(Path, "lstat", unreadable):
        answer = erase(saved)
    assert "cannot be read, so its name, state and what was sent are not known." in answer.review
    assert "2 entries could not be read. They go too." in answer.review
    assert answer.status == 200 and answer.result["message"] == "Recording removed."
    assert not folder.exists() and target.read_bytes() == b"unchanged"


@pytest.mark.parametrize("file", [False, True])
def test_change_between_question_and_confirmation(saved, file):
    store, key = saved.store, saved.key
    folder = store.session_dir(key)
    post = saved.client.post

    def before_confirmation(path, **kwargs):
        if "X-Workspace-Decision" in kwargs["headers"]:
            if file:
                (folder / "originals" / NAME).write_bytes(b"replacement")
            else:
                (folder / "addition").write_bytes(b"added")
        return post(path, **kwargs)

    with patch.object(saved.client, "post", before_confirmation):
        answer = erase(saved, file=file)
    assert answer.review and answer.state == "refused"
    assert (folder / "originals" / NAME).exists()


@pytest.mark.parametrize("change", ["file", "folder", "running", "damaged"])
def test_change_after_acceptance_refuses_under_lock(saved, change):
    store, key = saved.store, saved.key
    folder = store.session_dir(key)
    session = store.load(key)
    if change == "damaged":
        (folder / "session.json").write_bytes(b"{")
        saved.bench = Bench(saved.client, "library")

    def change_at_start(action, **kwargs):
        if action != "workspace_started":
            return
        if change == "file":
            (folder / "originals" / NAME).write_bytes(b"new")
        elif change == "folder":
            (folder / "added.csv").write_bytes(b"new")
        elif change == "running":
            store.save(replace(session, state="running"))
        else:
            saved.drive._active = SimpleNamespace(recorder=SimpleNamespace(session=session))

    saved.field.audit.side_effect = change_at_start
    done = erase(saved, file=change == "file")
    assert done.state == "refused" and folder.is_dir()
    assert (folder / "originals" / NAME).exists()


def test_resume_once_with_current_choices(saved):
    entry = next(row for row in rows(saved.bench) if row["id"] == saved.key)
    pending = saved.bench.send(entry["resume"], confirm=False)
    saved.drive.resume.assert_not_called()
    for words in ("River walk", "representative", "Uploads do not start automatically.",
                  "An active scan sends probe requests from this computer or scanner nodes."):
        assert words in pending.review
    done = saved.bench.send(entry["resume"])
    assert done.result["state"] == "running" and done.result["recording"] == saved.key
    assert done.result["drive"] == "/work/capture/drive?run=" + saved.key
    saved.drive.resume.assert_called_once_with(saved.key, stopped=ANY)
    assert saved.bench.send(entry["resume"]).reason == "This recording is already running."
    assert saved.bench.send("library.resume", session=saved.other).reason == "Another drive is running."
    saved.drive.resume.assert_called_once()


@pytest.mark.parametrize("origin,state", [("import", "stopped"), ("live", "discarded")])
def test_no_resume(saved, origin, state):
    session = saved.store.load(saved.key)
    saved.store.save(replace(session, origin=origin, state=state))
    bench = Bench(saved.client, "library")
    assert not next(row for row in rows(bench) if row["id"] == saved.key)["resume"]
    assert bench.send("library.resume", session=saved.key).state == "refused"
    saved.drive.resume.assert_not_called()


@pytest.mark.parametrize("change", ["gone", "reconnected", "remote", "policy", "uploads", "none"])
def test_resume_rechecks_board_and_settings(saved, change):
    session = saved.store.load(saved.key)
    refs = (SourceRef("board", "USB-A", via="boards"), SourceRef("board", "USB-B", via="boards"))
    saved.store.save(replace(session, sources=refs))
    field = saved.field
    field.device_manager._devices["USB-B"].connected = True
    connected = ["USB-A", "USB-B"]
    field._services["boards"] = SimpleNamespace(connected=lambda: connected)
    post = saved.client.post
    automatic = {"auto_upload": True}
    load = field.load_settings

    def confirming(path, **kwargs):
        if "X-Workspace-Decision" in kwargs["headers"]:
            if change == "gone":
                connected.pop()
            elif change == "reconnected":
                field.device_manager._firmware_generation["USB-B"] = 5
            elif change == "remote":
                kwargs["headers"]["X-Forwarded-For"] = "192.0.2.1"
            elif change == "policy":
                saved.drive.preferences.return_value = {"drive": {"part_rows": 900}}
            elif change == "uploads":
                automatic["auto_upload"] = False
        return post(path, **kwargs)

    with patch.object(saved.client, "post", confirming), patch.object(
            field, "load_settings", lambda: {**load(), "uploads": automatic}):
        answer = saved.bench.send("library.resume", session=saved.key)
    assert "USB-A, USB-B" in answer.review
    assert ("Upload on its own is on. Ending this drive in the workspace keeps its files on this "
            "computer. Stop and save on the older Drive page sends its finished files.") in answer.review
    if change == "none":
        assert answer.state == "done", answer
        saved.drive.resume.assert_called_once_with(saved.key, stopped=ANY)
    else:
        assert answer.state == "refused", answer
        saved.drive.resume.assert_not_called()


def test_resume_start_unconfirmed(saved):
    saved.drive.resume.side_effect = OSError
    assert saved.bench.send("library.resume", session=saved.key).state == "unknown"
    saved.drive.resume.assert_called_once_with(saved.key, stopped=ANY)


@contextmanager
def unreadable_examples(store):
    if "--second" not in sys.argv:
        yield
        return
    damaged = store.create("live", "Damaged").id
    (store.session_dir(damaged) / "session.json").write_bytes(b"{")
    busy = store.create("live", "Busy").id
    load = store.load

    def read(key):
        if key == busy:
            raise PermissionError
        return load(key)

    with patch.object(store, "load", read):
        yield


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as state, unreadable_examples(state.store):
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
