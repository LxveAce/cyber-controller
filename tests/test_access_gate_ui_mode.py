"""Which unlock prompt the access gate shows.

A person who can see a window gets the dialog in both interface modes. The console prompt is for
a host with no display, and for the gate commands that are typed into a terminal. The dialog and
the console prompt are doubles here: nothing is shown and nothing is read.
"""

import sys
import types

import pytest

from src import app
from src.security import access_gate
from src.security.access_gate import _uses_gui_unlock


@pytest.fixture
def display(monkeypatch):
    def report(present):
        monkeypatch.setattr(access_gate, "can_show_windows", lambda: present)
    return report


@pytest.fixture
def prompts(monkeypatch):
    """A configured gate whose two prompts only record that they were asked."""
    asked = []
    monkeypatch.setattr(access_gate.pk, "config_is_corrupt", lambda: False)
    monkeypatch.setattr(access_gate.pk, "is_configured", lambda: True)
    monkeypatch.setattr(access_gate.pk, "get_policy", lambda: "password")
    monkeypatch.setattr(access_gate.vault, "is_provisioned", lambda: False)
    monkeypatch.setitem(sys.modules, "src.ui.qt.access_gate_dialog", types.SimpleNamespace(
        unlock_gui=lambda: asked.append("dialog") or (True, None)))
    monkeypatch.setattr(access_gate, "_unlock_console",
                        lambda: asked.append("console") or (True, None))
    return asked


@pytest.mark.parametrize("ui", ["web", "desktop"])
def test_enforce_shows_the_dialog_when_a_display_is_reported(display, prompts, ui):
    display(True)
    assert access_gate.enforce(ui) is True
    assert prompts == ["dialog"]


@pytest.mark.parametrize("ui", ["web", "desktop"])
def test_enforce_prompts_on_the_console_without_a_display(display, prompts, ui):
    display(False)
    assert access_gate.enforce(ui) is True
    assert prompts == ["console"]


def test_gate_commands_prompt_on_the_console_even_with_a_display(display, prompts):
    display(True)
    assert access_gate.enforce("console") is True
    assert prompts == ["console"]


@pytest.mark.parametrize("ui", [None, "desktop", "web", "qt", "qtweb", "webview", "gui", "tk"])
def test_every_interface_name_uses_the_dialog_on_a_display(display, ui):
    display(True)
    assert _uses_gui_unlock(ui) is True


def test_desktop_launch_receives_the_bootstrap_audit_trail(monkeypatch):
    """The desktop path must retain the same durable trail as browser mode."""
    audit = object()

    class DeviceManagerStub:
        def shutdown(self):
            pass

    services = (DeviceManagerStub(), object(), object(), object(),
                object(), object(), object(), audit)
    received = {}

    def launch(*args, **kwargs):
        received.update(kwargs)
        return 0

    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: True)
    monkeypatch.setattr(app, "_bootstrap", lambda: services)
    monkeypatch.setattr(access_gate, "enforce", lambda ui: True)
    monkeypatch.setitem(app._LAUNCHERS, "desktop", launch)

    assert app.main(["--ui", "desktop"]) == 0
    assert received["audit"] is audit
