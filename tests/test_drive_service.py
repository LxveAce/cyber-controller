from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.drive import board_feed, service
from src.core.drive.store import SessionStore
from src.core.field.aircraft import Aircraft
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.mesh import MeshPeer
from src.core.field.source import SourceRef
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import UploadQueue


@pytest.fixture
def field(tmp_path):
    observers = []
    ingestor = SimpleNamespace(add_event_observer=observers.append,
                               remove_event_observer=observers.remove,
                               parser_for=lambda port: SimpleNamespace(protocol_name=port))
    services = {"drive_store": SessionStore(tmp_path)}
    calls = []
    ctx = SimpleNamespace(
        hub=FieldHub(), ingestor=ingestor, service=services.get, observers=observers,
        calls=calls, services=services, health=lambda: {"disk_free_bytes": 32 * 1024**2},
        load_settings=lambda: {"drive": {"row_policy": "full"},
                               "scanners": {"country": "GB", "nodes": ["private"]}},
    )
    services["boards"] = board_feed.build(ctx)
    for name in ("hostradio", "aircraft", "alert_watch"):
        services[name] = SimpleNamespace(
            status=lambda: {"ok": True, "running": False},
            start=lambda *args, key=name: calls.append((key, *args)) or {"ok": True},
            stop=lambda key=name: calls.append((key, "stop")) or {"ok": True},
        )
    ctx.drive = service.build(ctx)
    yield ctx
    ctx.drive.close()


def test_preflight_refuses_before_creating_a_session(field):
    drive = field.drive
    assert drive.preferences()["scanners"] == {"country": "GB"}
    assert "scanners" in drive.preflight({"sources": ["scanners"]})["reason"]
    assert not drive.preflight({"sources": []})["ok"]
    field.services["recon"] = SimpleNamespace(state=lambda: {"running": True})
    with pytest.raises(ValueError, match="Recon"):
        drive.start({"sources": ["boards"]})
    field.services["recon"] = None
    field.health = lambda: {"disk_free_bytes": 32 * 1024**2 - 1}
    with pytest.raises(ValueError, match="32 MiB"):
        drive.start({"sources": ["boards"]})
    assert not field.observers and not field.service("drive_store").list()


def test_start_once_and_stop_in_reverse_order(field):
    drive = field.drive
    session = drive.start({"sources": ["hostradio", "aircraft"], "aircraft": {"source": "auto"}})
    assert drive.start({}).id == session.id
    assert drive.state()["state"] == "waiting"
    drive.cancel_all()
    drive.close()
    assert field.calls == [
        ("hostradio", session.id, {}), ("aircraft", session.id, {"source": "auto"}),
        ("alert_watch", session.id), ("alert_watch", "stop"), ("aircraft", "stop"),
        ("hostradio", "stop"),
    ]
    assert field.service("drive_store").load(session.id).state == "stopped"


def test_failed_start_releases_acquired_inputs(field):
    field.service("aircraft").start = lambda *args: {"ok": False, "reason": "receiver busy"}
    with pytest.raises(ValueError, match="receiver busy"):
        field.drive.start({"sources": ["boards", "hostradio", "aircraft"]})
    assert not field.observers and field.calls[-1] == ("hostradio", "stop")
    assert not field.drive.state()["active"]
    assert not field.service("drive_store").open_incomplete()


def test_resume_recovers_interrupted_drive_with_its_original_inputs(field):
    store = field.service("drive_store")
    session = store.create("live", "Interrupted")
    ref = SourceRef("host_ble", "hostradio", "", None, False)
    store.save(replace(session, sources=(ref,), state="running"))
    resumed = field.drive.resume(session.id)
    assert resumed.origin == "recovered" and resumed.warnings
    assert field.calls[0] == ("hostradio", session.id, {"wifi": False, "ble": True, "deep_scan": False})


