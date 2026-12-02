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

REAL_QT_LAUNCHER = app._launch_desktop_qt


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
    monkeypatch.setattr(app, "_tell_user", lambda text, *more: calls.append(("told", text)))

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


def _qt_is(there, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name: object() if there or name != "PyQt5" else None)


def test_with_no_webview2_and_no_qt_the_user_is_told_why_before_the_browser_opens(
        shells, monkeypatch):
    calls, install = shells
    install(fake_webview(renderer="mshtml"))
    _qt_is(False, monkeypatch)

    assert _launch() == 0
    assert calls == ["server closed", ("told", app.NO_WEBVIEW2), "browser mode"]


def test_explicit_mshtml_choice_is_named_without_claiming_webview2_is_missing(
        shells, monkeypatch, caplog):
    calls, install = shells
    monkeypatch.setenv("PYWEBVIEW_GUI", "mshtml")
    webview = install(fake_webview(renderer="mshtml"))
    _qt_is(False, monkeypatch)

    assert _launch() == 0
    assert webview.windows == [] and webview.starts == []
    assert calls == ["server closed", ("told", app.FORCED_MSHTML), "browser mode"]
    assert "PYWEBVIEW_GUI=mshtml" in caplog.text
    assert "WebView2 runtime is not installed" not in caplog.text


def test_the_words_about_a_missing_webview2_say_what_why_and_where():
    """What could not be done, what is missing, what happens instead, and where the missing
    part is to be had. Nothing is offered that the app would have to download."""
    assert app.NO_WEBVIEW2 == (
        "Cyber Controller could not open its own window, because this computer does not have "
        "Microsoft's WebView2 runtime. The workspace opens in your browser instead.\n\n"
        "To get the window, install the WebView2 runtime from "
        "https://developer.microsoft.com/microsoft-edge/webview2/ and start Cyber Controller "
        "again.")


def test_no_traceback_is_logged_for_a_qt_window_that_was_never_there(shells, monkeypatch, caplog):
    """The Windows build has no Qt. The real Qt launcher, asked there, logs a traceback of its
    failed import, so it is the real one that must not be asked."""
    calls, install = shells
    install(fake_webview(renderer="mshtml"))
    _qt_is(False, monkeypatch)
    monkeypatch.setattr(app, "_launch_desktop_qt", REAL_QT_LAUNCHER)
    monkeypatch.setitem(sys.modules, "src.ui.web.desktop_qt", None)   # importing it fails

    with caplog.at_level("DEBUG"):
        assert _launch() == 0
    assert calls == ["server closed", ("told", app.NO_WEBVIEW2), "browser mode"]
    assert "Qt desktop UI startup import failed" not in caplog.text
    assert "Traceback" not in caplog.text
    assert "Qt is not installed, so the Qt desktop window is not tried." in caplog.text


def test_the_real_qt_launcher_does_log_its_failed_import(shells, monkeypatch, caplog):
    """What the test above stands on: where Qt is said to be there and is not, the launcher
    says so with a traceback, and the browser still gets its turn."""
    calls, install = shells
    install(fake_webview(renderer="mshtml"))
    monkeypatch.setattr(app, "_launch_desktop_qt", REAL_QT_LAUNCHER)
    monkeypatch.setitem(sys.modules, "src.ui.web.desktop_qt", None)

    assert _launch() == 0
    assert calls == ["server closed", ("told", app.NO_WEBVIEW2), "browser mode"]
    assert "Qt desktop UI startup import failed" in caplog.text and "Traceback" in caplog.text


def test_with_no_webview2_a_qt_window_that_opens_needs_no_word_about_it(shells, monkeypatch):
    calls, install = shells
    install(fake_webview(renderer="mshtml"))
    _qt_is(True, monkeypatch)

    assert _launch() == 0
    assert calls == ["server closed", "qt"]


def test_with_no_webview2_and_a_qt_window_that_fails_the_user_is_told_too(shells, monkeypatch):
    calls, install = shells
    install(fake_webview(renderer="mshtml"))
    monkeypatch.setattr(app, "_launch_desktop_qt", lambda *a, **k: calls.append("qt") or 1)

    assert _launch() == 0
    assert calls == ["server closed", "qt", ("told", app.NO_WEBVIEW2), "browser mode"]


def test_a_window_that_failed_for_another_reason_says_nothing_about_webview2(shells, monkeypatch):
    calls, install = shells
    _no_webview(install)
    _qt_is(False, monkeypatch)

    assert _launch() == 0
    assert calls == ["server closed", "browser mode"], "the reason is not known, so none is given"


def test_a_system_with_no_qt_does_not_try_the_qt_window(shells, monkeypatch):
    calls, install = shells
    _no_webview(install)
    _qt_is(False, monkeypatch)
    monkeypatch.setattr(app, "_launch_desktop_qt",
                        lambda *a, **k: pytest.fail("the Qt window was tried with no Qt"))

    assert _launch() == 0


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
