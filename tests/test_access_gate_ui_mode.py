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
    monkeypatch.setitem(sys.modules, "src.ui.dialogs", types.SimpleNamespace(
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


# -- a dialog that cannot be made ------------------------------------------------------------------

@pytest.fixture
def broken_dialog(monkeypatch, prompts):
    """The gate of ``prompts``, with a dialog that fails to appear."""
    def cannot_be_made():
        prompts.append("dialog")
        raise OSError("no dialog could be made")

    monkeypatch.setitem(sys.modules, "src.ui.dialogs",
                        types.SimpleNamespace(unlock_gui=cannot_be_made))
    return prompts


def test_a_dialog_that_cannot_be_made_is_asked_for_on_the_console_when_there_is_one(
        display, broken_dialog, monkeypatch):
    display(True)
    monkeypatch.setattr(access_gate, "_has_console", lambda: True)

    assert access_gate.enforce("desktop") is True
    assert broken_dialog == ["dialog", "console"]


def test_a_dialog_that_cannot_be_made_refuses_the_start_where_there_is_no_console(
        display, broken_dialog, monkeypatch):
    display(True)
    monkeypatch.setattr(access_gate, "_has_console", lambda: False)

    assert access_gate.enforce("desktop") is False
    assert broken_dialog == ["dialog"], "a console prompt was asked where nobody can type"
    assert access_gate.why_refused() == (
        "Locked: the unlock prompt could not be shown, and there is no console to ask on. The "
        "log file has the reason.")


def test_a_dialog_that_cannot_be_made_never_opens_the_gate(display, broken_dialog, monkeypatch):
    display(True)
    monkeypatch.setattr(access_gate, "_has_console", lambda: True)
    monkeypatch.setattr(access_gate, "_unlock_console", lambda: (False, None))
    monkeypatch.setattr(access_gate.pk, "wiped", lambda: None)
    monkeypatch.setattr(access_gate.pk, "lockout_status", lambda: {"locked": False})

    assert access_gate.enforce("desktop") is False


class _Stream:
    def __init__(self, tty):
        self._tty = tty

    def isatty(self):
        if isinstance(self._tty, Exception):
            raise self._tty
        return self._tty


@pytest.mark.parametrize("stdin, there", [
    (None, False),                                      # a windowed build
    (_Stream(False), False),                            # piped, or a service
    (_Stream(True), True),
    (_Stream(ValueError("I/O operation on closed file")), False),
])
def test_a_console_is_one_a_person_can_type_on(monkeypatch, stdin, there):
    monkeypatch.setattr(sys, "stdin", stdin)

    assert access_gate._has_console() is there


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
