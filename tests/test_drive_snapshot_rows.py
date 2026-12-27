import csv
import gzip
import json
import os
from dataclasses import replace
from datetime import datetime
from io import BytesIO, StringIO
from unittest.mock import Mock, patch
from zipfile import ZipFile

import pytest

from src.core.drive.legacy_folder import read_folder
from src.core.drive.recorder import DriveRecorder, recover
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.aircraft import Aircraft
from src.core.field.drive import DriveWarning
from src.core.field.mesh import MeshPeer
from tests.drive_folders import Crash
from tests.test_boards_workspace import field as field
from tests.test_drive_damaged_rows import DOUBLE, SINGLE, SUFFIX, damage, keep, resume, warnings
from tests.test_drive_damaged_rows import drive as drive

BACKUP = "Original snapshots are saved as .bak files in this drive folder."
EXTRA = "1 extra snapshot row is only in the local backup."
STREAMS = ("aircraft", "mesh_nodes")


def publish(drive, number, seen=10):
    drive.ctx.hub.publish("aircraft", Aircraft.from_json(dict(
        icao=f"AB{number:04X}", callsign="Test", category="", first_seen=10, last_seen=seen,
        messages=1, position_valid=False, source="import",
    )))
    drive.ctx.hub.publish("mesh_node", MeshPeer.from_json(dict(
        network="meshtastic", node_id=f"abcd{number:04x}", public_key="", name="Peer",
        short_name="", role="", first_seen=10, last_seen=seen, heard=1, origin="import",
        via_mqtt=False,
    )))


@pytest.fixture
def snapshots(drive, monkeypatch):
    monkeypatch.setattr("src.core.drive.recorder.Thread", Mock())
    resume(drive)
    publish(drive, 1)
    publish(drive, 2)
    keep(drive)
    return {name: drive.folder / f"{name}.jsonl" for name in STREAMS}


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def line(row):
    return json.dumps(row).encode() + b"\n"


def broken(path, defect):
    first, second = rows(path)
    first["future"] = {"version": 2}
    aircraft = path.stem == "aircraft"
    key = "icao" if aircraft else "network"
    bad = dict(second)
    if defect == "missing":
        del bad[key]
    elif defect == "list":
        bad[key] = []
    elif defect in ("node_id", "last_seen"):
        del bad[defect]
    elif defect == "number":
        bad["node_id"] = 1
    elif defect == "length":
        bad["node_id"] = "0123456789abcdef"
    elif defect == "surrogate":
        bad["future"] = "\ud800"
    elif defect == "nan":
        bad["future"] = float("nan")
    elif defect == "name":
        bad["callsign" if aircraft else "name"] = "\ud800"
    elif defect == "date":
        bad["last_seen"] = 170000000000
    raw = {"utf8": b"\xff\n", "array": b"[]\n", "json": b"not json\n"}.get(defect, line(bad))
    if defect == "tail":
        data = line(first) + line(second) + raw.rstrip(b"\n")
    else:
        data = line(first) + raw + line(second)
    path.write_bytes(data)
    return data, [first, second]


def texts(data):
    return [w["text"] for w in data["warnings"]]


@pytest.mark.parametrize(("stream", "defect"), [
    (stream, defect) for stream in STREAMS for defect in (
        "missing", "list", "last_seen", "utf8", "array", "json", "surrogate", "nan", "tail",
    )
] + [("mesh_nodes", case) for case in ("node_id", "number", "length")])
def test_resume_counts_what_it_leaves_out(drive, snapshots, stream, defect):
    path = snapshots[stream]
    data, good = broken(path, defect)
    answer = resume(drive)
    assert texts(answer) == [SINGLE, BACKUP]
    assert all(w["code"] == "storage" and w["lasting"] for w in answer["warnings"])
    assert texts(keep(drive)) == [SINGLE, BACKUP]
    assert rows(path) == good
    assert path.with_suffix(".1.bak").read_bytes() == data


