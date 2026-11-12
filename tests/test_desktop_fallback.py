"""When the system webview cannot open the window, the next shell gets its turn.

The order is the system webview, then the QtWebEngine shell, then the browser. A webview that
fails at start-up must hand over to the Qt shell and must not open a browser on its own. On
Windows a missing WebView2 runtime counts as a failure too: pywebview would otherwise open the
Internet Explorer engine, which cannot run the workspace.

pywebview, the local server, the Qt shell and the browser are all doubles.
"""
from __future__ import annotations

import importlib.util
import sys
import types
import webbrowser

import pytest
from webview_double import fake_webview

from src import app
from src.ui.web import app as webapp
from src.ui.web import desktop


@pytest.fixture
def shells(monkeypatch):
    """Route ``_launch_desktop`` through the real pywebview shell with every other shell
    recorded. Returns the call log and a function that installs a pywebview double."""
    calls = []
    server = types.SimpleNamespace(port=12345, start=lambda: None, wait_ready=lambda: True,
                                   close=lambda: calls.append("server closed"))
    monkeypatch.delenv("CC_DESKTOP_SHELL", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(webapp, "create_desktop_server", lambda *a, **k: server)
    monkeypatch.setattr(app, "_launch_desktop_qt", lambda *a, **k: calls.append("qt") or 0)
    monkeypatch.setattr(app, "_launch_web", lambda *a, **k: calls.append("browser mode") or 0)
    monkeypatch.setattr(webbrowser, "open", lambda url: calls.append("browser opened") or True)

    def install(module):
        monkeypatch.setitem(sys.modules, "webview", module)
        return module

    return calls, install


def _launch():
    return app._launch_desktop(object(), object(), object(), object())


def test_webview_start_failure_hands_over_to_the_qt_shell(shells):
    calls, install = shells

    def no_runtime():
        raise RuntimeError("WebView2Loader.dll not found")

    install(fake_webview(start=no_runtime))
    assert _launch() == 0
    assert calls == ["server closed", "qt"], "the failed shell closes its server before Qt starts"


def test_missing_webview2_runtime_hands_over_to_the_qt_shell(shells, caplog):
    calls, install = shells
    webview = install(fake_webview(renderer="mshtml"))
    assert _launch() == 0
    assert calls == ["server closed", "qt"]
    assert webview.windows == [] and webview.starts == [], "the old engine is never started"
    assert "WebView2" in caplog.text


def test_browser_is_the_last_resort_after_both_shells(shells, monkeypatch):
    calls, install = shells

    def no_runtime():
        raise RuntimeError("WebView2Loader.dll not found")

    install(fake_webview(start=no_runtime))
    monkeypatch.setattr(app, "_launch_desktop_qt", lambda *a, **k: calls.append("qt") or 1)
    assert _launch() == 0
    assert calls == ["server closed", "qt", "browser mode"]


def _no_webview(install):
    def no_runtime():
        raise RuntimeError("WebView2Loader.dll not found")

    install(fake_webview(start=no_runtime))


def test_a_qt_window_that_fails_to_start_still_leads_to_the_browser(shells, monkeypatch):
    calls, install = shells
    _no_webview(install)

    def qt(*a, **k):
        calls.append("qt")
        raise RuntimeError("QtWebEngine could not start")

    monkeypatch.setattr(app, "_launch_desktop_qt", qt)
    assert _launch() == 0
    assert calls == ["server closed", "qt", "browser mode"]


def test_a_qt_runtime_that_did_not_stop_is_not_followed_by_a_browser(shells, monkeypatch):
    # A second runtime beside one that is still up would duplicate its listener and callbacks.
    from src.ui.web.server_lifecycle import DesktopCleanupError

    calls, install = shells
    _no_webview(install)

    def qt(*a, **k):
        calls.append("qt")
        raise DesktopCleanupError("web runtime cleanup did not complete")

    monkeypatch.setattr(app, "_launch_desktop_qt", qt)
    with pytest.raises(DesktopCleanupError):
        _launch()
    assert calls == ["server closed", "qt"]


def test_a_qt_shell_chosen_by_name_reports_its_own_failure(shells, monkeypatch):
    calls, _install = shells
    monkeypatch.setenv("CC_DESKTOP_SHELL", "qtweb")

    def qt(*a, **k):
        calls.append("qt")
        raise RuntimeError("QtWebEngine could not start")

    monkeypatch.setattr(app, "_launch_desktop_qt", qt)
    with pytest.raises(RuntimeError, match="QtWebEngine could not start"):
        _launch()
    assert calls == ["qt"], "a shell picked by name has no fallback"


def test_working_webview_needs_no_other_shell(shells):
    calls, install = shells
    webview = install(fake_webview())
    assert _launch() == 0
    assert calls == ["server closed"]
    assert len(webview.windows) == 1 and len(webview.starts) == 1


def test_shell_failure_is_not_swallowed_by_the_shell_itself(shells):
    calls, install = shells

    def broken():
        raise RuntimeError("native backend unavailable")

    install(fake_webview(start=broken))
    with pytest.raises(RuntimeError, match="native backend unavailable"):
        desktop.launch_desktop(object(), object(), object(), object())
    assert calls == ["server closed"], "no browser is opened and nothing waits"


def test_desktop_shell_module_still_importable():
    # The pywebview shell must import cleanly (webview stays a lazy, optional import).
    from src.ui.web import desktop as d

    assert callable(d.launch_desktop)
