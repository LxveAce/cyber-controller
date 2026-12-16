"""Use the app's log messages at the default build level so changes to the wording can't silently
break the smoke check. Loading a page without running its script must never count as a
sign-in.
"""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

import pytest
import smoke_fake_window
from webview_double import fake_webview

pytest.importorskip("flask")

from src import app as entry
from src.ui.web import app as webapp
from src.ui.web import desktop
from src.ui.web.workspace.kit import development
from tests.test_web_request_log import make_app, signed_in, socket

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import smoke_window  # noqa: E402

#: The level a build runs with: the check names none, so it is the app's default.
BUILD_LEVEL = entry._parse_args([]).log_level


@pytest.fixture
def app_log(tmp_path):
    """Start file logging as the app does and restore the root logger after the test."""
    root = logging.getLogger()
    kept_handlers, kept_level = list(root.handlers), root.level
    made = []

    def start(level=BUILD_LEVEL):
        handler = entry._setup_logging(level, str(tmp_path / "log" / "app.log"))
        made.append(handler)

        def text():
            handler.flush()
            return Path(handler.baseFilename).read_text(encoding="utf-8")
        return text

    yield start
    for added in [h for h in root.handlers if h not in kept_handlers]:
        root.removeHandler(added)
        added.close()
    root.setLevel(kept_level)


@pytest.fixture
def app(tmp_path, monkeypatch):
    made = make_app(tmp_path, monkeypatch)
    yield made
    made.extensions["cc_begin_close"]()


def page_token(page) -> str:
    """The token the page hands its own script, as that script reads it."""
    return re.search(r'window\.CSRF_TOKEN = "([^"]+)";', page.get_data(as_text=True)).group(1)


def test_the_workspace_signing_in_writes_the_line_the_window_check_waits_for(app_log, app):
    log = app_log()
    client = signed_in(app)
    page = client.get("/reform")
    assert page.status_code == 200

    sock = socket(app, client, csrf=page_token(page))
    assert sock.is_connected()
    sock.disconnect()

    assert smoke_window.SIGNED_IN in log()


@pytest.mark.parametrize("build", [development.PRERELEASE, development.RELEASE,
                                   development.DEVELOPMENT])
def test_the_window_signs_in_in_every_build_with_the_switch_the_check_sets(app_log, tmp_path,
                                                                           monkeypatch, build):
    """The window lands on /reform after /desktop-auth. A prerelease opens the workspace there,
    which opens no socket, unless the check keeps the existing pages."""
    assert development.describe({development.BUILD: build}, smoke_window.EXISTING_PAGES,
                                lambda: None).gui == development.EXISTING
    for name, value in smoke_window.EXISTING_PAGES.items():
        monkeypatch.setenv(name, value)
    made = make_app(tmp_path, monkeypatch, desktop_token="first")
    made.config[development.BUILD] = build
    try:
        log = app_log()
        client = made.test_client()
        landed = client.get("/desktop-auth?token=first")
        assert landed.status_code == 302 and landed.headers["Location"].endswith("/reform")
        sock = socket(made, client, csrf=page_token(client.get("/reform")))
        assert sock.is_connected()
        sock.disconnect()
        assert smoke_window.SIGNED_IN in log()
    finally:
        made.extensions["cc_begin_close"]()


def test_the_window_check_s_stand_in_signs_in_with_the_app_s_own_line(app, caplog):
    caplog.set_level(logging.INFO)
    client = signed_in(app)
    socket(app, client, csrf=page_token(client.get("/reform"))).disconnect()
    app_said = [(r.name, r.levelno, r.getMessage()) for r in caplog.records
                if smoke_window.SIGNED_IN in r.getMessage()]
    caplog.clear()

    smoke_fake_window.sign_in()

    assert [(r.name, r.levelno, r.getMessage()) for r in caplog.records] == app_said
    assert len(app_said) == 1


def session_of(app, **fields):
    """A client whose session holds *fields* and nothing else."""
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(fields)
    return client


def messages(text: str) -> list[str]:
    """The lines of the app's log file without their time."""
    return [line.partition("  ")[2] for line in text.splitlines()]


UNAUTHENTICATED = "WARNING   src.ui.web.app  Rejected unauthenticated WebSocket here"
BAD_TOKEN = "WARNING   src.ui.web.app  Rejected WebSocket with bad CSRF here"