def test_each_resume_reports_current_damage_and_keeps_acknowledgement(drive, snapshots):
    session = drive.store.load(drive.id)
    old = DriveWarning("storage", "Recording may be incomplete.", session.started_at, False, True)
    drive.store.save(replace(session, warnings=(old,)))
    damage(drive.observations)
    for path in snapshots.values():
        broken(path, "json")
    expected = [old.text, "3 saved rows" + SUFFIX, BACKUP]
    answer = resume(drive)
    assert texts(answer) == texts(drive.state()) == expected
    stopped = drive.client.post(drive.path + "/stop", json={"keep": True})
    assert stopped.status_code == 200
    assert texts(stopped.json) == texts(drive.client.get(drive.path).json) == expected
    session = drive.store.load(drive.id)
    saved = replace(session.warnings[-1], acknowledged=True, since=session.started_at)
    drive.store.save(replace(session, warnings=(*session.warnings[:-1], saved)))
    again = resume(drive)
    assert texts(again) == [old.text, SINGLE, BACKUP]
    assert again["warnings"][-1] == saved.to_json()
    keep(drive)
    broken(snapshots["mesh_nodes"], "json")
    assert not resume(drive)["warnings"][-1]["acknowledged"]
    keep(drive)


def test_missing_and_empty_files_need_no_copy(drive, snapshots):
    snapshots["aircraft"].rename(drive.folder / "unused")
    snapshots["mesh_nodes"].write_bytes(b"")
    assert texts(resume(drive)) == []
    keep(drive)
    assert not list(drive.folder.glob("*.bak"))


def test_only_numbered_regular_copies_count(drive, snapshots, monkeypatch):
    for name in ("aircraft.0.bak", "aircraft.1.bak.tmp", "other.1.bak", "mesh_nodes.1.bak"):
        (drive.folder / name).write_bytes(b"other")
    (drive.folder / "aircraft.1.bak").mkdir()
    link = drive.folder / "mesh_nodes.1.bak"
    path_type = type(link)
    is_link = path_type.is_symlink
    monkeypatch.setattr(path_type, "is_symlink", lambda p: p == link or is_link(p))
    assert not drive.store.kept_snapshots(drive.id)
    drive.store.keep_snapshot(drive.id, "mesh_nodes", b"other")
    assert (drive.folder / "mesh_nodes.2.bak").read_bytes() == b"other"
    assert drive.store.kept_snapshots(drive.id)
    monkeypatch.setattr(path_type, "is_symlink", lambda p: p == snapshots["aircraft"] or is_link(p))
    with pytest.raises(ValueError, match="unexpected link"):
        drive.store.read_snapshot(drive.id, "aircraft")


def test_only_bad_lines(drive, snapshots):
    path = snapshots["aircraft"]
    data = b"not\rjson\n{}"
    path.write_bytes(data)
    assert texts(resume(drive)) == [DOUBLE, BACKUP]
    keep(drive)
    assert path.read_bytes() == b""
    assert path.with_suffix(".1.bak").read_bytes() == data


def damage_both(snapshots):
    originals = {}
    for name, path in snapshots.items():
        data = path.read_bytes().replace(b"\n", b"\r\n") + b'{"torn"'
        path.write_bytes(data)
        originals[name] = data
    return originals


def test_the_copy_is_whole_before_the_file_changes(drive, snapshots, monkeypatch):
    originals = damage_both(snapshots)
    write = drive.store.write_snapshot
    writes = []

    def check(id, stream, records):
        if not writes:
            for name, path in snapshots.items():
                assert path.read_bytes() == originals[name]
                assert path.with_suffix(".1.bak").read_bytes() == originals[name]
        writes.append(stream)
        return write(id, stream, records)

    with monkeypatch.context() as change:
        change.setattr(drive.store, "write_snapshot", check)
        resume(drive)
        state = json.dumps(drive.state())
        keep(drive)
    assert writes[:2] == list(STREAMS)
    listed = {f.name for f in read_folder(drive.folder).files}
    for name, path in snapshots.items():
        copy = path.with_suffix(".1.bak").name
        assert copy in listed and copy not in state
        assert copy.encode() not in (drive.folder / "session.json").read_bytes()
        path.write_bytes(originals[name])
    resume(drive)
    keep(drive)
    assert len(list(drive.folder.glob("*.bak"))) == 2
    changed = originals["aircraft"] + b"!"
    snapshots["aircraft"].write_bytes(changed)
    resume(drive)
    keep(drive)
    assert (drive.folder / "aircraft.1.bak").read_bytes() == originals["aircraft"]
    assert (drive.folder / "aircraft.2.bak").read_bytes() == changed


@pytest.mark.parametrize("taken", ["folder", "link", "file", "unreadable"])
def test_occupied_copy_names_are_skipped(drive, snapshots, taken, monkeypatch):
    path = snapshots["aircraft"]
    data, _ = broken(path, "json")
    first = path.with_suffix(".1.bak")
    if taken == "folder":
        first.mkdir()
    elif taken == "link":
        try:
            first.symlink_to(path)
        except OSError as error:
            pytest.skip(str(error))
    else:
        first.write_bytes(b"other")
        if taken == "unreadable":
            read = type(first).read_bytes

            def denied(file):
                if file == first:
                    raise PermissionError
                return read(file)

            monkeypatch.setattr(type(first), "read_bytes", denied)
    resume(drive)
    keep(drive)
    assert path.with_suffix(".2.bak").read_bytes() == data
    if taken == "file":
        assert first.read_bytes() == b"other"


