"""Browser mode opens the browser already signed in, the way the desktop window is.

The launcher hands the server a one-time token and sends the browser to the token URL. The
server and the browser are doubles for the launch itself. The token is then checked against the
real sign-in route in a Flask test client. Nothing binds and no browser opens.
"""
from __future__ import annotations

import logging
import threading
import webbrowser
from urllib.parse import urlsplit

import pytest

from src import app
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import web_auth
from src.security.desktop_bootstrap import DesktopBootstrap
from src.ui.web import app as webapp

ARGS = tuple(object() for _ in range(4))


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "sign-in-test")
    monkeypatch.setenv("CC_WEB_PASS", "synthetic-test-credential")
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web_auth, "_WEB_AUTH_FILE", tmp_path / "web_auth.json")
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", tmp_path / "web_secret.key")


@pytest.fixture
def launch(monkeypatch):
    """Run ``_launch_web`` against a server double that reports serving at once. Returns what
    the server was given and the URL the browser was sent to (None when no browser opened)."""

    def run(host, served_at, *, display=True):
        given, opened, done = {}, [], threading.Event()

        def launch_web(*args, **kwargs):
            given.update(kwargs)
            kwargs["ready"].serving(served_at)
            return 0

        def open_browser(url):
            opened.append(url)
            done.set()
            return True

        monkeypatch.setattr(webapp, "launch_web", launch_web)
        monkeypatch.setattr(webbrowser, "open", open_browser)
        monkeypatch.setattr(app, "has_display", lambda: display)
        assert app._launch_web(*ARGS, host=host, port=5000, audit=None) == 0
        if display:
            assert done.wait(5), "the browser helper opened a URL"
        return given, (opened[0] if opened else None)

    return run


def _path(url):
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def _client(holder):
    built, _socketio = webapp.create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                         desktop_token=holder, macro_recorder=object())
    return built


@pytest.mark.parametrize("host, served_at", [
    ("127.0.0.1", "http://127.0.0.1:5000"),
    ("localhost", "http://localhost:5000"),
    ("::1", "http://[::1]:5000"),
])
def test_local_launch_opens_a_one_time_sign_in_url(launch, host, served_at):
    given, opened = launch(host, served_at)
    assert isinstance(given["desktop_token"], DesktopBootstrap)
    assert opened.startswith(f"{served_at}/desktop-auth?token=")
    assert len(opened.rsplit("=", 1)[1]) >= 32, "the token is not guessable"


def test_the_opened_url_signs_the_browser_in_and_lands_on_the_workspace(launch):
    given, opened = launch("127.0.0.1", "http://127.0.0.1:5000")
    served = _client(given["desktop_token"])
    browser = served.test_client()
    response = browser.get(_path(opened))
    assert response.status_code == 302 and response.headers["Location"] == "/reform"
    assert browser.get("/api/targets").status_code == 200, "the browser is signed in"


def test_a_second_use_of_the_token_is_refused(launch):
    given, opened = launch("127.0.0.1", "http://127.0.0.1:5000")
    served = _client(given["desktop_token"])
    assert served.test_client().get(_path(opened)).status_code == 302
    second = served.test_client()
    assert second.get(_path(opened)).status_code == 404
    assert second.get("/api/targets").status_code == 401


@pytest.mark.parametrize("age, expected", [(59, 302), (60, 404)])
def test_browser_link_is_short_lived_and_single_use(launch, monkeypatch, caplog, age, expected):
    from src.security import desktop_bootstrap

    now = 100
    monkeypatch.setattr(desktop_bootstrap, "monotonic", lambda: now, raising=False)
    given, opened = launch("127.0.0.1", "http://127.0.0.1:5000")
    served = _client(given["desktop_token"])
    now += age
    assert served.test_client().get(_path(opened)).status_code == expected
    assert served.test_client().get(_path(opened)).status_code == 404
    assert opened.rsplit("=", 1)[1] not in caplog.text


def test_a_peer_on_the_network_gets_404_and_does_not_spend_the_token(launch):
    given, opened = launch("127.0.0.1", "http://127.0.0.1:5000")
    served = _client(given["desktop_token"])
    remote = served.test_client().get(_path(opened),
                                      environ_overrides={"REMOTE_ADDR": "192.0.2.10"})
    assert remote.status_code == 404 and "Set-Cookie" not in remote.headers
    assert served.test_client().get(_path(opened)).status_code == 302, "the token is still unused"


@pytest.mark.parametrize("host, served_at", [
    ("0.0.0.0", "http://127.0.0.1:5000"),
    ("::", "http://[::1]:5000"),
    ("192.0.2.10", "http://192.0.2.10:5000"),
])
def test_network_bind_never_gets_a_token(launch, host, served_at):
    given, opened = launch(host, served_at)
    assert given["desktop_token"] is None
    assert opened == served_at


def test_the_token_is_never_logged(launch, caplog):
    with caplog.at_level(logging.DEBUG):
        _given, opened = launch("127.0.0.1", "http://127.0.0.1:5000")
    token = opened.rsplit("=", 1)[1]
    assert token not in caplog.text
    assert "Web remote serving at http://127.0.0.1:5000" in caplog.text


def test_without_a_display_no_browser_opens_and_the_address_is_logged(launch, caplog):
    with caplog.at_level(logging.INFO):
        given, opened = launch("127.0.0.1", "http://127.0.0.1:5000", display=False)
    assert opened is None
    assert given["desktop_token"] is None, "no token is issued when nothing will use it"
    assert "Web remote serving at http://127.0.0.1:5000" in caplog.text
    assert caplog.text.count("http://127.0.0.1:5000") == 1
    assert "no browser is opened" in caplog.text and "Ctrl+C" in caplog.text
