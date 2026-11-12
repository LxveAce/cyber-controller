"""The workspace is the one interface, so the root URL sends a signed-in browser to it.

The older pages stay reachable by their own URLs. No server binds and no device is touched.
"""
from __future__ import annotations

import base64

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    built, _socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    yield built
    built.extensions["cc_begin_close"]()
    built.extensions["cc_finish_close"]()


def signed_in(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = new_csrf_token()
    return client


def test_root_sends_a_signed_in_browser_to_the_workspace(app):
    response = signed_in(app).get("/")
    assert response.status_code == 302
    assert response.headers["Location"] == "/reform"


def test_root_signs_in_with_the_password_and_then_redirects(app):
    credential = base64.b64encode(b"admin:test-pass-123").decode()
    client = app.test_client()
    response = client.get("/", headers={"Authorization": f"Basic {credential}"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/reform"
    assert client.get("/reform").status_code == 200, "the new session opens the workspace"


def test_root_still_asks_for_a_password_without_a_session(app):
    response = app.test_client().get("/")
    assert response.status_code == 401
    assert "Location" not in response.headers


@pytest.mark.parametrize("path", ["/devices", "/flash", "/targets", "/nodes", "/remote"])
def test_older_pages_stay_reachable_by_url(app, path):
    assert signed_in(app).get(path).status_code == 200
