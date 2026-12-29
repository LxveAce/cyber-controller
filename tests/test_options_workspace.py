from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.core.drive.service import DriveService
from src.core.drive.store import SessionStore
from src.core.field.hub import FieldHub
from src.ui.web import drive_api
from src.ui.web.workspace.kit.routes import ROOT, module_bundles


def test_drive_inputs_discovers_the_recording_review():
    pane = "pages/capture/drive-inputs"
    [(module, _)] = module_bundles(ROOT, {pane + ".json"})
    assert module["page"] == "drive"
    assert pane + "/options.js" in module["extensions"]
    assert {"name": "options", "title": "Recording review"} in module["panels"]


@pytest.fixture
def workspace(tmp_path):
    settings = {
        "drive": {"ignore": ["Original"], "row_policy": "representative"},
        "scanners": {"country": "US", "nodes": ["private"]},
    }
    services = {"drive_store": SessionStore(tmp_path)}
    for name in ("alert_watch", "scanners", "aircraft", "hostradio"):
        services[name] = SimpleNamespace(
            status=lambda: {"ok": True}, start=Mock(return_value={"ok": True}),
            stop=Mock(return_value={"ok": True}),
        )
    radio = services["hostradio"]
    radio.stop_session = lambda run, ble: radio.stop()
    services["lora"] = SimpleNamespace(status=lambda: {"busy": True, "reason": "In use"})
    ctx = SimpleNamespace(
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        load_settings=lambda: settings, patch_settings=Mock(), service=services.get,
        health=lambda: {}, hub=FieldHub(),
    )
    services["drive"] = DriveService(ctx)
    app = Flask(__name__)
    app.testing = True
    drive_api.register(app, ctx)
    yield app.test_client(), ctx
    services["drive"].close()


def test_review_during_recording_keeps_the_original_inputs_and_filter(workspace):
    client, ctx = workspace
    drive = ctx.service("drive")
    session = drive.start({
        "sources": ["scanners", "hostradio"], "scanners": {"country": "GB"},
        "hostradio": {"log_hidden": False}, "ignore": ["Current"], "part_rows": 100,
    })
    before = drive.state()
    draft = {
        "sources": ["aircraft", "lora", "scanners", "hostradio"],
        "drive": {"row_policy": "full", "ignore": ["Next", "Other"], "part_rows": 500},
        "scanners": {"country": "CA"}, "lora": {"country": "US"},
        "hostradio": {"log_hidden": True},
    }
    response = client.post("/api/drive/preflight", json=draft)
    assert response.status_code == 200
    review = response.json
    assert not review["ok"]
    assert review["sources"]["lora"] == {"ok": False, "reason": "In use"}
    assert review["usable"] == ["aircraft", "scanners", "hostradio"]
    assert review["requested"] == draft
    assert review["current"] == {
        "sources": ["scanners", "hostradio"], "scanners": {"country": "GB"},
        "hostradio": {"log_hidden": False},
        "drive": {"row_policy": "representative", "part_rows": 100, "ignore_count": 1},
    }
    assert "private" not in response.text
    assert "Current" not in response.text
    assert drive.state() == before
    assert ctx.load_settings()["drive"]["ignore"] == ["Original"]
    ctx.patch_settings.assert_not_called()
    ctx.service("aircraft").start.assert_not_called()
    ctx.service("scanners").start.assert_called_once()
    drive.stop(session.id, keep=True)
    draft["sources"].remove("lora")
    after = client.post("/api/drive/preflight", json=draft).json
    assert after["ok"] and after["current"] is None
    assert after["usable"] == draft["sources"]
    assert client.get("/api/drive/preflight?sources=aircraft").json["ok"]


def test_global_obstacles_do_not_turn_a_usable_input_into_a_missing_one(workspace):
    client, ctx = workspace
    ctx.health = lambda: {"battery_percent": 3, "charging": False}
    review = client.post("/api/drive/preflight", json={"sources": ["aircraft"]}).json
    assert not review["ok"]
    assert review["usable"] == ["aircraft"]
    assert "Battery" in review["issues"][0]
    assert review["requested"]["scanners"] == {"country": "US"}
    assert review["requested"]["drive"]["ignore"] == ["Original"]
    ctx.service("aircraft").start.assert_not_called()


@pytest.mark.parametrize("change", [
    {"sources": []}, {"sources": ["other"]}, {"drive": {"ignore": ["x" * 65]}},
    {"drive": {"part_rows": False}}, {"gps": {"source": "off"}},
    {"scanners": {"nodes": []}}, {"lora": {"country": "invalid"}},
    {"hostradio": {"log_hidden": "true"}}, {"hostradio": None},
])
def test_review_rejects_invalid_options_without_writing(workspace, change):
    client, ctx = workspace
    response = client.post("/api/drive/preflight", json={"sources": ["aircraft"], **change})
    assert response.status_code == 400
    assert not ctx.service("drive").state()["active"]
    ctx.patch_settings.assert_not_called()
    ctx.service("aircraft").start.assert_not_called()