@pytest.mark.parametrize("failure", ["read", "copy"])
def test_failure_before_recording_leaves_both_snapshots(drive, snapshots, failure):
    originals = damage_both(snapshots)
    write = files.atomic_write
    read = type(drive.folder).read_bytes

    def fail_copy(path, *args, **kwargs):
        if path.name == "mesh_nodes.1.bak":
            raise OSError
        return write(path, *args, **kwargs)

    def fail_read(path):
        if path == snapshots["mesh_nodes"]:
            raise OSError
        return read(path)

    with (patch.object(files, "atomic_write", fail_copy) if failure == "copy"
          else patch.object(type(drive.folder), "read_bytes", fail_read)):
        response = drive.client.post(drive.path + "/resume?boards=1", json={})
    assert response.status_code == 503
    assert response.json["error"] == "Drive service or storage not available."
    assert not drive.ingestor.feed.handlers() and not drive.state()["active"]
    assert DriveRecorder.active(drive.store, drive.id) is None
    assert {name: path.read_bytes() for name, path in snapshots.items()} == originals
    assert (drive.folder / "aircraft.1.bak").read_bytes() == originals["aircraft"]
    resume(drive)
    keep(drive)
    assert len(list(drive.folder.glob("aircraft.*.bak"))) == 1


def test_refused_board_start_keeps_original_files(drive, snapshots, monkeypatch):
    originals = damage_both(snapshots)
    monkeypatch.setattr(drive.services["boards"], "start", lambda *args: {"ok": False})
    assert drive.client.post(drive.path + "/resume?boards=1", json={}).status_code == 400
    for name, path in snapshots.items():
        assert path.with_suffix(".1.bak").read_bytes() == originals[name]
        assert path.read_bytes() == originals[name].replace(b"\r\n", b"\n").split(b'{"torn"')[0]


@pytest.mark.parametrize(("stage", "replaced", "expected"), [
    ("copy", 0, DOUBLE), ("before", 0, DOUBLE), ("between", 1, SINGLE),
    ("snapshots", 2, None), ("journal", 2, None),
])
def test_the_app_can_die_at_any_step(drive, snapshots, stage, replaced, expected):
    good = {name: rows(path) for name, path in snapshots.items()}
    originals = damage_both(snapshots)
    write = files.atomic_write

    def crash(path, data, *args, **kwargs):
        if stage == "copy" and path.name == "mesh_nodes.1.bak":
            path.with_suffix(".tmp").write_bytes(data[:10])
            raise Crash
        write(path, data, *args, **kwargs)
        if path.name == {"between": "aircraft.jsonl", "snapshots": "mesh_nodes.jsonl",
                         "journal": "journal.json"}.get(stage):
            raise Crash

    with patch.object(files, "atomic_write", crash), pytest.raises(Crash):
        recorder = DriveRecorder(drive.store, drive.store.load(drive.id), None, {}, None)
        if stage == "before":
            raise Crash
        recorder.checkpoint()
    store = SessionStore(drive.store.root)
    store.recover_interrupted(lambda db, key: recover(db, key, restore_parts=True))
    recovered = store.load(drive.id)
    recovered_text = [w.text for w in recovered.warnings]
    if replaced:
        assert recovered_text.count(BACKUP) == 1
        assert not next(w for w in recovered.warnings if w.text == BACKUP).acknowledged
        assert DOUBLE in recovered_text
    for i, (name, path) in enumerate(snapshots.items()):
        if i < replaced:
            assert rows(path) == good[name]
            assert path.with_suffix(".1.bak").read_bytes() == originals[name]
        else:
            assert path.read_bytes() == originals[name]
    resumed = resume(drive)
    assert warnings(resumed) == ([expected] if expected else [])
    assert texts(resumed).count(BACKUP) == 1
    keep(drive)
    for name, path in snapshots.items():
        assert rows(path) == good[name]
        assert [p.read_bytes() for p in drive.folder.glob(f"{name}.*.bak")] == [originals[name]]