def test_boards_record_once_across_resume(field):
    drive = field.drive
    seen = []
    field.hub.subscribe("observation", seen.append)
    session = drive.start({"sources": ["boards"], "row_policy": "representative"})
    field.service("boards").start(session.id, {})
    observe, = field.observers
    mac = "02:00:00:00:00:ab"
    event = SimpleNamespace(event_type="ap_found", data={"bssid": mac, "ssid": "test"})
    observe(event, "board")
    observe(event, "dragon-detector")
    observe(SimpleNamespace(event_type="ap_found", data=dict(event.data, qm=False)), "board")
    node = replace(seen[0], source=SourceRef("qm_node", "node", "", None, False))
    field.hub.publish("observation", node)
    rows = drive.live(0, 10)["rows"]
    assert [row["source"]["family"] for row in rows] == ["board", "qm_node"]
    assert rows[0]["address"] == mac.upper() and rows[0]["session_id"] == session.id
    saved = drive.stop(session.id, keep=True)
    assert not field.observers and saved.parts[0].rows == 2

    resumed = drive.resume(saved.id)
    assert resumed.row_policy == "representative"
    observe(event, "board")
    for kind, data in (("client_found", {"client_mac": mac}), ("ble_found", {"addr": mac}),
                       ("ble_observation", {"address": mac, "label": "tag"}),
                       ("ble_observation", {"label": "no address", "addressable": False}),
                       ("ble_observation", {"label": "another tag"}),
                       ("ble_observation", {"label": ""})):
        field.observers[0](SimpleNamespace(event_type=kind, data=data), "board")
    assert field.service("boards").status()["dropped"] == 1
    page = drive.live(0, 2)
    assert [row["kind"] for row in page["rows"]] == ["wifi", "ble"]
    tag, first, second = drive.live(page["next_cursor"], 3)["rows"]
    assert tag["name"] == "tag" and tag["key"] == mac.upper()
    assert first["address"] is None and first["label"] == "no address"
    assert first["key"] == seen[-2].key != second["key"]
    result = drive.stop(saved.id, keep=True)
    assert result.counts["rows"] == 7 and len(result.parts) == 2
    assert not field.hub.callback_errors


def test_discard_requires_matching_drive_and_explicit_confirmation(field, monkeypatch):
    drive = field.drive
    session = drive.start({"sources": ["boards"]})
    remove = Mock()
    monkeypatch.setattr(field.service("drive_store"), "delete", remove)
    with pytest.raises(ValueError):
        drive.stop("another", keep=False, confirm_discard=True)
    with pytest.raises(ValueError, match="Confirm"):
        drive.stop(session.id, keep=False, confirm_discard="true")
    assert field.observers
    remove.assert_not_called()
    assert drive.stop(session.id, keep=False, confirm_discard=True).state == "discarded"
    remove.assert_called_once_with(session.id, confirm=True)


def test_finished_exports_and_remote_outcomes_survive_resume(field, tmp_path, monkeypatch):
    sent = {}

    def send(file, progress):
        sent[file.kind] = file.path.read_bytes()
        return {"state": "done"}

    provider = SimpleNamespace(send=send, eligible=lambda file: {
        "eligible": file.kind in ("wigle", "aircraft_gz", "mesh_gz"),
    })
    ledger = Ledger(tmp_path / "ledger.json")
    queue = UploadQueue(ledger, {"uploads": {"auto_upload": True}}, None, {"local": provider})
    field.services["uploads"] = queue
    field.services["position"] = SimpleNamespace(
        nearest=lambda when: Fix(when, 1, 2, None, None, None, None, None, "3d", 4, "manual", True),
        status=lambda: {"usable": True},
    )
    session = field.drive.start({"sources": ["boards"]})
    observe, = field.observers
    observe(SimpleNamespace(event_type="ble_observation", data={"label": "private", "rssi": -60}), "board")
    observe(SimpleNamespace(event_type="ap_found", data={"bssid": "02:00:00:00:00:AB", "rssi": -50}), "board")
    times = dict(first_seen=session.started_at, last_seen=session.started_at)
    field.hub.publish("aircraft", Aircraft.from_json(dict(
        **times, icao="ABCDEF", callsign="", category="", messages=1, position_valid=False, source="external",
    )))
    field.hub.publish("mesh_node", MeshPeer.from_json(dict(
        **times, network="meshtastic", node_id="01234567", public_key="", name="", short_name="",
        role="", heard=1, origin="air", via_mqtt=False,
    )))
    saved = field.drive.stop(session.id, keep=True)
    assert saved.state == "stopped" and queue.wait_idle(5)
    assert set(sent) == {"wigle", "aircraft_gz", "mesh_gz"}
    assert b"02:00:00:00:00:ab" in sent["wigle"] and b"private" not in sent["wigle"]
    assert all(key.startswith(session.id + "/") for key in ledger.entries())
    assert field.drive.state()["uploads"]["queued"] == 3
    field.drive.resume(session.id)
    files = field.drive.state()["uploads"]["files"]
    assert sum(row["services"]["local"] == "done" for row in files) == 3
    monkeypatch.setattr(field.service("drive_store"), "delete", Mock())
    result = field.drive.stop(session.id, keep=False, confirm_discard=True)
    assert any("accepted uploads" in w.text for w in result.warnings)
    assert len(ledger.entries()) == 3
    queue.close()


def test_manual_mode_and_cancellation_do_not_prepare_uploads(field, tmp_path):
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), {}, None, {})
    field.services["uploads"] = queue
    session = field.drive.start({"sources": ["boards"]})
    field.drive.stop(session.id, keep=True)
    assert field.drive.state()["uploads"]["mode"] == "manual"
    field.drive.resume(session.id)
    field.drive.cancel_all()
    assert "mode" not in field.drive.state()["uploads"]
    queue.close()
