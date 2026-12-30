import csv
from io import StringIO
from types import SimpleNamespace

import pytest
from flask import Flask

from src.core.drive import board_feed, service
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.stop_order import StopOrder
from src.ui.web import drive_api
from tests.test_board_road import BoardInput

ROOT = "/api/drive/sessions"
ONE = "02:00:00:00:00:01"
TWO = "02:00:00:00:00:02"


def selection(*ports, **options):
    return dict(sources=["boards"], boards={"ports": list(ports)}, **options)


@pytest.fixture
def field(tmp_path, monkeypatch):
    now = [1700000000]
    clock = SimpleNamespace(time=lambda: now[0])
    monkeypatch.setattr(service, "time", clock)
    ports = ["left", "right"]
    ingestor = BoardInput()
    manager = SimpleNamespace(list_connected=lambda: [SimpleNamespace(port=p) for p in ports])
    fix = Fix(now[0], 1.25, -2.5, None, None, None, None, 3, "3d", 6, "manual", True)
    services = dict(
        position=SimpleNamespace(status=lambda: {"usable": True}, nearest=lambda at: fix),
        drive_store=SessionStore(tmp_path),
        alert_watch=SimpleNamespace(start=lambda session: {"ok": True}, stop=lambda: {"ok": True}),
    )
    ctx = SimpleNamespace(
        hub=FieldHub(), ingestor=ingestor, device_manager=manager, health=lambda: {},
        service=services.get, load_settings=lambda: {}, local_only=True, behind_proxy=False,
        admit=StopOrder().admit,
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
    )
    services["survey"] = Front(services["drive_store"], None, "")
    services["boards"] = board_feed.build(ctx)
    services["drive"] = service.build(ctx)
    app = Flask(__name__)
    app.testing = True
    drive_api.register(app, ctx)
    client = app.test_client()

    def emit(port, address=ONE, signal=-62, *, kind="ap_found", firmware="test", **data):
        row = dict(bssid=address, rssi=signal, ssid="Example", **data)
        ingestor.publish(kind, row, port, wall=now[0], firmware=firmware)

    yield SimpleNamespace(client=client, services=services, ctx=ctx, ports=ports, now=now,
                          emit=emit, ingestor=ingestor,
                          state=lambda: client.get("/api/drive/state").json)
    services["drive"].close()
    assert not ctx.hub.callback_errors


def wigle(client, path):
    response = client.get(path + "/export?format=wigle")
    assert response.status_code == 200
    return list(csv.reader(StringIO(response.text)))[2:]


def test_first_event_can_arrive_before_start_returns(field, monkeypatch):
    source = field.services["boards"]
    start = source.start

    def start_and_emit(session_id, options):
        result = start(session_id, options)
        field.emit("left")
        field.emit("right", TWO)
        return result

    monkeypatch.setattr(source, "start", start_and_emit)
    assert field.client.post(ROOT, json=selection("left")).status_code == 200
    assert field.state()["counts"]["wifi"] == 1
    assert field.state()["boards"][0]["firsts"] == 1


def test_only_selected_board_reaches_hub_counts_and_download(field):
    client = field.client
    seen = []
    field.ctx.hub.subscribe("observation", seen.append)
    assert client.get("/api/drive/state?boards=1").json["board_ports"] == ["left", "right"]
    session = client.post(ROOT, json=selection("right")).json
    path = ROOT + "/" + session["id"]
    assert [ref["id"] for ref in session["sources"]] == ["right"]
    field.emit("left", TWO)
    field.emit("right", firmware="quartermaster-node")
    field.emit("right", firmware="dragon-detector")
    field.emit("right")
    assert [obs.source.id for obs in seen] == ["right"]
    assert field.state()["counts"]["wifi"] == 1
    assert field.state()["boards"][0]["firsts"] == 1
    saved = client.post(path + "/stop", json={"keep": True}).json
    assert not field.ingestor.feed.handlers()
    assert saved["boards"] == client.get(path).json["boards"]
    assert [row[0] for row in wigle(client, path)] == [ONE]
    assert client.post(path + "/resume?boards=1", json={}).status_code == 200
    field.emit("left", TWO)
    field.emit("right")
    assert field.state()["counts"]["wifi"] == 2
    assert field.state()["boards"][0]["firsts"] == 1


def test_shared_position_first_credit_and_strongest_combined_rows(field):
    client = field.client
    session = client.post(ROOT, json=selection("left", "right", part_rows=2, ignore=["Ignored"])).json
    path = ROOT + "/" + session["id"]
    field.emit("left", signal=-80)
    field.emit("right", signal=-41)
    field.emit("right", TWO)
    field.emit("left", kind="ble_found", mac=ONE, name="Beacon")
    field.emit("right", kind="ble_found", mac=TWO, name="Ignored")
    state = field.state()
    assert state["counts"]["placed"] == 4 and state["counts"]["ignored"] == 1
    assert [(row["wifi"], row["ble"], row["firsts"]) for row in state["boards"]] == [
        (1, 1, 2), (2, 0, 1)]
    assert all(row["first_at"] == field.now[0] for row in state["boards"])
    live = client.get("/api/drive/live").json["rows"]
    assert {(row["lat"], row["lon"]) for row in live} == {(1.25, -2.5)}
    saved = client.post(path + "/stop", json={"keep": True}).json
    assert saved["boards"] == state["boards"]
    assert len(saved["parts"]) == 2
    rows = wigle(client, path)
    assert len(rows) == 3
    assert {(row[0], row[-1], row[6]) for row in rows} == {
        (ONE, "WIFI", "-41"), (TWO, "WIFI", "-62"), (ONE, "BLE", "-62")}


