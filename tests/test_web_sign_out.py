"""A person signs a browser out: every copy of its sign-in ends, and the work goes on."""

import base64

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import web_lockout
from src.ui.web import app as webapp
from src.ui.web import gate_api
from tests.support.gate_home import GateHome

PASSWORD = "test-pass-123"
WINDOW = "This window signed in without a password. Close the app to end it."


@pytest.fixture
def web(tmp_path, monkeypatch, data_root):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASSWORD)
    monkeypatch.delenv("CC_WEB_HOST_SHELL", raising=False)
    GateHome.make(tmp_path, monkeypatch)
    bus, audited = EventBus(), []

    class Audit:
        def record(self, action, details=None):
            audited.append((action, details))

        def record_repeat(self, action, details=None, *, source):
            audited.append((action, details))

    app, sockets = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), audit=Audit(),
                                     host_shell_loopback=True)
    app.audited, app.sockets = audited, sockets
    yield app
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


def basic(password=PASSWORD):
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


def sign_in(app, password=PASSWORD):
    client = app.test_client()
    assert client.get("/api/version", headers=basic(password)).status_code == 200
    with client.session_transaction() as signed:
        client.csrf = signed["csrf"]
    return client


def sign_out(client):
    return client.post("/api/sign-out", headers={"X-CSRF-Token": client.csrf})


def socket(app, client):
    return app.sockets.test_client(app, flask_test_client=client, auth={"csrf": client.csrf})


def copied(app, client):
    copy = app.test_client()
    copy.set_cookie("session", client.get_cookie("session").value)
    copy.csrf = client.csrf
    return copy


def test_a_sign_out_ends_every_copy_of_the_sign_in_and_no_other(web):
    client, other = sign_in(web), sign_in(web)
    copy = copied(web, client)
    page, second, theirs = socket(web, client), socket(web, copy), socket(web, other)
    assert client.get("/api/sign-out").get_json() == {"offered": True, "why": None}

    answer = sign_out(client)

    assert answer.status_code == 200
    assert answer.get_json() == {"ok": True, "note": "Signed out of this browser, every tab. Work that is "
                                                     "running goes on. Sign in again to stop it."}
    assert not page.is_connected() and not second.is_connected() and theirs.is_connected()
    assert copy.get("/api/version").status_code == client.get("/api/version").status_code == 401
    assert not socket(web, copy).is_connected()
    assert other.get("/api/version").status_code == 200
    assert [action for action, _ in web.audited].count("web_sign_out") == 1
    theirs.disconnect()


def test_the_password_the_browser_remembers_does_not_sign_it_in_at_once(web):
    client = sign_in(web)
    sign_out(client)
    before = web_lockout.status("127.0.0.1")["failed_attempts"]
    told = len(web.audited)

    again = client.get("/api/version", headers=basic())

    assert again.status_code == 401 and again.headers["WWW-Authenticate"].startswith("Basic")
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == before == 0
    assert web.audited[told:] == []
    assert client.get("/api/version", headers=basic()).status_code == 200
    assert client.get("/api/version").status_code == 200


def test_the_challenge_after_a_sign_out_checks_no_password(web, monkeypatch):
    client = sign_in(web)
    sign_out(client)
    monkeypatch.setattr(web_lockout, "take_attempt", lambda ip: pytest.fail("a password was counted"))

    assert client.get("/api/version", headers=basic("wrong")).status_code == 401


def test_the_app_s_own_window_is_told_to_close_the_app(web):
    window = sign_in(web)
    with window.session_transaction() as signed:
        signed["desktop"] = True

    assert window.get("/api/sign-out").get_json() == {"offered": False, "why": WINDOW}
    answer = sign_out(window)

    assert answer.status_code == 409 and answer.get_json() == {"error": WINDOW}
    assert window.get("/api/version").status_code == 200


def test_a_sign_out_needs_the_page_s_token(web):
    client = sign_in(web)
    assert client.post("/api/sign-out").status_code == 403
    assert client.get("/api/version").status_code == 200
    assert web.test_client().post("/api/sign-out").status_code == 401


def test_a_person_can_sign_out_while_the_gate_is_locked(web, monkeypatch):
    client = sign_in(web)
    monkeypatch.setattr(gate_api, "shut", lambda: gate_api.Shut("locked", "Locked.", 30))

    assert client.get("/api/version").status_code == 200
    assert client.get("/api/targets").status_code == 423
    page = client.get("/reform?workspace=legacy").get_data(as_text=True)
    assert 'id="sign-out"' in page and "sign_out.js" in page
    assert client.get("/api/sign-out").get_json()["offered"] is True
    assert sign_out(client).status_code == 200


def test_a_password_change_forgets_no_sign_out_made_after_it(web, monkeypatch):
    """The sweep of a change can come after a newer sign-in was made and ended."""
    staged = web.extensions["cc_staged"]
    sweep, copies = staged.revoke, []

    def late(*owner, **how):
        if not owner and not copies:
            newer = sign_in(web, "another-pass-456")
            copies.append(copied(web, newer))
            assert sign_out(newer).status_code == 200
        return sweep(*owner, **how)

    monkeypatch.setattr(staged, "revoke", late)
    other = sign_in(web)
    changed = other.post("/api/web-password", headers={"X-CSRF-Token": other.csrf}, json={
        "new_password": "another-pass-456", "username": "admin", "current_password": PASSWORD})

    assert changed.status_code == 200, changed.get_json()
    assert copies[0].get("/api/version").status_code == 401
    assert other.get("/api/version").status_code == 200


@pytest.mark.parametrize("page", ["/reform", "/devices"])
def test_the_older_pages_carry_the_button_unseen_until_it_is_offered(web, page):
    web.config["WORKSPACE_ENABLED"] = False
    text = sign_in(web).get(page).get_data(as_text=True)
    assert 'id="sign-out"' in text and "sign_out.js" in text
    assert "hidden" in text.split('id="sign-out"')[1].split(">")[0]