@pytest.mark.parametrize("bad_rows", [1, 2])
def test_recovery_keeps_the_newest_damage_and_backup(drive, snapshots, bad_rows):
    path = snapshots["aircraft"]
    original = path.read_bytes()
    path.write_bytes(original + b"bad\n")
    resume(drive)
    recorder = DriveRecorder.active(drive.store, drive.id)
    notice = next(w for w in recorder.warning_snapshot()["warnings"] if w["text"] == BACKUP)
    assert recorder.acknowledge_warning(notice["occurrence"])
    assert keep(drive)["warnings"][-1]["acknowledged"]
    path.write_bytes(original + b"different\n" * bad_rows)
    write = files.atomic_write

    def interrupt(file, data):
        if file.name == "journal.json":
            raise Crash
        write(file, data)

    with patch.object(files, "atomic_write", interrupt), pytest.raises(Crash):
        current = DriveRecorder(drive.store, drive.store.load(drive.id), None, {}, None)
        current.checkpoint()
    manifest = drive.store.load(drive.id)
    assert not manifest.warnings[-1].acknowledged
    recovered = recover(SessionStore(drive.store.root), drive.id, restore_parts=True)
    assert warnings(recovered.to_json()) == [SINGLE if bad_rows == 1 else DOUBLE]
    assert [w for w in recovered.warnings if w.text == BACKUP] == [manifest.warnings[-1]]
    for _ in range(2):
        assert resume(drive)["warnings"][-1] == manifest.warnings[-1].to_json()
        keep(drive)


def test_newer_stop_journal_keeps_its_acknowledgement(drive, snapshots):
    broken(snapshots["aircraft"], "json")
    resume(drive)
    running = drive.store.load(drive.id)
    recorder = DriveRecorder.active(drive.store, drive.id)
    notice = next(w for w in recorder.warning_snapshot()["warnings"] if w["text"] == BACKUP)
    assert recorder.acknowledge_warning(notice["occurrence"])
    keep(drive)
    drive.store.save(running)
    os.utime(drive.folder / "session.json", (100, 100))
    recovered = recover(drive.store, drive.id)
    assert next(w for w in recovered.warnings if w.text == BACKUP).acknowledged


def test_copy_newer_than_checkpoint_requires_acknowledgement(drive, snapshots):
    journal = drive.folder / "journal.json"
    saved = drive.store.load(drive.id)
    notice = DriveWarning("storage", BACKUP, saved.started_at, True, True)
    running = replace(saved, state="running", stopped_at=None, warnings=(notice,))
    drive.store.save(running)
    journal.write_bytes(line(dict(json.loads(journal.read_bytes()), session=running.to_json())))
    os.utime(journal, (100, 100))
    snapshots["aircraft"].with_suffix(".1.bak").write_bytes(b"new")
    recovered = recover(drive.store, drive.id)
    assert not next(w for w in recovered.warnings if w.text == BACKUP).acknowledged


@pytest.mark.parametrize("stream", STREAMS)
@pytest.mark.parametrize("case", ["uppercase", "gap", "equal_length"])
def test_backup_lookup_checks_all_names_and_bytes(drive, snapshots, stream, case):
    path = snapshots[stream]
    data, _ = broken(path, "json")
    first = path.with_suffix(".1.bak")
    if case == "uppercase":
        first.with_name(first.name.upper()).write_bytes(data)
    else:
        first.write_bytes(b"x" * len(data))
        if case == "gap":
            path.with_suffix(".3.bak").write_bytes(data)
    assert texts(resume(drive)) == [SINGLE, BACKUP]
    keep(drive)
    assert path.with_suffix(".2.bak").exists() == (case == "equal_length")
    assert sum(p.read_bytes() == data for p in drive.folder.iterdir() if p.is_file()) == 1
    if case != "uppercase":
        assert first.read_bytes() == b"x" * len(data)


@pytest.mark.parametrize("case", ["unreadable", "repeated", "excess"])
def test_resume_reports_the_keys_in_use(drive, snapshots, case):
    for stream, path in snapshots.items():
        first = rows(path)[0]
        if case == "unreadable":
            path.write_bytes(b"bad\n{}\n")
            count = 0
        elif case == "repeated":
            path.write_bytes(line(first) * 2)
            count = 1
        else:
            key, width = ("icao", 6) if stream == "aircraft" else ("node_id", 8)
            path.write_bytes(b"".join(line(first | {key: f"{i:0{width}X}"}) for i in range(20001)))
            count = 20000
    answer = resume(drive)
    if case == "excess":
        assert texts(answer) == ["2 extra snapshot rows are only in the local backup.", BACKUP]
    saved = drive.store.load(drive.id).to_json()
    for state in (answer, saved, drive.state(), keep(drive)):
        assert state["counts"]["aircraft"] == state["counts"]["mesh"] == count