def test_missing_board_does_not_mask_silence_or_join_late(field):
    assert "right" in field.client.get("/api/drive/state?boards=1").json["board_ports"]
    field.ports.remove("right")
    session = field.client.post(ROOT, json=selection("left", "right")).json
    field.now[0] += 25
    left, right = field.state()["boards"]
    assert left["started"] and left["stale"] and left["silent_s"] == 25
    assert not right["started"] and not right["stale"] and right["silent_s"] is None
    field.ports.append("right")
    field.emit("right")
    field.emit("left")
    left, right = field.state()["boards"]
    assert not left["stale"] and left["firsts"] == 1 and right["wifi"] == 0
    saved = field.client.post(ROOT + "/" + session["id"] + "/stop", json={"keep": True}).json
    assert saved["boards"] == [left, right]


def test_reopen_interrupted_checkpoint_preserves_first_board_and_combined_export(field, tmp_path):
    client = field.client
    session = client.post(ROOT, json=selection("left", "right")).json
    path = ROOT + "/" + session["id"]
    field.emit("right", signal=-55)
    field.emit("left", signal=-55)
    recorder = DriveRecorder.active(field.services["drive_store"], session["id"])
    recorder.checkpoint()
    assert recorder.session.state == "running"
    recorder._stop.set()
    field.services["drive"].close()
    field.services["drive_store"] = SessionStore(tmp_path)
    field.services["survey"] = Front(field.services["drive_store"], None, "")
    field.services["drive"] = service.build(field.ctx)
    resumed = client.post(path + "/resume?boards=1", json={}).json
    assert resumed["origin"] == "recovered"
    assert resumed["sources"] == session["sources"]
    field.emit("left", signal=-30)
    field.emit("right", TWO)
    saved = client.post(path + "/stop", json={"keep": True}).json
    assert [(r["wifi"], r["firsts"]) for r in saved["boards"]] == [(2, 0), (2, 2)]
    assert [(r[0], r[6]) for r in wigle(client, path)] == [(ONE, "-30"), (TWO, "-62")]


@pytest.mark.parametrize("ports", [[], ["left", "left"], [" "], [None], "left", ["gone"]])
def test_invalid_selection_never_falls_back_to_all(field, ports):
    data = dict(sources=["boards"], boards={"ports": ports})
    assert field.client.post(ROOT, json=data).status_code == 400
    assert not field.ingestor.feed.handlers() and not field.services["drive_store"].list()


def test_named_selection_and_resume_require_local_request(field):
    forwarded = {"Forwarded": "for=example"}
    assert field.client.post(ROOT, json=selection("left"), headers=forwarded).status_code == 403
    session = field.client.post(ROOT, json=selection("left")).json
    path = ROOT + "/" + session["id"]
    field.client.post(path + "/stop", json={"keep": True})
    assert field.client.post(path + "/resume", json={}, headers=forwarded).status_code == 403
    assert field.client.post(path + "/resume?boards=1", json={}, headers=forwarded).status_code == 403
    assert not field.ingestor.feed.handlers()


@pytest.mark.parametrize("headers", [{"Forwarded": "for=example"}, {"Host": "relay.example"}])
def test_local_board_requests_refused_before_service_lookup(field, monkeypatch, headers):
    def unexpected(name):
        pytest.fail(f"Requested {name} before checking locality")

    monkeypatch.setattr(field.ctx, "service", unexpected)
    state = field.client.get("/api/drive/state?boards=1", headers=headers)
    resume = field.client.post(ROOT + "/sample/resume?boards=1", json={}, headers=headers)
    for response in (state, resume):
        assert response.status_code == 403 and response.json["error"] == "not_here"


def test_general_state_and_unnamed_resume_remain_available_on_network(field):
    field.ctx.local_only = False
    state = field.state()
    assert not state["can_select_boards"] and "board_ports" not in state
    assert field.client.get("/api/drive/state?boards=1").status_code == 403
    session = field.client.post(ROOT, json={"sources": ["boards"]}).json
    path = ROOT + "/" + session["id"]
    assert field.client.post(path + "/stop", json={"keep": True}).status_code == 200
    assert field.client.post(path + "/resume", json={}).status_code == 200


def test_unavailable_resume_leaves_saved_results_intact(field):
    session = field.client.post(ROOT, json=selection("left")).json
    field.emit("left")
    path = ROOT + "/" + session["id"]
    saved = field.client.post(path + "/stop", json={"keep": True}).json
    field.ports.remove("left")
    response = field.client.post(path + "/resume?boards=1", json={})
    assert response.status_code == 400 and "Start failed" in response.json["error"]
    assert field.client.get(path).json["boards"] == saved["boards"]
    assert not field.ingestor.feed.handlers()
