"""The lines scripts/smoke_window.py waits for are the app's own. The real app writes each one,
through the code that writes it, into its log file as its own start makes that file, at the level
a build runs with, and the check finds it there. A change of those words in the app fails here,
and not in a release build. What a page does without its script writes no line the check takes
for a sign-in."""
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
from src.ui.web import desktop
from tests.test_web_request_log import make_app, signed_in, socket

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import smoke_window  # noqa: E402

#: The level a build runs with: the check names none, so it is the app's default.
BUILD_LEVEL = entry._parse_args([]).log_level


@pytest.fixture
def app_log(tmp_path):
    """Start the app's logging as its start does, into a file of the test, and return a reader
    of that file. The root logger is put back after the test."""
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


@pytest.mark.parametrize("level", [BUILD_LEVEL, "DEBUG"])
def test_what_a_page_does_without_its_script_writes_no_line_taken_for_a_sign_in(app_log, app,
                                                                                level):
    log = app_log(level)
    client = signed_in(app)
    page = client.get("/reform")
    for path in ("/static/reform.js", "/static/vendor/socket.io.min.js", "/static/reform.css"):
        assert client.get(path).status_code == 200, path
    assert not socket(app, app.test_client(), csrf=page_token(page)).is_connected()
    assert not socket(app, client, csrf="").is_connected()
    assert not socket(app, client, csrf="not-the-page-s").is_connected()

    text = log()
    assert "Rejected" in text, "the refusals were written"
    assert smoke_window.SIGNED_IN not in text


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
    assert bad[0].endswith("KeyError: 'A_SETTING'"), "the traceback is in the same entry"
