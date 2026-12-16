"""Windowed startup with a temporary gate, vault and removable key."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from src import app
from src.core import install, splash
from src.security import access_gate, gate_admin, vault
from src.security import physical_key as pk
from src.ui import dialogs
from src.ui.native import win32_dialog
from tests.support.gate_home import NOTE, GateHome


@pytest.fixture
def home(tmp_path, monkeypatch):
    isolated = GateHome.make(tmp_path, monkeypatch)
    yield isolated
    access_gate.revoke_current_vault()


@pytest.fixture
def desktop(monkeypatch, home):
    events, messages, questions = [], [], []

    def no_console(*args):
        pytest.fail("windowed startup asked for terminal input")

    def bootstrap():
        events.append("bootstrap")
        manager = SimpleNamespace(shutdown=lambda: events.append("shutdown"))
        return manager, *([None] * 6)

    def launch(*args, **kwargs):
        events.append(access_gate.get_current_vault().get("note"))
        return 0

    monkeypatch.setattr(install, "reconcile", lambda: None)
    monkeypatch.setattr(splash, "close_splash", lambda: None)
    monkeypatch.setattr(app, "_setup_logging", lambda *args: None)
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: events.append("lock") or True)
    monkeypatch.setattr(app, "_bootstrap", bootstrap)
    monkeypatch.setitem(app._LAUNCHERS, "desktop", launch)
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(access_gate, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_message_box", messages.append)
    monkeypatch.setattr(dialogs, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(access_gate.getpass, "getpass", no_console)
    monkeypatch.setattr("builtins.input", no_console)

    def start(*answers, confirm=True):
        replies = iter(answers)

        def ask(words):
            questions.append(words)
            return confirm(words) if callable(confirm) else confirm

        def run(title, rows, on_press):
            action = next(row.id for row in rows
                          if isinstance(row, win32_dialog.Button) and row.default)
            events.append(action)
            if action == "continue":
                assert [row.password for row in rows if isinstance(row, win32_dialog.Edit)] == [True]
            answer = next(replies, ...)
            if answer is ...:
                pytest.fail("unexpected prompt")
            closed = []
            dialog = SimpleNamespace(text=lambda name: "" if name == "code" else answer,
                                     close=closed.append)
            on_press(dialog, action if answer is not None else "cancel")
            return closed[0]

        with monkeypatch.context() as patch:
            patch.setattr(sys, "frozen", True, raising=False)
            for stream in ("stdin", "stdout", "stderr"):
                patch.setattr(sys, stream, None)
            patch.setattr(app, "_ask_box", ask)
            patch.setattr(win32_dialog, "run", run)
            return app.main(["--ui", "desktop"])

    return SimpleNamespace(start=start, events=events, messages=messages, questions=questions)


def damage(home):
    home.gate_file.write_bytes(b'{"policy":')
    return home.everything()


@pytest.mark.parametrize("answer, confirm", [(None, True), ("wrong", True), ("p0", False)])
def test_cancel_or_wrong_proof_preserves_every_file(home, desktop, answer, confirm):
    home.with_password()
    before = damage(home)
    assert desktop.start(answer, confirm=confirm) == 1
    assert desktop.events == ["continue"]
    assert home.everything() == before
    assert access_gate.get_current_vault() is None
    if answer == "wrong":
        assert "Nothing was changed" in desktop.messages[0]
        assert not desktop.questions


def test_repair_then_normal_unlock_before_bootstrap(home, desktop):
    home.with_password()
    before = damage(home)
    assert desktop.start("p0", "p0") == 0
    assert desktop.events == ["continue", "unlock", "lock", "bootstrap", NOTE, "shutdown"]
    assert not desktop.messages
    assert "duress wipe" in desktop.questions[0]
    assert (home.state / "access_gate.json.damaged").read_bytes() == before["access_gate.json"]
    assert (home.state / "vault.enc").read_bytes() == before["vault.enc"]
    assert pk.verify_admin_password("p0")
    assert ("access_gate_recovered", {"by": "password"}) in home.recorded()


def test_repair_alone_does_not_admit_the_workspace(home, desktop):
    home.with_password()
    damage(home)
    assert desktop.start("p0", None) == 1
    assert desktop.events == ["continue", "unlock"]
    assert access_gate.get_current_vault() is None


def test_missing_gate_with_existing_vault(home, desktop):
    vault.set_factor("password", b"p0")
    vault.open_vault({"password": b"p0"}).set("note", NOTE)
    assert pk.config_state() == "absent"
    assert desktop.start("p0", "p0") == 0
    assert NOTE in desktop.events and pk.verify_admin_password("p0")


def test_missing_vault_never_offers_to_clear_the_gate(home, desktop):
    before = damage(home)
    assert desktop.start() == 1
    assert "matching backup" in desktop.messages[0]
    assert not desktop.questions and not desktop.events
    assert home.everything() == before


def test_data_damaged_at_the_unlock_prompt_stops_startup(home, desktop, monkeypatch):
    home.with_password()
    damage(home)
    unlock = dialogs.unlock_gui
    data = home.state / "vault.enc"

    def damaged_during_unlock():
        data.write_bytes(b"damaged")
        return unlock()

    monkeypatch.setattr(dialogs, "unlock_gui", damaged_during_unlock)
    assert desktop.start("p0", "p0") == 1
    assert desktop.events == ["continue", "unlock"]
    assert "matching backup" in desktop.messages[0]
    assert data.read_bytes() == b"damaged"


@pytest.mark.parametrize("broken", ["header", "data", "data after proof"])
def test_unreadable_vault_requires_matching_backup(home, desktop, broken):
    opened = home.with_password()
    code = gate_admin.make_recovery_code(opened)
    damage(home)
    data = home.state / "vault.enc"
    if broken != "data after proof":
        (home.header if broken == "header" else data).write_bytes(b"damaged")
    before = home.everything()

    def confirm(words):
        assert broken == "data after proof"
        data.write_bytes(b"damaged")
        before["vault.enc"] = b"damaged"
        return True

    assert desktop.start(code, "new", "new", confirm=confirm) == 1
    assert "matching backup" in desktop.messages[0]
    assert "reset" not in desktop.messages[0]
    assert home.everything() == before
    assert "lock" not in desktop.events
    assert access_gate.get_current_vault() is None


@pytest.mark.parametrize("repeat", [None, "mismatch", "new"])
def test_recovery_code_needs_a_confirmed_password(home, desktop, repeat):
    code = gate_admin.make_recovery_code(home.with_password())
    before = damage(home)
    result = desktop.start(code, "new", repeat, "new")
    if repeat == "new":
        assert result == 0 and NOTE in desktop.events
        assert pk.verify_admin_password("new") and not pk.verify_admin_password("p0")
        assert pk.recovery_match(code)
    else:
        assert result == 1 and "lock" not in desktop.events
        assert home.everything() == before


def test_key_only_repair_requires_consent(home, desktop):
    home.with_key()
    damage(home)
    assert desktop.start() == 0
    assert len(desktop.questions) == 2
    assert pk.has_physical_key() and NOTE in desktop.events


def test_matching_key_cannot_hide_bad_input(home, desktop):
    opened = home.with_password()
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    before = damage(home)
    assert desktop.start("wrong") == 1
    assert home.everything() == before
    assert not desktop.questions and "lock" not in desktop.events


@pytest.mark.parametrize("inserted", [False, True])
def test_joint_slot_needs_both_factors(home, desktop, monkeypatch, inserted):
    opened = home.with_password()
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    gate_admin.confirm_recovery_code(gate_admin.make_recovery_code(opened), opened)
    assert home.unlock("p0")[0] and vault.JOINT in vault.factors()
    before = damage(home)
    if not inserted:
        monkeypatch.setattr(pk, "list_removable_drives", lambda: [])
        assert desktop.start("p0") == 1
        assert home.everything() == before and "lock" not in desktop.events
    else:
        assert desktop.start("p0", "p0") == 0
        assert NOTE in desktop.events and pk.has_physical_key()


def test_settings_restored_during_confirmation_are_left_alone(home, desktop):
    home.with_password()
    original = home.everything()
    damage(home)

    def restored(words):
        home.gate_file.write_bytes(original["access_gate.json"])
        return True

    assert desktop.start("p0", confirm=restored) == 1
    assert home.everything() == original
    assert "lock" not in desktop.events


def test_only_the_original_opening_secret_can_restore_a_gate_that_was_off(home, desktop):
    gate_admin.remove_gate(home.with_password())
    settings = json.loads(home.gate_file.read_bytes())
    settings["policy"] = 3
    home.gate_file.write_text(json.dumps(settings), encoding="utf-8")
    assert desktop.start() == 0
    assert "without a password" in desktop.questions[0]
    assert NOTE in desktop.events and pk.config_state() == "unconfigured"


def test_cancelling_an_intact_gate_never_offers_recovery(home, desktop):
    home.with_password()
    before = home.everything()
    assert desktop.start(None) == 1
    assert desktop.events == ["unlock"] and not desktop.questions
    assert home.everything() == before


@pytest.mark.parametrize("readable", [True, False])
def test_console_recovery_also_checks_the_data(home, monkeypatch, capsys, readable):
    home.with_password()
    if not readable:
        (home.state / "vault.enc").write_bytes(b"damaged")
    before = damage(home)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda prompt: "p0")
    if readable:
        assert access_gate.recover_cli() == 0
        assert home.unlock("p0")[1].get("note") == NOTE
    else:
        assert access_gate.recover_cli() == 2
        assert "matching backup" in capsys.readouterr().err
        assert home.everything() == before
