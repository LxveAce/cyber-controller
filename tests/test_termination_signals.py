"""SIGTERM, and Ctrl+Break on Windows, shut the app down the way Ctrl+C does.

The default action for both ends the process on the spot: no drain, ports left open, nothing
recorded. While the browser-mode server or the system-webview window runs, they are delivered as
an interrupt, so the same clean-up path runs.

The signal is raised inside this process, at a listener double. Each double first checks that a
handler is installed, so a missing handler fails the test and does not end the test run. Nothing
binds and no window opens.
"""
from __future__ import annotations

import importlib.util
import signal
import sys
import types

import pytest

from src import app
from src.ui.web import app as webapp

#: The device manager, the flash engine, the bus and the pool. The runtime asks the flash engine
#: whether a flash holds a port.
ARGS = (object(), types.SimpleNamespace(is_port_busy=lambda _port: False), object(), object())
SIGNALS = [signal.SIGTERM] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])


def _interrupt_with(signum):
    """What a serve loop sees when *signum* arrives: True when it was told to stop."""
    assert signal.getsignal(signum) is not signal.SIG_DFL, \
        "no handler is installed, so the signal would end this process"
    try:
        signal.raise_signal(signum)
        for _ in range(100_000):   # a Python-level handler runs between bytecodes
            pass
    except KeyboardInterrupt:
        return True
    return False


@pytest.fixture
def served(monkeypatch):
    """Browser mode down to a listener double, with the hub and the app factory doubled.
    Returns the event log and a function that sets what the serve loop does."""
    import src.core.cross_comm_hub as hub_module

    events = []
    monkeypatch.setattr(app, "has_display", lambda: False)
    for name in ("CC_WEB_CERT", "CC_WEB_KEY", "CC_WEB_ALLOW_DEV_SERVER", "CC_WEB_ALLOW_LAN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(hub_module, "CrossCommHub", lambda *_, **__: types.SimpleNamespace(
        captures=object(), router=object(), sensing=object(),
        initialize=lambda **_k: None, fence=lambda: None,
        close=lambda: events.append("hub closed")))
    monkeypatch.setattr(webapp, "create_app", lambda *_a, **_k: (
        types.SimpleNamespace(config={}, extensions={
            "cc_begin_close": lambda: events.append("requests fenced"),
            "cc_finish_close": lambda: events.append("app closed")}),
        types.SimpleNamespace()))

    def serve(loop):
        def serve_forever():
            # Werkzeug's own loop swallows the interrupt and returns, as this double does.
            events.append("interrupted" if loop() else "served to the end")

        listener = types.SimpleNamespace(
            server_port=5000, service_actions=lambda: None, serve_forever=serve_forever,
            server_close=lambda: events.append("listener closed"))
        monkeypatch.setattr("werkzeug.serving.make_server", lambda *a, **k: listener)
        return app._launch_web(*ARGS, host="127.0.0.1", port=5000, audit=None)

    return events, serve


@pytest.mark.parametrize("signum", SIGNALS)
def test_signal_in_the_serve_loop_runs_the_cleanup_path(served, signum):
    events, serve = served
    before = signal.getsignal(signum)
    assert serve(lambda: _interrupt_with(signum)) == 0
    assert events == ["interrupted", "listener closed", "requests fenced", "app closed",
                      "hub closed"]
    assert signal.getsignal(signum) is before, "the handler is in place only while serving"


def test_serve_loop_that_ends_on_its_own_still_restores_the_handlers(served):
    events, serve = served
    before = signal.getsignal(signal.SIGTERM)
    assert serve(lambda: False) == 0
    assert events[0] == "served to the end"
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.fixture
def desktop_shells(monkeypatch):
    """_launch_desktop with both shells doubled. Each double reports what it saw."""
    seen = {}
    monkeypatch.delenv("CC_DESKTOP_SHELL", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    lifecycle = types.ModuleType("src.ui.web.server_lifecycle")
    lifecycle.DesktopCleanupError = type("DesktopCleanupError", (RuntimeError,), {})
    monkeypatch.setitem(sys.modules, "src.ui.web.server_lifecycle", lifecycle)

    def install(webview_shell, qt_shell=lambda *a, **k: 0):
        module = types.ModuleType("src.ui.web.desktop")
        module.launch_desktop = webview_shell
        module.NO_ENGINE = 3
        monkeypatch.setitem(sys.modules, "src.ui.web.desktop", module)
        monkeypatch.setattr(app, "_launch_desktop_qt", qt_shell)
        return app._launch_desktop(*ARGS)

    return seen, install


@pytest.mark.parametrize("signum", SIGNALS)
def test_signal_reaches_the_system_webview_window_as_an_interrupt(desktop_shells, signum):
    seen, install = desktop_shells
    before = signal.getsignal(signum)

    def window(*a, **k):
        # pywebview closes its window on SIGINT. Here the interrupt simply ends the double.
        seen["interrupted"] = _interrupt_with(signum)
        return 0

    assert install(window) == 0
    assert seen == {"interrupted": True}
    assert signal.getsignal(signum) is before


def test_the_launcher_leaves_the_signals_to_the_qt_shell(desktop_shells):
    """The Qt shell installs its own handlers, with a timer that lets them run inside Qt's
    event loop (tests/test_desktop_qt_signals.py). The launcher passing SIGTERM on as an
    interrupt around it would only replace those."""
    seen, install = desktop_shells

    def qt(*a, **k):
        seen["during qt"] = signal.getsignal(signal.SIGTERM)
        return 0

    assert install(lambda *a, **k: 1, qt) == 0
    assert seen["during qt"] is signal.SIG_DFL


# ── a window toolkit that took Ctrl+C gives it back ──────────────────

def _taking_ctrl_c(seen, then):
    """A window shell that installs its own SIGINT handler, as pywebview's Windows backend does
    before it creates the window, and then does *then*."""
    def abandoned(*_):
        seen["a closed window got the interrupt"] = True

    def shell(*a, **k):
        signal.signal(signal.SIGINT, abandoned)
        return then()
    return shell


def _fail():
    raise OSError("no storage for the web view")


@pytest.mark.parametrize("then", [_fail, lambda: 1, lambda: 0],
                         ids=["raises", "returns a failure", "runs and closes"])
def test_ctrl_c_is_handed_back_when_the_system_webview_gives_up(desktop_shells, then):
    seen, install = desktop_shells
    before = signal.getsignal(signal.SIGINT)

    def qt(*a, **k):
        seen["during qt"] = signal.getsignal(signal.SIGINT)
        return 0

    try:
        assert install(_taking_ctrl_c(seen, then), qt) == 0
        if "during qt" in seen:
            assert seen["during qt"] is before, "the next shell starts with the app's own Ctrl+C"
        assert signal.getsignal(signal.SIGINT) is before
    finally:
        signal.signal(signal.SIGINT, before)


def test_the_browser_fallback_answers_a_stop_after_a_window_took_ctrl_c(
        desktop_shells, monkeypatch):
    # The failed window's handler only set a flag for a timer that no longer runs. Left in place
    # it swallowed SIGTERM in browser mode, which passes SIGTERM on as an interrupt.
    seen, install = desktop_shells
    before = signal.getsignal(signal.SIGINT)

    def browser(*a, **k):
        with app._termination_as_interrupt():
            seen["stopped"] = _interrupt_with(signal.SIGTERM)
        return 0

    monkeypatch.setattr(app, "_launch_web", browser)
    try:
        assert install(_taking_ctrl_c(seen, _fail), lambda *a, **k: 1) == 0
        assert seen == {"stopped": True}
    finally:
        signal.signal(signal.SIGINT, before)
