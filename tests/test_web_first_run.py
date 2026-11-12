"""The authorized-use notice is due once per profile and is acknowledged through the workspace."""
from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import safety
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(app_settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", settings_file)
    return settings_file


def _client(authed=True):
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    if authed:
        with client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
    return client


def _acknowledge(client):
    return client.post("/api/first-run", json={}, headers={"X-CSRF-Token": "tok"})


def test_the_notice_is_due_on_a_fresh_profile_and_carries_the_legal_text():
    body = _client().get("/api/first-run").get_json()
    assert body == {"due": True, "text": safety.legal_disclaimer_text()}


def test_acknowledging_stores_the_setting_and_the_notice_is_no_longer_due(_isolate):
    client = _client()
    response = _acknowledge(client)
    assert response.status_code == 200 and response.get_json() == {"due": False}
    assert client.get("/api/first-run").get_json()["due"] is False
    assert json.loads(_isolate.read_text(encoding="utf-8"))["_disclaimer_ack"] is True
    # A later runtime reads the same store, so the notice is shown once per profile.
    assert _client().get("/api/first-run").get_json()["due"] is False


def test_acknowledging_changes_no_other_setting(_isolate):
    app_settings.save_settings({"serial": {"default_baud": 9600},
                                "uploads": {"wigle_token": "keep-me"}})
    before = app_settings.load_settings()
    assert _acknowledge(_client()).status_code == 200
    after = app_settings.load_settings()
    assert after.pop("_disclaimer_ack") is True and before.pop("_disclaimer_ack") is False
    assert after == before


def test_resetting_settings_does_not_bring_the_notice_back():
    client = _client()
    assert _acknowledge(client).status_code == 200
    reset = client.post("/api/settings", json={"reset": True}, headers={"X-CSRF-Token": "tok"})
    assert reset.status_code == 200
    assert client.get("/api/first-run").get_json()["due"] is False


def test_resetting_settings_does_not_acknowledge_for_the_user():
    client = _client()
    assert client.post("/api/settings", json={"reset": True},
                       headers={"X-CSRF-Token": "tok"}).status_code == 200
    assert client.get("/api/first-run").get_json()["due"] is True


def test_first_run_routes_need_a_session_and_a_csrf_token(_isolate):
    assert _client(authed=False).get("/api/first-run").status_code == 401
    assert _client(authed=False).post("/api/first-run", json={}).status_code == 401
    assert _client().post("/api/first-run", json={}).status_code == 403
    assert not _isolate.exists()


def test_the_workspace_page_carries_a_labelled_and_described_dialog():
    body = _client().get("/reform").get_data(as_text=True)
    dialog = re.search(r'<div id="first-run"[^>]*>', body)
    assert dialog, "first-run dialog markup is missing"
    tag = dialog.group(0)
    assert 'role="dialog"' in tag and 'aria-modal="true"' in tag
    assert " hidden" in tag, "the dialog is closed until the server says the notice is due"
    label = re.search(r'aria-labelledby="([^"]+)"', tag).group(1)
    description = re.search(r'aria-describedby="([^"]+)"', tag).group(1)
    assert re.search(rf'<h2 id="{label}">[^<]+</h2>', body)
    assert f'id="{description}"' in body
    assert re.search(r'<button type="button"[^>]*id="first-run-accept"[^>]*>Accept</button>', body)
