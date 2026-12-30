import gzip
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from flask import Flask

from src.core.drive import service, store
from src.core.drive.front import Front
from src.core.field.aircraft import Aircraft
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.mesh import MeshPeer
from src.core.field.observation import Observation
from src.core.stop_order import StopOrder
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import UploadQueue
from src.ui.web import drive_api, gate_api


@pytest.fixture
def drive(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DRIVE_DIR", str(tmp_path))
    settings = {"gps": {"gpsd_host": "127.0.0.1"}}

    def patch(changes):
        for section, fields in changes.items():
            settings.setdefault(section, {}).update(fields)
        return settings

    def source():
        return SimpleNamespace(status=lambda: {"ok": True}, start=lambda *args: {"ok": True},
                               stop=lambda: {"ok": True})

    position = SimpleNamespace(
        status=lambda: {"usable": True},
        nearest=lambda at: Fix(at, 1.5, 2.5, None, None, None, None, 3, "3d", 5, "manual", True),
        set_source=Mock(),
    )
    services = dict(boards=source(), alert_watch=source(), position=position)
    ctx = SimpleNamespace(
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        local_only=False, behind_proxy=False, health=lambda: {}, app_version="test",
        admit=StopOrder().admit,
        load_settings=lambda: settings, patch_settings=patch, hub=FieldHub(), service=services.get,
    )
    services["drive_store"] = store.build(ctx)
    services["survey"] = Front(services["drive_store"], None, "")
    services["drive_store"].delete = Mock()
    services["drive"] = service.build(ctx)
    app = Flask(__name__)
    app.testing = True
    drive_api.register(app, ctx)
    yield app.test_client(), ctx, services
    services["drive"].close()


def _record(client, hub):
    response = client.post("/api/drive/sessions", json={"sources": ["boards"]})
    assert response.status_code == 200
    now = time()
    hub.publish("observation", Observation.from_json(dict(
        kind="wifi", address="02:00:00:00:00:01", address_type="", name="Sample", auth="WPA2",
        channel=1, frequency_mhz=2412, band="2.4", rssi=-50, rssi_estimated=False, rcois="",
        heard_at=now, received_at=now,
        source=dict(family="board", id="boards", via="", air=False),
    )))
    return "/api/drive/sessions/" + response.json["id"]


@pytest.fixture
def uploads(tmp_path):
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), {}, None, {})
    yield queue
    queue.close()


def test_record_live_resume_and_browse(uploads, drive, monkeypatch):
    client, ctx, services = drive
    assert client.get("/api/drive/preflight?sources=boards").json["ok"]
    url = _record(client, ctx.hub)
    page = client.get("/api/drive/live?limit=1").json
    assert page["rows"][0]["name"] == "Sample"
    assert page["rows"][0]["lat"] == 1.5
    assert not client.get("/api/drive/live", query_string={"cursor": page["next_cursor"]}).json["rows"]
    assert client.post(url + "/stop", json={"keep": False}).status_code == 400
    assert client.delete(url, json={"confirm": True}).status_code == 409
    assert client.get(url + "/export?format=csv").status_code == 409
    assert client.get("/api/drive/state").json["active"]
    saved = client.post(url + "/stop", json={"keep": True}).json
    assert saved["state"] == "stopped"
    assert client.delete(url, json={"confirm": "false"}).status_code == 400
    services["drive_store"].delete.assert_not_called()
    assert client.get("/api/drive/sessions?limit=1").json["rows"][0]["id"] == saved["id"]
    assert client.get(url).json["outcomes"] == "uploads not available"
    part = saved["parts"][0]
    known = {}
    uploads.outcomes = lambda sha256: known.get(sha256, {})
    services["uploads"] = uploads
    assert client.get(url).json["outcomes"][part["filename"]] == {}
    known[part["sha256"]] = {"wigle": {"state": "done"}}
    row = client.get("/api/drive/sessions").json["rows"][0]
    assert row["outcomes"][part["filename"]] == known[part["sha256"]]
    assert client.get(url + "/report").json["state"] == "ok"
    comparison = client.get("/api/drive/compare", query_string={"a": saved["id"], "b": saved["id"]})
    assert comparison.json["bands"][0]["shared"] == 1
    assert client.post(url + "/resume", json={}).json["id"] == saved["id"]
    assert client.post(url + "/stop", json={"keep": True}).json["state"] == "stopped"
    assert client.get("/api/drive/state").json["uploads"] == {
        "session_id": saved["id"], "files": [], "queued": 0, "skipped": [],
        "said": "Saved on this computer. Nothing was queued."}
    assert client.post(url + "/resume", json={}).json["id"] == saved["id"]
    # Only a stop that may upload asks the queue, which then names its mode.
    ctx.local_only, ctx.vault = True, lambda: None
    monkeypatch.setattr(gate_api, "allows_operator", lambda vault: True)
    assert client.post(url + "/stop", json={"keep": True}).json["state"] == "stopped"
    assert client.get("/api/drive/state").json["uploads"]["mode"] == uploads.state()["mode"] == "manual"
    assert client.delete(url, json={"confirm": True}).status_code == 200
    services["drive_store"].delete.assert_called_once_with(saved["id"], confirm=True)


def _unreadable(vault):
    raise OSError("gate read failed")


@pytest.mark.parametrize("on, local, gate, sent", [
    (True, True, lambda vault: True, True),
    (False, True, lambda vault: True, False),
    (True, False, lambda vault: True, False),
    (True, True, lambda vault: False, False),
    (True, True, _unreadable, False),
], ids=["an operator", "the switch is off", "open to the network", "gate locked",
        "gate not readable"])
