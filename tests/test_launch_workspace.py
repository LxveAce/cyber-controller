"""Exercise interactive startup without opening windows, ports or a real session."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import app
from src.config import settings
from src.core import install, splash
from src.security import access_gate
from src.ui import dialogs


@pytest.fixture
def startup(monkeypatch):
    state = SimpleNamespace(mode="ask", gate=Mock(return_value=True), lock=Mock(return_value=True),
                            choose=Mock(return_value="quit"), devices=Mock(),
                            launch={key: Mock(return_value=0) for key in app._UI_CHOICES})
    monkeypatch.setattr(settings, "load_settings", lambda: {"interface": {"launch": state.mode}})
    monkeypatch.setattr(install, "reconcile", lambda: None)
    monkeypatch.setattr(splash, "close_splash", lambda: None)
    monkeypatch.setattr(access_gate, "enforce", state.gate)
    monkeypatch.setattr(app, "_acquire_instance_lock", state.lock)
    monkeypatch.setattr(app, "_launch_notice", Mock())
    monkeypatch.setattr(app, "_bootstrap", Mock(return_value=(state.devices,) + (None,) * 6))
    monkeypatch.setattr(app, "_LAUNCHERS", state.launch)
    monkeypatch.setattr(app, "_default_ui", lambda: (None, None))
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "has_display", lambda: True)
    monkeypatch.setattr(app, "_desktop_engine_available", lambda: True)
    monkeypatch.setattr(dialogs, "select_ui", state.choose)
    return state


def interactive_console(monkeypatch):
    for name in ("stdin", "stdout"):
        monkeypatch.setattr(app.sys, name, Mock(isatty=Mock(return_value=True)))


@pytest.mark.parametrize("mode, target, browser", [
    ("desktop", "desktop", None), ("web", "web", True),
    ("server", "web", False), ("terminal", "terminal", None),
])
def test_saved_choice_uses_the_existing_gate_lock_and_launcher(startup, monkeypatch, mode, target, browser):
    interactive_console(monkeypatch)
    startup.mode = mode
    assert app._start(app._parse_args([]), None) == 0
    startup.choose.assert_not_called()
    startup.gate.assert_called_once_with("console" if mode == "terminal" else target)
    startup.lock.assert_called_once()
    assert sum(item.call_count for item in startup.launch.values()) == 1
    assert startup.launch[target].call_args.kwargs.get("open_browser") is browser
    if target == "web":
        assert startup.launch[target].call_args.kwargs["host"] == "127.0.0.1"


def test_explicit_mode_wins_and_a_second_start_leaves_the_first_alone(startup):
    startup.mode = "server"
    startup.lock.return_value = False
    assert app._start(app._parse_args(["--ui", "desktop"]), None) == 1
    startup.gate.assert_called_once_with("desktop")
    app._bootstrap.assert_not_called()
    startup.devices.shutdown.assert_not_called()
    assert not any(item.called for item in startup.launch.values())
    startup.lock.return_value = True
    assert app._start(app._parse_args(["--ui", "web"]), None) == 0
    assert startup.launch["web"].call_args.kwargs["open_browser"]


@pytest.mark.parametrize("flags", [["--port", "0"], ["--no-browser"], ["--host", "localhost"]])
def test_saved_mode_does_not_override_web_options(startup, flags):
    startup.mode = "desktop"
    args = app._parse_args(flags)
    app._apply_saved_launch(args)
    assert args == app._parse_args(flags)


@pytest.mark.parametrize("mode", ["ask", "unknown", [], None, "desktop", "web", "server", "terminal"])
def test_invalid_or_unavailable_default_returns_to_cancellable_chooser(startup, monkeypatch, mode):
    startup.mode = mode
    monkeypatch.setattr(app.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app, "has_display", lambda: False)
    monkeypatch.setattr(app, "_desktop_engine_available", lambda: False)
    assert app._start(app._parse_args([]), None) == 0
    startup.choose.assert_called_once()
    startup.gate.assert_not_called()
    assert startup.mode == mode


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
def test_lost_console_falls_back_and_explicit_terminal_refuses(startup, monkeypatch, stream):
    interactive_console(monkeypatch)
    startup.mode = "terminal"
    monkeypatch.setattr(app.sys, stream, None)
    assert app._start(app._parse_args([]), None) == 0
    startup.choose.assert_called_once()
    assert app._start(app._parse_args(["--ui", "terminal"]), None) == 1
    startup.gate.assert_not_called()


def test_desktop_needs_a_display_and_the_selected_engine(monkeypatch):
    monkeypatch.setattr(app, "can_show_windows", lambda: False)
    assert "display" in app.launch_limit("desktop")
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda name: name if name == "webview" else None)
    monkeypatch.setenv("CC_DESKTOP_SHELL", "qtweb")
    assert "engine" in app.launch_limit("desktop")
    monkeypatch.setenv("CC_DESKTOP_SHELL", "pywebview")
    assert not app.launch_limit("desktop")