def test_the_first_twenty_thousand_keys_stay(drive, snapshots):
    path = snapshots["aircraft"]
    first = rows(path)[0]
    fleet = [dict(first, icao=f"{i:06X}") for i in range(20001)]
    latest = dict(fleet[0], last_seen=12)
    data = b"".join(map(line, fleet)) + line(latest) + b"{"
    path.write_bytes(data)
    answer = resume(drive)
    assert texts(answer) == [SINGLE, EXTRA, BACKUP]
    keep(drive)
    assert rows(path) == [latest, *fleet[1:20000]]
    assert path.with_suffix(".1.bak").read_bytes() == data
    assert texts(resume(drive)) == [BACKUP]
    keep(drive)


def test_repeated_node_keeps_its_place(drive, snapshots):
    path = snapshots["mesh_nodes"]
    first, second = rows(path)
    latest = dict(first, node_id=first["node_id"].upper(), last_seen=20)
    data = path.read_bytes() + line(latest)
    path.write_bytes(data)
    assert texts(resume(drive)) == [BACKUP]
    keep(drive)
    assert rows(path) == [latest, second]
    assert path.with_suffix(".1.bak").read_bytes() == data


def test_clean_snapshots_still_take_live_updates(drive, snapshots):
    for path in snapshots.values():
        first, last = rows(path)
        path.write_bytes(line(dict(first, future=True)) + line(last))
    assert texts(resume(drive)) == []
    publish(drive, 2, seen=30)
    keep(drive)
    for path in snapshots.values():
        first, last = rows(path)
        assert first["future"] and last["last_seen"] == 30
    assert not list(drive.folder.glob("*.bak"))


def download(drive, stream):
    fmt = "aircraft" if stream == "aircraft" else "mesh"
    return drive.client.get(drive.path + "/export?format=" + fmt)


def contents(response):
    with ZipFile(BytesIO(response.data)) as archive:
        table, snapshot = sorted(archive.namelist())
        data = json.loads(gzip.decompress(archive.read(snapshot)))
        return list(csv.reader(StringIO(archive.read(table).decode())))[1:], data


def folder_bytes(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class LimitedDate(datetime):
    @classmethod
    def fromtimestamp(cls, seconds, tz=None):
        date = super().fromtimestamp(seconds, tz)
        # Exercise the same refusal on systems that can format this date.
        if seconds == 170000000000:
            raise OverflowError
        return date


@pytest.mark.parametrize("stream", STREAMS)
@pytest.mark.parametrize("defect", ["missing", "json", "name", "date"])
def test_a_zip_leaves_out_and_counts_a_damaged_row(drive, snapshots, stream, defect, monkeypatch):
    if defect == "date":
        module = "aircraft" if stream == "aircraft" else "lora"
        monkeypatch.setattr(f"src.core.{module}.files.datetime", LimitedDate)
    raw, good = broken(snapshots[stream], defect)
    before = folder_bytes(drive.folder)
    response = download(drive, stream)
    assert response.status_code == 200, response.json
    assert response.headers["X-Drive-Damaged-Rows"] == "1"
    table, data = contents(response)
    assert len(table) + int(response.headers["X-Drive-Damaged-Rows"]) == raw.count(b"\n")
    if stream == "aircraft":
        assert [r[0] for r in table] == [r["hex"] for r in data["aircraft"]] == [
            r["icao"].lower() for r in good
        ]
    else:
        assert [r[1] for r in table] == [r["node_id"] for r in data["nodes"]] == [
            r["node_id"] for r in good
        ]
    assert folder_bytes(drive.folder) == before


@pytest.mark.parametrize("stream", STREAMS)
def test_zip_keeps_repeats_and_distinguishes_empty_from_unreadable(drive, snapshots, stream):
    path = snapshots[stream]
    first = rows(path)[0]
    path.write_bytes(line(first) * 2)
    response = download(drive, stream)
    assert response.headers["X-Drive-Damaged-Rows"] == "0"
    table, _ = contents(response)
    assert len(table) == 2 and table[0] == table[1]
    path.write_bytes(b"not json\n{}\n")
    refused = download(drive, stream)
    assert refused.status_code == 409
    assert refused.json == {"error": "None of the saved rows could be read."}
    path.write_bytes(b"")
    assert download(drive, stream).status_code == 404
