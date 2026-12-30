import json
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest

from src.core.drive.recorder import DriveRecorder
from src.core.drive.service import _BoardRecorder
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.drive import DrivePart
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.source import FileKind, SourceRef
from tests.test_drive_recorder import Position, sighting
from tests.test_drive_report import saved
from tests.test_drive_report import sighting as imported


class Crash(BaseException):
    pass


def _interrupt(recorder, stage):
    store = recorder.store
    target, method, last = {
        "part": (files, "atomic_write", "part-00002.jsonl"),
        "snapshots": (store, "write_snapshot", "mesh_nodes"),
        "journal": (files, "atomic_write", "journal.json"),
        "appends": (store, "append", "track"),
        "manifest": (store, "save", None),
    }[stage]
    write = getattr(target, method)

    def interrupted(*args):
        result = write(*args)
        if target is files:
            name = args[0].name
        else:
            name = args[1] if len(args) > 1 else None
        if name == last:
            raise Crash
        return result

    with patch.object(target, method, interrupted), pytest.raises(Crash):
        recorder.checkpoint()


@patch("time.time", lambda: 1700000000.0)
@patch("src.core.drive.recorder.Thread", Mock())
def _record(tmp_path, policy="full", stage=None, parts=2, board=False):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    source = SourceRef("board", "receiver", via="boards", hops=None, air=False)
    if board:
        session = replace(session, sources=(source,))
    start = session.started_at
    prefs = {"row_policy": policy, "part_rows": 2}
    kind = _BoardRecorder if board else DriveRecorder
    recorder = kind(store, session, Position(start), prefs, None)
    t = start + 100
    alert = Alert.from_json(dict(
        id="event", time_utc=t, category="test", label="", confidence="low", evidence=[],
        transport="mesh", key="ab123456", name="", vendor="", count=1, first_seen=t,
        last_seen=t, sources=[], priority=1, state="new", incident="",
    ))
    recorder.on_alert(alert)
    for i in range(3 if stage else parts * 2):
        if i == 2:
            recorder.checkpoint()
            assert recorder.update_alert(replace(alert, count=2, last_seen=t + i))
        obs = sighting(t + i, i)
        if board:
            obs = replace(obs, source=source, session_id=session.id)
        recorder.on_observation(obs)
        recorder.on_mesh_packet(MeshPacket(
            i + 1, t + i, "meshtastic", 915000000, 7, 125000, -60, 9, 8, "ab123456", "", {}, None,
        ))
        recorder.on_aircraft(Aircraft.from_json(dict(
            icao="ABC123", callsign="", category="", first_seen=t, last_seen=t + i,
            messages=i + 1, position_valid=False, source="external",
        )))
        recorder.on_mesh_node(MeshPeer.from_json(dict(
            network="meshtastic", node_id="ab123456", public_key="", name="", short_name="",
            role="", first_seen=t, last_seen=t + i, heard=i + 1, origin="air", via_mqtt=False,
        )))
    if stage:
        _interrupt(recorder, stage)
        del recorder
    else:
        assert recorder.finish(keep=True).state == "stopped"
    return store.session_dir(session.id)


def clean_representative(tmp_path):
    return _record(tmp_path, "representative")


def clean_full(tmp_path):
    return _record(tmp_path)


def crash_after_part_file(tmp_path):
    return _record(tmp_path, stage="part")


def crash_after_snapshots(tmp_path):
    return _record(tmp_path, stage="snapshots")


def crash_after_journal(tmp_path):
    return _record(tmp_path, stage="journal")


def crash_after_appends(tmp_path):
    return _record(tmp_path, stage="appends")


def crash_after_manifest(tmp_path):
    return _record(tmp_path, stage="manifest")


def _torn(tmp_path, whole):
    path = crash_after_journal(tmp_path)
    journal = json.loads((path / "journal.json").read_bytes())
    row = json.dumps(journal["observations"][0], ensure_ascii=False, separators=(",", ":")).encode()
    with (path / "observations.jsonl").open("ab") as stream:
        stream.write(row if whole else row[:len(row) // 2])
    return path


def torn_partial(tmp_path):
    return _torn(tmp_path, False)


def torn_whole(tmp_path):
    return _torn(tmp_path, True)


def damaged_middle(tmp_path):
    path = clean_full(tmp_path)
    file = path / "observations.jsonl"
    rows = file.read_bytes().splitlines(keepends=True)
    rows[1] = b"\xff\n"
    file.write_bytes(b"".join(rows))
    return path


def journal_conflict(tmp_path):
    path = crash_after_journal(tmp_path)
    # The first alert precedes the cursor. Only a conflicting revision can stop recovery.
    row = json.loads((path / "journal.json").read_bytes())["alerts"][0]
    SessionStore(tmp_path).append(path.name, "alerts", [dict(row, count=3)])
    return path


def journal_not_json(tmp_path):
    path = crash_after_journal(tmp_path)
    (path / "journal.json").write_bytes(b"{")
    return path


def part_removed(tmp_path):
    path = _record(tmp_path, parts=3)
    store = SessionStore(tmp_path)
    second = store.load(path.name).parts[1]
    store.delete_file(path.name, "parts", second.filename, confirm=True)
    return path


def imported_wigle(tmp_path):
    store = SessionStore(tmp_path)
    parts = tuple(DrivePart(i, f"{i}.csv", FileKind.WIGLE, 1, 0, None, "complete", 1200)
                  for i in range(2))
    key = saved(store, imported(lat=None, lon=None), imported(), imported(2, rssi=None),
                imported(3), parts=parts)
    return store.session_dir(key)


def board_totals(tmp_path):
    return _record(tmp_path, stage="journal", board=True)


def missing_part_file(tmp_path):
    path = clean_full(tmp_path)
    (path / "part-00001.jsonl").unlink()
    return path


def missing_track(tmp_path):
    path = clean_full(tmp_path)
    (path / "track.jsonl").unlink()
    return path


def missing_manifest(tmp_path):
    path = clean_full(tmp_path)
    (path / "session.json").unlink()
    return path


def journal_link(tmp_path):
    path = crash_after_journal(tmp_path)
    journal = path / "journal.json"
    target = journal.rename(tmp_path / "checkpoint.json")
    try:
        journal.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Cannot make a journal link: {exc}")
    return path


def refused_row(tmp_path):
    class Backwards(Position):
        def nearest(self, t):
            fix = super().nearest(t)
            return replace(fix, speed_mps=-1.0) if t == self.start + 101 else fix

    heard = sighting
    # Nothing checks a value on its way in, so a recorder keeps both rows as it heard them.
    with patch.dict(globals(), Position=Backwards, sighting=lambda t, i: replace(
            heard(t, i), rssi=1 if i == 1 else -50)):
        return _record(tmp_path)
