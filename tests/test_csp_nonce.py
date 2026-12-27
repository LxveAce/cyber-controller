"""Each request needs a fresh CSP nonce on every inline script. The policy must disallow
unsafe-inline.
"""
from __future__ import annotations

import base64
import re


def _make_client(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path))

    # Defer app imports until the paths are isolated.
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.web.app import create_app

    dm = DeviceManager()
    fe = FlashEngine()
    bus = EventBus()
    pool = TargetPool(bus)
    app, _sio = create_app(dm, fe, bus, pool)
    app.config.update(TESTING=True)
    return app.test_client()


def _script_src(csp: str) -> str:
    for part in csp.split(";"):
        part = part.strip()
        if part.startswith("script-src"):
            return part
    return ""


def test_csp_script_src_uses_nonce_not_unsafe_inline(monkeypatch, tmp_path):
    client = _make_client(monkeypatch, tmp_path)
    # after_request attaches the CSP even on the 401 (no-auth) path.
    resp = client.get("/")
    ss = _script_src(resp.headers.get("Content-Security-Policy", ""))
    assert "'nonce-" in ss
    assert "'unsafe-inline'" not in ss


def test_csp_nonce_is_per_request(monkeypatch, tmp_path):
    client = _make_client(monkeypatch, tmp_path)
    a = _script_src(client.get("/").headers["Content-Security-Policy"])
    b = _script_src(client.get("/").headers["Content-Security-Policy"])
    assert a and b and a != b


def test_rendered_scripts_carry_the_matching_nonce(monkeypatch, tmp_path):
    client = _make_client(monkeypatch, tmp_path)
    auth = base64.b64encode(b"admin:test-pass-123").decode()
    resp = client.get("/reform", headers={"Authorization": "Basic " + auth})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    m = re.search(r"'nonce-([A-Za-z0-9_-]+)'", resp.headers["Content-Security-Policy"])
    assert m, "CSP header should carry a nonce"
    nonce = m.group(1)
    scripts = re.findall(r"<script\b[^>]*>", html)
    assert scripts, "the workspace should render at least one <script>"
    for tag in scripts:
        assert f'nonce="{nonce}"' in tag, f"un-nonced script tag would be blocked: {tag}"


def test_a_form_on_the_workspace_posts_only_to_the_app(monkeypatch, tmp_path):
    client = _make_client(monkeypatch, tmp_path)
    auth = base64.b64encode(b"admin:test-pass-123").decode()
    resp = client.get("/reform", headers={"Authorization": "Basic " + auth})
    assert resp.status_code == 200
    csp = resp.headers["Content-Security-Policy"]
    directives = {part.strip().split(" ", 1)[0]: part.strip() for part in csp.split(";")}
    nonce = re.search(r"'nonce-([A-Za-z0-9_-]+)'", csp).group(1)
    assert directives == {
        "default-src": "default-src 'self'",
        "script-src": f"script-src 'self' 'nonce-{nonce}'",
        "style-src": "style-src 'self' 'unsafe-inline'",
        "connect-src": "connect-src 'self' ws: wss:",
        "img-src": "img-src 'self' data:",
        "object-src": "object-src 'none'",
        "base-uri": "base-uri 'none'",
        "frame-ancestors": "frame-ancestors 'none'",
        "form-action": "form-action 'self'",
    }
