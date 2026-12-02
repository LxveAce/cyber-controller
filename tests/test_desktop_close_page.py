"""The rendered desktop page carries one close notice and two choices."""

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app


def test_desktop_page_has_one_notice_with_exact_choices(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "test-user")
    monkeypatch.setenv("CC_WEB_PASS", "test-password")
    bus = EventBus()
    app, _socketio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                                desktop_token="synthetic-token")
    try:
        client = app.test_client()
        assert client.get("/desktop-auth?token=synthetic-token").status_code == 302
        page = client.get("/reform").get_data(as_text=True)
        assert page.count('id="desktop-close-notice"') == 1
        assert page.count('id="desktop-close-keep"') == 1
        assert page.count('id="desktop-close-when-safe"') == 1
        assert page.count('id="desktop-close-end-now"') == 1
        assert page.count('id="desktop-close-confirm-end"') == 1
        assert "Keep the app open" in page
        assert "Close when this work is safe to leave" in page
        assert "End this work and close now" in page
        assert "desktop_close_notice.js" in page
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_browser_mode_cannot_start_a_desktop_close(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "test-user")
    monkeypatch.setenv("CC_WEB_PASS", "test-password")
    bus = EventBus()
    app, _socketio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = new_csrf_token()
            csrf = session["csrf"]
        page = client.get("/reform").get_data(as_text=True)
        assert 'id="desktop-close-notice"' not in page
        response = client.post("/api/desktop-close/when-safe", json={},
                               headers={"X-CSRF-Token": csrf})
        assert response.status_code == 404
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
