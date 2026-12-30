import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.drive import board_feed, service
from src.core.drive.exports import export
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder, recover
from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.source import FileKind
from src.ui.web.workspace.handlers import parity_file_care as care
from tests.drive_folders import crash_after_part_file
from tests.test_board_road import BoardInput
from tests.test_drive_recorder import sighting

FIRST, SECOND, THIRD = "10:00:00:00:00:01", "10:00:00:00:00:02", "10:00:00:00:00:03"


@pytest.fixture
def field(tmp_path):
    ingestor = BoardInput()
    services = {"drive_store": SessionStore(tmp_path)}
    ctx = SimpleNamespace(
        hub=FieldHub(), ingestor=ingestor, service=services.get,
        services=services, health=lambda: {"disk_free_bytes": 32 * 1024**2},
        load_settings=lambda: {"drive": {"row_policy": "full"}},
    )
    services["boards"] = board_feed.build(ctx)
    for name in ("hostradio", "aircraft", "alert_watch"):
        services[name] = SimpleNamespace(status=lambda: {"ok": True, "running": False},
                                         start=lambda *args: {"ok": True},
                                         stop=lambda: {"ok": True})
    services["position"] = SimpleNamespace(
        nearest=lambda when: Fix(when, 1, 2, None, None, None, None, None, "3d", 4, "manual", True),
        status=lambda: {"usable": True},
    )
    radio = services["hostradio"]
    radio.stop_session = lambda run, ble: radio.stop()
    ctx.drive = service.build(ctx)
    yield ctx
    ctx.drive.close()


def record(field, bssid, id=None):
    if id is None:
        id = field.drive.start({"sources": ["boards"]}).id
    else:
        field.drive.resume(id)
    field.ingestor.publish("ap_found", {"bssid": bssid, "ssid": "net", "rssi": -50})
    return field.drive.stop(id, keep=True)


@pytest.fixture
def queue():
    offered = []

    def consume(files, **kwargs):
        offered.extend((item["key"], item["path"].read_bytes()) for item in files)
        return {}

    return SimpleNamespace(admit=lambda: 0, offer=consume, offered=offered)


def assert_third_only(queue, key):
    (name, data), = queue.offered
    assert name == f"{key}/{key}-3.wigle.csv"
    assert THIRD.encode() in data
    assert FIRST.encode() not in data and SECOND.encode() not in data


@pytest.mark.parametrize(("removed", "expected"), [(1, [2, 3]), (2, [1, 3])])
def test_resume_offers_only_the_new_part_after_removal(field, queue, removed, expected):
    store = field.service("drive_store")
    key = record(field, FIRST).id
    saved = record(field, SECOND, key)
    name = saved.parts[removed - 1].filename
    store.delete_file(key, "parts", name, confirm=True)
    field.services["uploads"] = queue
    resumed = record(field, THIRD, key)
    assert [part.index for part in resumed.parts] == expected
    assert not (store.session_dir(key) / name).exists()
    assert_third_only(queue, key)


def change_part(store, key, part, action):
    choice, = (c for c in care._choices(store, [key])
               if c.action == action and c.log.item == part)
    review, save = care._log_change(store, choice, store.session_dir(key))
    assert not review["blocked"]
    save()


def test_resume_leaves_the_quarantined_part_free_for_undo(field, queue):
    store = field.service("drive_store")
    key = record(field, FIRST).id
    saved = record(field, SECOND, key)
    second = saved.parts[1]
    folder = store.session_dir(key)
    original = (folder / second.filename).read_bytes()

    change_part(store, key, second, care.HOLD)
    field.services["uploads"] = queue
    resumed = record(field, THIRD, key)
    change_part(store, key, second, care.UNDO)
    assert [part.index for part in resumed.parts] == [1, 3]
    assert store.load(key).parts == (*saved.parts, resumed.parts[-1])
    assert (folder / second.filename).read_bytes() == original
    assert_third_only(queue, key)


