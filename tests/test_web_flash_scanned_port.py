"""The hot-plug monitor can know about a device present at startup without adding it to the
registry. The route must accept ports from the live scan that populates the Flash page."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _client(dm):
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return client


def _post_flash(client, port, profile_id):
    return client.post(
        "/api/flash",
        json={"port": port, "profile_id": profile_id, "_csrf": "tok"},
        headers={"X-CSRF-Token": "tok"},
    )


def test_flash_accepts_startup_present_scanned_port(monkeypatch):
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM5", name="ESP32-Marauder")])
    assert dm.list_devices() == []

    resp = _post_flash(_client(dm), "COM5", "no-such-profile-xyz")
    # The port passes the registry gate now, so the request proceeds to the profile check and 404s on the
    # unknown profile. BEFORE the fix this returned 400 'Unknown/unregistered port: COM5'.
    assert resp.status_code == 404
    assert "Unknown profile" in resp.get_json()["error"]


def test_flash_still_rejects_absent_port(monkeypatch):
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM5", name="ESP32-Marauder")])

    resp = _post_flash(_client(dm), "COM9", "no-such-profile-xyz")
    assert resp.status_code == 400
    assert "Unknown/unregistered port" in resp.get_json()["error"]
