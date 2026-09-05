"""Valid JSON can be a list or a scalar. Both the CSRF check and the handler need to handle
those bodies.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    # Isolate the access gate to a temp file so a test never locks/rate-limits the real gate.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _client():
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return client


@pytest.mark.parametrize("path", ["/api/command", "/api/flash", "/api/connect", "/api/disconnect"])
def test_nondict_body_with_valid_csrf_is_not_500(path):
    resp = _client().post(path, json=[1, 2], headers={"X-CSRF-Token": "tok"})
    assert resp.status_code != 500, f"{path}: a non-dict body must be coerced, not 500 on .get()"


def test_nondict_body_without_csrf_header_is_403_not_500():
    resp = _client().post("/api/command", json=[1])
    assert resp.status_code == 403, "requires_csrf must reject a non-dict body as 403, not 500"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
