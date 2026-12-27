"""CC_DESKTOP_SHELL overrides the default order of WebView, Qt and browser. Recorders keep every
backend offscreen and offline.
"""
from __future__ import annotations

import importlib.util
import sys
import types

import pytest

from src import app
from src.core import log_files
from src.core.diagnostics import LogLineFormatter

ARGS = tuple(object() for _ in range(4))
HEALTH, MACRO, AUDIT = object(), object(), object()
NO_ENGINE = 3    # what the real src.ui.web.desktop returns for a missing WebView2 runtime


class CleanupError(RuntimeError):
    pass


@pytest.fixture
def routing(monkeypatch):
    monkeypatch.setattr(app, "has_display", lambda: True)
    script = {"pywebview_installed": True, "pywebview_rc": 0, "pywebview_raises": None,
              "qt_installed": True, "qt_rc": 0, "web_rc": 0}
    calls = []
    captured = {}
    monkeypatch.delenv("CC_DESKTOP_SHELL", raising=False)

    lifecycle = types.ModuleType("src.ui.web.server_lifecycle")
    lifecycle.DesktopCleanupError = CleanupError
    monkeypatch.setitem(sys.modules, "src.ui.web.server_lifecycle", lifecycle)

    def find_spec(name, *rest):
        if name == "PyQt5":
            return object() if script["qt_installed"] else None
        assert name == "webview", f"unexpected probe for {name}"
        calls.append("probe")
        return object() if script["pywebview_installed"] else None

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)

    def launch_desktop(*args, **kwargs):
        calls.append("pywebview")
        captured["pywebview"] = (args, kwargs)
        if script["pywebview_rc"] == 4:
            kwargs["on_decline"]("Qt uses Chromium 87.")
        if script["pywebview_raises"] is not None:
            raise script["pywebview_raises"]
        return script["pywebview_rc"]

    desktop = types.ModuleType("src.ui.web.desktop")
    desktop.launch_desktop = launch_desktop
    desktop.NO_ENGINE = NO_ENGINE
    monkeypatch.setitem(sys.modules, "src.ui.web.desktop", desktop)

    def launch_qt(*args, **kwargs):
        calls.append("qt")
        captured["qt"] = (args, kwargs)
        if script["qt_rc"] == 4:
            kwargs["on_decline"]("Qt uses Chromium 83.")
        return script["qt_rc"]

    def launch_web(*args, **kwargs):
        calls.append("web")
        captured["web"] = (args, kwargs)
        return script["web_rc"]

    monkeypatch.setattr(app, "_launch_desktop_qt", launch_qt)
    monkeypatch.setattr(app, "_launch_web", launch_web)
    monkeypatch.setattr(app, "_tell_user", lambda text, *more: captured.setdefault("notices", []).append(text))

    def run():
        return app._launch_desktop(*ARGS, HEALTH, MACRO, audit=AUDIT)

    return types.SimpleNamespace(script=script, calls=calls, captured=captured, run=run,
                                 setenv=lambda v: monkeypatch.setenv("CC_DESKTOP_SHELL", v))


def test_qtweb_forces_qt_without_consulting_pywebview(routing):
    routing.setenv("qtweb")
    routing.script["qt_rc"] = 7
    assert routing.run() == 7
    assert routing.calls == ["qt"]


def test_shell_value_is_trimmed_and_case_folded(routing):
    routing.setenv("  QtWeb ")
    assert routing.run() == 0
    assert routing.calls == ["qt"]


def test_qt_receives_every_argument(routing):
    routing.setenv("qtweb")
    routing.run()
    args, kwargs = routing.captured["qt"]
    assert args == (*ARGS, HEALTH, MACRO, AUDIT)
    assert callable(kwargs.pop("on_decline")) and kwargs == {"port": 0}


def test_pywebview_success_returns_without_qt(routing):
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview"]
    args, kwargs = routing.captured["pywebview"]
    assert args == ARGS
    assert callable(kwargs.pop("on_decline")) and kwargs == {"audit": AUDIT, "port": 0}


