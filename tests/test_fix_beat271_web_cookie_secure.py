"""A proxy can terminate TLS without a local certificate. The cookie override must take
precedence over local detection.
"""
from __future__ import annotations

import base64

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    # Isolate the access gate to a temp file so a test never locks/rate-limits the real gate.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    # Start each test from a known-clean TLS/override state regardless of the ambient environment.
    for var in ("CC_WEB_CERT", "CC_WEB_KEY", "CC_WEB_COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)


def _make_app():
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    return app


def test_cookie_secure_forced_on_by_env_override(monkeypatch):
    monkeypatch.setenv("CC_WEB_COOKIE_SECURE", "1")
    app = _make_app()
    assert app.config["SESSION_COOKIE_SECURE"] is True, (
        "behind a TLS-terminating proxy the override must mark the session cookie Secure"
    )


def test_cookie_secure_emitted_in_set_cookie_header(monkeypatch):
    monkeypatch.setenv("CC_WEB_COOKIE_SECURE", "1")
    client = _make_app().test_client()
    cred = base64.b64encode(b"admin:test-pass-123").decode()
    resp = client.get("/", headers={"Authorization": f"Basic {cred}"})
    set_cookie = "; ".join(resp.headers.getlist("Set-Cookie"))
    assert "session=" in set_cookie, "a successful login must set the session cookie"
    assert "Secure" in set_cookie, "the emitted session cookie must carry Secure under upstream TLS"


def test_cookie_secure_explicit_off_overrides_local_tls(monkeypatch):
    monkeypatch.setenv("CC_WEB_CERT", "/tmp/cc-cert.pem")
    monkeypatch.setenv("CC_WEB_KEY", "/tmp/cc-key.pem")
    monkeypatch.setenv("CC_WEB_COOKIE_SECURE", "0")
    app = _make_app()
    assert app.config["SESSION_COOKIE_SECURE"] is False, (
        "an explicit =0 must win over the local-TLS auto-detect"
    )


def test_cookie_secure_default_local_only_unchanged():
    app = _make_app()
    assert app.config["SESSION_COOKIE_SECURE"] is False


def test_cookie_secure_auto_on_with_local_tls_unchanged(monkeypatch):
    monkeypatch.setenv("CC_WEB_CERT", "/tmp/cc-cert.pem")
    monkeypatch.setenv("CC_WEB_KEY", "/tmp/cc-key.pem")
    app = _make_app()
    assert app.config["SESSION_COOKIE_SECURE"] is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