@pytest.mark.parametrize("level", [BUILD_LEVEL, "DEBUG"])
def test_what_a_page_does_without_its_script_writes_no_line_taken_for_a_sign_in(app_log, app,
                                                                                level):
    log = app_log(level)
    client = signed_in(app)
    token = page_token(client.get("/reform"))
    for path in ("/static/reform.js", "/static/vendor/socket.io.min.js", "/static/reform.css"):
        assert client.get(path).status_code == 200, path
    live = {"authenticated": True, "user": "alice", "csrf": token,
            "cred_gen": app.extensions["cc_web_credentials"].generation}
    tried = [
        ("no session, with the page's token", app.test_client(), token, UNAUTHENTICATED),
        ("a session that is not signed in and holds the page's token",
         session_of(app, **{**live, "authenticated": False}), token, UNAUTHENTICATED),
        ("a session of a password that has changed since",
         session_of(app, **{**live, "cred_gen": "an-older-one"}), token, UNAUTHENTICATED),
        # What the page's script sends when it has no token: window.CSRF_TOKEN || "".
        ("a session with no token, and an empty one",
         session_of(app, **{k: v for k, v in live.items() if k != "csrf"}), "", BAD_TOKEN),
        ("a session whose token is empty, and an empty one",
         session_of(app, **{**live, "csrf": ""}), "", BAD_TOKEN),
        ("a token that is not the page's", client, "not-the-page-s", BAD_TOKEN),
    ]
    for case, each, csrf, refused in tried:
        before = len(log())
        assert not socket(app, each, csrf=csrf).is_connected(), case
        assert [line for line in messages(log()[before:]) if "WebSocket" in line] == [refused], \
            case

    assert smoke_window.SIGNED_IN not in log()


def test_a_socket_whose_password_changed_while_it_connected_writes_no_sign_in(app_log, app,
                                                                              monkeypatch):
    log = app_log()
    client = signed_in(app)
    token = page_token(client.get("/reform"))
    credentials = app.extensions["cc_web_credentials"]
    checked = webapp.csrf_valid

    def and_then_the_password_changes(expected, provided):
        valid = checked(expected, provided)
        if provided == token:
            credentials.rotate_generation()
        return valid

    monkeypatch.setattr(webapp, "csrf_valid", and_then_the_password_changes)
    assert not socket(app, client, csrf=token).is_connected()

    text = log()
    assert [line for line in messages(text) if "WebSocket" in line] == [
        "WARNING   src.ui.web.app  Rejected WebSocket whose generation rotated mid-connect (here)"]
    assert smoke_window.SIGNED_IN not in text


@pytest.mark.parametrize("level", [BUILD_LEVEL, "DEBUG"])
def test_a_request_that_carries_the_sign_in_s_words_writes_no_line_taken_for_a_sign_in(
        app_log, app, level):
    log = app_log(level)
    words = smoke_window.SIGNED_IN
    client = signed_in(app)
    carried = {"User-Agent": words, "Referer": "http://127.0.0.1/" + words,
               "X-Forwarded-For": words, "Origin": "http://" + words.replace(" ", "-")}
    client.get("/static/" + words, query_string={"q": words}, headers=carried)
    client.get("/reform", query_string={"q": words}, headers=carried)
    client.post("/api/settings", json={"q": words}, headers={**carried, "X-CSRF-Token": words})
    client.get("/socket.io/", query_string={"EIO": "4", "transport": "polling", "q": words},
               headers=carried)
    assert not socket(app, client, csrf=words).is_connected()

    text = log()
    assert BAD_TOKEN in messages(text), "the requests and the socket were written"
    # A line the check counts as an error fails it whatever else it holds.
    taken = [entry for entry in smoke_window.smoke_web.log_entries(text)
             if words in entry and not smoke_window.smoke_web.BAD_LOG.search(entry)]
    assert taken == []


def test_a_computer_without_webview2_writes_the_line_the_window_check_reads(app_log):
    log = app_log()

    assert desktop._run_desktop_window(fake_webview(renderer="mshtml"), 45678, "first") \
        == desktop.NO_ENGINE
    assert smoke_window.NO_WEBVIEW2 in log()


def test_an_error_the_app_writes_is_one_entry_the_window_check_counts(app_log):
    log = app_log()
    try:
        raise KeyError("A_SETTING")
    except KeyError:
        logging.getLogger("src.ui.web.app").exception("a thing went wrong")
    logging.getLogger("src.ui.web.app").info("a line after it")

    bad = [line for line in smoke_window.smoke_web.log_entries(log())
           if smoke_window.smoke_web.BAD_LOG.search(line)]
    assert len(bad) == 1 and "a thing went wrong" in bad[0]
    assert "A_SETTING" not in bad[0]
    assert bad[0].endswith("KeyError: '<redacted>'"), "the traceback is in the same entry"