def test_pywebview_nonzero_falls_through_to_qt(routing):
    routing.script["pywebview_rc"] = 1
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "qt"]


def test_pywebview_exception_falls_through_to_qt(routing):
    routing.script["pywebview_raises"] = RuntimeError("WebView2Loader.dll not found (double)")
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "qt"]


def test_cleanup_error_reraises_without_qt(routing):
    routing.script["pywebview_raises"] = CleanupError("listener still owned (double)")
    with pytest.raises(CleanupError):
        routing.run()
    assert routing.calls == ["probe", "pywebview"]


def test_forced_pywebview_that_is_absent_returns_1_without_qt(routing):
    routing.setenv("pywebview")
    routing.script["pywebview_installed"] = False
    assert routing.run() == 1
    assert routing.calls == ["probe"]


def test_forced_pywebview_success_returns_0(routing):
    routing.setenv("pywebview")
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview"]


def test_pywebview_absent_goes_straight_to_qt(routing):
    routing.script["pywebview_installed"] = False
    assert routing.run() == 0
    assert routing.calls == ["probe", "qt"]


def test_qt_failure_falls_back_to_browser_on_loopback_defaults(routing):
    routing.script["pywebview_installed"] = False
    routing.script["qt_rc"] = 1
    assert routing.run() == 0
    assert routing.calls == ["probe", "qt", "web"]
    args, kwargs = routing.captured["web"]
    assert args == (*ARGS, HEALTH, MACRO)
    assert kwargs == {"audit": AUDIT, "desktop_fallback": True, "port": 0}


def test_each_desktop_attempt_and_fallback_uses_the_requested_port(routing):
    routing.script.update(pywebview_rc=1, qt_rc=1)
    assert app._launch_desktop(*ARGS, port=4321) == 0
    for route in ("pywebview", "qt", "web"):
        assert routing.captured[route][1]["port"] == 4321


def test_every_shell_failing_returns_the_browser_code(routing):
    routing.script.update(pywebview_rc=1, qt_rc=1, web_rc=3)
    assert routing.run() == 3
    assert routing.calls == ["probe", "pywebview", "qt", "web"]


def test_with_no_qt_a_failed_pywebview_goes_straight_to_the_browser(routing):
    routing.script.update(pywebview_rc=1, qt_installed=False)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "web"]


def test_with_neither_shell_installed_the_browser_opens(routing):
    routing.script.update(pywebview_installed=False, qt_installed=False)
    assert routing.run() == 0
    assert routing.calls == ["probe", "web"]


def test_a_missing_engine_is_said_once_before_the_browser(routing):
    routing.script.update(pywebview_rc=NO_ENGINE, qt_installed=False)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "web"]
    assert routing.captured["notices"] == [app.NO_WEBVIEW2 + app.EXIT_ADVICE]


def test_a_missing_engine_is_not_said_when_the_qt_window_opens(routing):
    routing.script.update(pywebview_rc=NO_ENGINE)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "qt"]


def test_a_missing_engine_is_said_when_the_qt_window_fails_too(routing):
    routing.script.update(pywebview_rc=NO_ENGINE, qt_rc=1)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "qt", "web"]
    assert routing.captured["notices"] == [app.NO_WEBVIEW2 + app.EXIT_ADVICE]


def test_a_missing_engine_is_said_when_the_qt_window_raises(routing, monkeypatch):
    routing.script.update(pywebview_rc=NO_ENGINE)

    def broken(*args, **kwargs):
        routing.calls.append("qt")
        raise RuntimeError("no display (double)")

    monkeypatch.setattr(app, "_launch_desktop_qt", broken)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "qt", "web"]
    assert routing.captured["notices"] == [app.NO_WEBVIEW2 + app.EXIT_ADVICE]