def test_a_stop_always_ends_the_drive_and_only_an_operators_uploads(
        drive, tmp_path, monkeypatch, on, local, gate, sent):
    client, ctx, services = drive
    ctx.local_only, ctx.vault = local, lambda: None
    ctx.load_settings()["uploads"] = {"auto_upload": on}
    monkeypatch.setattr(gate_api, "allows_operator", gate)
    provider = Mock(spec=["describe", "eligible", "send"])
    provider.describe.return_value = {"label": "WiGLE", "configured": True}
    provider.eligible.return_value = {"eligible": True, "reason": ""}
    provider.send.return_value = {"ok": False, "state": "rejected", "detail": ""}
    queue = services["uploads"] = UploadQueue(
        Ledger(tmp_path / "ledger.json"), ctx.load_settings, None, {"wigle": provider})
    try:
        reply = client.post(_record(client, ctx.hub) + "/stop", json={"keep": True})
        assert reply.status_code == 200 and reply.json["state"] == "stopped"
        assert queue.wait_idle(10) and not services["drive"].state()["active"]
        assert provider.send.called is sent
    finally:
        queue.close()


def test_download_session_and_companions(drive):
    client, ctx, _ = drive
    now = time()
    url = _record(client, ctx.hub)
    ctx.hub.publish("aircraft", Aircraft.from_json(dict(
        icao="ABC123", callsign="Test", category="", first_seen=now, last_seen=now,
        messages=1, position_valid=False, source="import",
    )))
    ctx.hub.publish("mesh_node", MeshPeer.from_json(dict(
        network="meshtastic", node_id="abcdef12", public_key="", name="Peer", short_name="",
        role="", first_seen=now, last_seen=now, heard=1, origin="import", via_mqtt=False,
    )))
    assert client.post(url + "/stop", json={"keep": True}).json["state"] == "stopped"
    for fmt in ("wigle", "summary", "csv", "geojson", "kml", "gpx", "json", "aircraft", "mesh"):
        response = client.get(url + "/export", query_string={"format": fmt})
        assert response.status_code == 200, fmt
        assert response.headers["Content-Disposition"].startswith("attachment")
        assert response.cache_control.no_store
        if fmt in ("aircraft", "mesh"):
            marker = b"abc123" if fmt == "aircraft" else b"abcdef12"
            with ZipFile(BytesIO(response.data)) as archive:
                csv, snapshot = sorted(archive.namelist())
                assert csv.endswith(f".{fmt}.csv") and marker in archive.read(csv)
                assert snapshot.endswith(f".{fmt}.json.gz") and marker in gzip.decompress(archive.read(snapshot))
        else:
            assert (b"<trkpt" if fmt == "gpx" else b"Sample") in response.data, fmt


def test_hardware_includes_missing_sources(drive):
    client, _, services = drive
    services["listen"] = SimpleNamespace(status=lambda session_id: {})
    services["receiver_owner"] = SimpleNamespace()
    job = SimpleNamespace(receiver_id="test", decoder="readsb", state="running")
    services["sdr"] = SimpleNamespace(jobs=lambda: [job])
    cards = client.get("/api/drive/hardware").json
    assert cards["boards"]["ok"]
    assert cards["sdr"]["jobs"] == [vars(job)]
    assert cards["lora"] == cards["listen"] == cards["receiver_owner"] == "not available"


def test_named_receiver_requires_a_local_request(drive):
    client, _, _ = drive
    data = {"sources": ["aircraft"], "aircraft": {"receiver_id": "test"}}
    assert client.post("/api/drive/sessions", json=data).status_code == 403


def test_lan_gpsd_changes_require_a_direct_local_request(drive):
    client, ctx, services = drive
    url = "/api/drive/prefs"
    prefs = {"gps": {"source": "gpsd", "gpsd_host": "192.168.1.2"}}
    assert client.post(url, json=prefs, environ_overrides={"REMOTE_ADDR": "192.168.1.3"}).status_code == 403
    assert client.post(url, json=prefs, headers={"Forwarded": "for=192.168.1.3"}).status_code == 403
    assert client.get(url).json["gps"] == {"gpsd_host": "127.0.0.1"}
    services["position"].set_source.assert_not_called()
    assert client.post(url, json=prefs).status_code == 200
    assert ctx.load_settings()["gps"] == prefs["gps"]
    services["position"].set_source.assert_called_once_with("gpsd")


def test_start_in_progress_is_not_a_saved_drive(drive):
    client, _, services = drive
    entered, release = Event(), Event()
    ids = []

    def wait(key, options):
        ids.append(key)
        entered.set()
        assert release.wait(10)
        return {"ok": False}

    services["boards"].start = wait
    url = "/api/drive/sessions"
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.application.test_client().post, url, json={"sources": ["boards"]})
        try:
            assert entered.wait(5)
            assert client.get(url).json["rows"] == []
            assert client.get(url + "/" + ids[0]).status_code == 404
        finally:
            release.set()
        assert pending.result(5).status_code == 400


@pytest.mark.parametrize(("status", "message"), [
    (400, "Drive could not start. A recording was kept. Check saved drives."),
    (503, "Drive could not start. Recording or input status is uncertain. "
          "Check saved drives and inputs before retrying."),
])
def test_refused_drive_reports_what_was_kept(drive, monkeypatch, status, message):
    client, ctx, services = drive
    watch = services["alert_watch"]
    source = services["boards"]
    stop = source.stop

    def close():
        stop()
        return {"lost": 1, "ok": status != 503}

    monkeypatch.setattr(source, "stop", close)
    monkeypatch.setattr(watch, "start", lambda *_: {"ok": False, "reason": "private refusal"})
    reply = client.post("/api/drive/sessions", json={"sources": ["boards"]})
    assert reply.status_code == status, reply.json
    assert reply.json["error"] == message
    assert "private refusal" not in reply.get_data(as_text=True)
