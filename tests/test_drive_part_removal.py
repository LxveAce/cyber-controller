from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.core.drive import board_feed, service
from src.core.drive.exports import export
from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.source import FileKind

FIRST, SECOND, THIRD = "10:00:00:00:00:01", "10:00:00:00:00:02", "10:00:00:00:00:03"


@pytest.fixture
def field(tmp_path):
    observers = []
    ingestor = SimpleNamespace(add_event_observer=observers.append,
                               remove_event_observer=observers.remove,
                               parser_for=lambda port: SimpleNamespace(protocol_name=port))
    services = {"drive_store": SessionStore(tmp_path)}
    ctx = SimpleNamespace(
        hub=FieldHub(), ingestor=ingestor, service=services.get, observers=observers,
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
    ctx.drive = service.build(ctx)
    yield ctx
    ctx.drive.close()


def record(field, bssid, id=None):
    if id is None:
        id = field.drive.start({"sources": ["boards"]}).id
    else:
        field.drive.resume(id)
    field.observers[0](SimpleNamespace(event_type="ap_found",
                                       data={"bssid": bssid, "ssid": "net", "rssi": -50}), "board")
    return field.drive.stop(id, keep=True)


@pytest.mark.xfail(strict=True, reason="a removed part's rows stay in the observation stream")
def test_removed_part_leaves_every_export_and_later_files(field):
    store = field.service("drive_store")
    id = record(field, FIRST).id
    saved = record(field, SECOND, id)
    assert [part.rows for part in saved.parts] == [1, 1]

    store.delete_file(id, "parts", saved.parts[0].filename, confirm=True)
    for fmt in ("wigle", "csv", "json", "summary", "kml", "geojson"):
        data = export(store, id, fmt)[1].lower()
        assert FIRST.encode() not in data, fmt
        assert SECOND.encode() in data, fmt
    assert store.load(id).counts["rows"] == 1

    result = record(field, THIRD, id)
    assert result.counts["rows"] == 2
    assert [part.rows for part in result.parts] == [1, 1]
    files = dict(service._finished_files(store, result, 1))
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

    from src.ui.web.workspace.handlers import parity_file_care as care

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