@pytest.mark.parametrize("code", [1, 2, 4, -1])
def test_other_failures_of_pywebview_do_not_blame_webview2(routing, code):
    routing.script.update(pywebview_rc=code, qt_installed=False)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "web"]


def test_an_error_from_pywebview_says_nothing_about_the_engine(routing):
    routing.script.update(pywebview_raises=RuntimeError("no backend (double)"), qt_installed=False)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "web"]


def test_forced_pywebview_with_a_missing_engine_returns_1_and_opens_nothing(routing):
    routing.setenv("pywebview")
    routing.script.update(pywebview_rc=NO_ENGINE, qt_installed=False)
    assert routing.run() == 1
    assert routing.calls == ["probe", "pywebview"], "a forced shell has no fallback to explain"


def test_forced_qtweb_is_asked_even_where_qt_is_not_installed(routing):
    routing.setenv("qtweb")
    routing.script.update(qt_installed=False, qt_rc=1)
    assert routing.run() == 1
    assert routing.calls == ["qt"], "an explicit request gets the Qt launcher's own diagnostic"


def test_unknown_shell_value_is_ignored(routing):
    routing.setenv("something-else")
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview"]


@pytest.mark.parametrize("shell", ["qtweb", "pywebview"])
def test_explicit_rejection_does_not_fall_back(routing, shell):
    routing.setenv(shell)
    routing.script.update(pywebview_rc=4, qt_rc=4)
    assert routing.run() != 0
    assert routing.calls == (["qt"] if shell == "qtweb" else ["probe", "pywebview"])
    text, = routing.captured["notices"]
    assert "--ui web" in text and "Chromium" in text


def test_qt_rejection_skips_duplicate_probe_and_opens_one_browser(routing):
    routing.script.update(pywebview_rc=4)
    assert routing.run() == 0
    assert routing.calls == ["probe", "pywebview", "web"]
    text, = routing.captured["notices"]
    assert "Chromium 87" in text and "browser" in text and "Ctrl+C" in text


def test_native_failure_hides_the_window_url(routing, caplog, capsys):
    routing.script.update(pywebview_raises=RuntimeError("private-url-sentinel"), qt_installed=False)
    routing.run()
    assert "private-url-sentinel" not in caplog.text + str(capsys.readouterr()) + str(
        routing.captured["notices"])


def test_home_status_recognizes_safe_launch_failures(routing, monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(log_files, "folder", lambda: str(tmp_path))
    routing.script["pywebview_raises"] = RuntimeError("private-url-sentinel")

    def broken_qt(*args, **kwargs):
        raise OSError("private-url-sentinel")

    monkeypatch.setattr(app, "_launch_desktop_qt", broken_qt)
    routing.setenv("pywebview")
    routing.run()
    routing.setenv("qtweb")
    routing.run()
    routing.setenv("pywebview")
    routing.script["pywebview_installed"] = False
    routing.run()
    ready = app.LaunchReady()
    ready.failed(app._HELPER_FAILED)
    ready.serving("http://127.0.0.1:5000")

    def broken_opener(url):
        raise ValueError("private-url-sentinel")

    app._open_browser_when_ready(ready, None, None, opener=broken_opener).join(3)
    formatter = LogLineFormatter(app._LOG_FORMAT)
    lines = "".join(formatter.format(r) + "\n" for r in caplog.records if r.name == app.log.name)
    assert "private-url-sentinel" not in lines
    assert "The system-webview shell failed (RuntimeError)" in lines
    assert "The Qt desktop window failed (OSError)" in lines
    assert "Browser did not open (ValueError)" in lines
    (tmp_path / log_files.NAME).write_text(lines, encoding="utf-8")
    events = log_files.launcher_events()
    assert sorted(row["stage"] for row in events) == ["browser"] * 2 + ["desktop"] * 4
    for private in ("RuntimeError", "OSError", "ValueError", "127.0.0.1", "private-url-sentinel"):
        assert private not in str(events) and private not in str(log_files.launcher_faults())
