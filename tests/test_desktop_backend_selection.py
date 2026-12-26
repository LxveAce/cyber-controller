"""Only frozen Linux builds select the bundled Qt backend explicitly. The window and process
metadata are simulated.
"""
from __future__ import annotations

import logging
import os
import sys
from types import SimpleNamespace

import pytest
from webview_double import fake_webview, run_selected

from src.ui.web import desktop

LOGGER = "src.ui.web.desktop"
PORT = 45678


@pytest.mark.parametrize("platform, frozen, env, expected", [
    ("linux", True, {}, "qt"),
    ("linux", True, {"PYWEBVIEW_GUI": ""}, "qt"),
    ("linux", True, {"PYWEBVIEW_GUI": "   "}, "qt"),
    ("linux", True, {"PYWEBVIEW_GUI": "gtk"}, None),
    ("linux", True, {"PYWEBVIEW_GUI": "qt"}, None),
    ("linux", False, {}, None),
    ("win32", True, {}, None),
    ("darwin", True, {}, None),
    ("win32", False, {}, None),
])
def test_preferred_backend_matrix(platform, frozen, env, expected):
    assert desktop._preferred_backend(platform=platform, frozen=frozen, environ=env) == expected


def test_defaults_read_the_process_metadata(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
    assert desktop._preferred_backend() == "qt"
    monkeypatch.setenv("PYWEBVIEW_GUI", "gtk")
    assert desktop._preferred_backend() is None, "an explicit choice is pywebview's to read"
    monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert desktop._preferred_backend() is None, "source install"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert desktop._preferred_backend() is None, "other platform"


def test_window_stays_visible_and_uses_the_server_close_hold(monkeypatch):
    view = fake_webview()
    dialogs = []
    writing = ["External SSD"]

    class Closing:
        def __iadd__(self, handler):
            self.handler = handler
            return self

    closing = Closing()
    window = SimpleNamespace(events=SimpleNamespace(closing=closing), destroy=lambda: None,
                             create_confirmation_dialog=lambda title, message:
                             dialogs.append((title, message)))
    view.create_window = lambda *_a, **_k: window
    calls = []
    decision = SimpleNamespace(may_close=False, work=())

    class Hold:
        def request(self):
            calls.append("asked")
            decision.may_close = not writing
            return decision

        def on_safe(self, callback):
            self.safe = callback

    hold = Hold()
    assert run_selected(view, PORT, "token", close_hold=hold) == 0
    assert closing.handler() is False
    assert dialogs == []
    writing.clear()
    assert closing.handler() is True
    assert calls == ["asked", "asked"]


def run_window(monkeypatch, *, platform, frozen, env=None, **double):
    monkeypatch.setattr(sys, "platform", platform)
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    else:
        monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    webview = fake_webview(**double)
    code = run_selected(webview, PORT, "first")
    return webview, code


def test_frozen_linux_starts_with_the_bundled_backend(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        webview, code = run_window(monkeypatch, platform="linux", frozen=True)
    assert code == 0
    assert webview.starts == [((), {"gui": "qt"})]
    assert webview.initialized == ["qt"], "the screen is read through the bundled backend too"
    assert webview.windows[0][1] == f"http://127.0.0.1:{PORT}/desktop-auth?token=first"
    assert "using the bundled qt webview backend" in caplog.text
    assert "PYWEBVIEW_GUI" in caplog.text, "the override is named for the user"


@pytest.mark.parametrize("platform, frozen, env", [
    ("linux", True, {"PYWEBVIEW_GUI": "gtk"}),
    ("linux", False, {}),
    ("win32", True, {}),
    ("darwin", True, {}),
])
def test_other_cases_leave_the_choice_to_pywebview(monkeypatch, platform, frozen, env):
    webview, code = run_window(monkeypatch, platform=platform, frozen=frozen, env=env)
    assert code == 0
    assert webview.starts == [((), {})], "plain start(): pywebview applies its own selection"
    assert webview.initialized == [None]


@pytest.mark.parametrize("prior", [None, "", "--private-option"])
def test_nothing_is_written_to_the_environment(monkeypatch, prior):
    key = "QTWEBENGINE_CHROMIUM_FLAGS"
    monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
    if prior is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, prior)
    before = dict(os.environ)
    assert desktop._preferred_backend(platform="linux", frozen=True) == "qt"
    assert dict(os.environ) == before
    view = fake_webview()
    original = view.initialize

    def initialize(backend):
        expected = ("--enable-blink-features=CSSPseudoIs,CSSPseudoWhere,InertAttribute,"
                    "CSSAspectRatioProperty,ForcedColors") if prior is None else prior
        assert os.environ[key] == expected
        os.environ[key] += " --enable-features=Other"
        return original(backend)

    view.initialize = initialize
    assert run_selected(view, PORT, "first") == 0
    assert dict(os.environ) == before


def test_backend_failure_on_frozen_linux_reaches_the_caller(monkeypatch):
    opened = []
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)

    def fail():
        raise RuntimeError("backend failed (double)")

    with pytest.raises(RuntimeError, match="backend failed"):
        run_window(monkeypatch, platform="linux", frozen=True, start=fail)
    assert opened == [], "the shell opens no browser of its own"


@pytest.mark.parametrize("screen, size, minimum", [
    ((1920, 1080), (1280, 820), (900, 600)),
    ((1366, 768), (1280, 728), (900, 600)),
    ((1024, 600), (1004, 560), (900, 520)),
    ((800, 480), (780, 440), (760, 400)),
    ((480, 320), (480, 320), (480, 320)),
])
def test_window_is_sized_from_the_screen(monkeypatch, screen, size, minimum):
    webview, _code = run_window(monkeypatch, platform="win32", frozen=True, screen=screen)
    ((_title, _url, window),) = webview.windows
    assert (window["width"], window["height"]) == size
    assert window["min_size"] == minimum
    assert minimum[0] <= screen[0] and minimum[1] <= screen[1], "the minimum fits the screen"
    assert minimum[0] <= size[0] and minimum[1] <= size[1], "the window opens at or above it"


def test_window_may_save_downloads(monkeypatch):
    webview, _code = run_window(monkeypatch, platform="win32", frozen=True)
    assert webview.downloads_allowed_at_create == [True]


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_internet_explorer_engine_is_refused(monkeypatch, caplog, platform):
    webview, code = run_window(monkeypatch, platform=platform, frozen=False, renderer="mshtml")
    assert code == desktop.NO_ENGINE == 3, "its own code, so the launcher can say what is missing"
    assert webview.windows == [] and webview.starts == []
    assert "WebView2 runtime is not installed" in caplog.text