def test_crash_before_first_checkpoint_keeps_quarantined_number_free(tmp_path, monkeypatch):
    folder = crash_after_part_file(tmp_path)
    store = SessionStore(tmp_path)
    key = folder.name
    first, second = recover(store, key, restore_parts=True).parts
    original = (folder / second.filename).read_bytes()
    change_part(store, key, second, care.HOLD)
    held = store.load(key)
    assert held.next_part == 3

    # A second crash leaves the journal from before part 2 reached the manifest.
    monkeypatch.setattr("src.core.drive.recorder.Thread", Mock())
    interrupted = DriveRecorder(store, held, None, {}, None)
    del interrupted

    reopened = SessionStore(tmp_path)
    recovered = recover(reopened, key, restore_parts=True)
    resumed = DriveRecorder(reopened, recovered, None, {}, None)
    resumed.on_observation(sighting(first.created_at + 200, 3))
    saved = resumed.finish(True)
    change_part(reopened, key, second, care.UNDO)
    assert recovered.next_part == 3
    assert [part.index for part in saved.parts] == [1, 3]
    assert reopened.load(key).parts == (first, second, saved.parts[-1])
    assert (folder / second.filename).read_bytes() == original


def test_old_manifest_keeps_numbering_after_removal(field):
    store = field.service("drive_store")
    key = record(field, FIRST).id
    path = store.session_dir(key) / "session.json"
    manifest = json.loads(path.read_bytes())
    manifest.pop("next_part", None)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    saved = record(field, SECOND, key)
    assert [part.index for part in saved.parts] == [1, 2]
    store.delete_file(key, "parts", saved.parts[1].filename, confirm=True)
    assert json.loads(path.read_bytes())["next_part"] == 3
    resumed = record(field, THIRD, key)
    assert [part.index for part in resumed.parts] == [1, 3]
    restored = store.load(key)
    assert restored.next_part == 3
    assert restored.next_index() == 4


@pytest.mark.parametrize("change", ["byte", "row"])
def test_offer_rejects_a_changed_part_after_stop(field, queue, change):
    store = field.service("drive_store")
    first = record(field, FIRST)
    batch = service._DriveUploads(queue, service.Front(store, None, ""), first)
    saved = record(field, SECOND, first.id)
    path = store.session_dir(first.id) / saved.parts[-1].filename
    data = path.read_bytes()
    changed = data.replace(SECOND.encode(), THIRD.encode(), 1) if change == "byte" else data + data
    assert changed != data
    path.write_bytes(changed)
    result = batch.offer(saved, 0)
    assert queue.offered == []
    assert result.warnings[-1].text == "Drive saved. Upload preparation failed."


@pytest.mark.xfail(strict=True, reason="a removed part's rows stay in the observation stream")
def test_removed_part_leaves_every_export_and_later_files(field):
    store = field.service("drive_store")
    id = record(field, FIRST).id
    saved = record(field, SECOND, id)
    assert [part.rows for part in saved.parts] == [1, 1]

    store.delete_file(id, "parts", saved.parts[0].filename, confirm=True)
    for fmt in ("wigle", "csv", "json", "summary", "kml", "geojson"):
        data = export(Front(store, None, ""), id, fmt)[1].lower()
        assert FIRST.encode() not in data, fmt
        assert SECOND.encode() in data, fmt
    assert store.load(id).counts["rows"] == 1

    result = record(field, THIRD, id)
    assert result.counts["rows"] == 2
    assert [part.rows for part in result.parts] == [1, 1]
    files = dict(service._finished_files(service.Front(store, None, ""), result, 1))
    wigle = [data.lower() for name, data in files.items() if name.endswith(".wigle.csv")]
    assert len(wigle) == 1
    assert THIRD.encode() in wigle[0] and SECOND.encode() not in wigle[0]


def test_drive_state_shows_a_failing_field_subscriber(field):
    def broken(item):
        raise RuntimeError("cannot record")

    field.hub.subscribe("status", broken)
    field.hub.publish("status", {})
    (failure,) = field.drive.state()["subscriber_errors"]
    assert failure["channel"] == "status" and failure["count"] == 1
    assert failure["error_type"] == "RuntimeError" and "cannot record" not in str(failure)


def test_quarantine_review_says_the_part_rows_stay(tmp_path):
    from hashlib import sha256

    store = SessionStore(tmp_path)
    session = store.create("live", "Drive")
    data = b'{"kind":"wifi"}\n'
    part = DrivePart(1, "part-00001.jsonl", FileKind.CC_JSON, 1, len(data),
                     sha256(data).hexdigest(), "complete", 10)
    folder = store.session_dir(session.id)
    (folder / part.filename).write_bytes(data)
    session = replace(session, state="stopped", parts=(part,))
    store.save(session)
    (log,) = care._logs(session)
    review, _ = care._log_change(store, care.Choice(care.HOLD, session, log), folder)
    assert ("Its rows stay in this drive's records and in every export. Deleting the whole drive "
            "removes them.") in review["notice"]
