"""A wiped copy at the command line and at a launch: the reset command, the box that asks the
same question where there is no terminal, and no change of the gate in between."""
from __future__ import annotations

import pytest

import src.app as app
from src.security import access_gate, duress_wipe, gate_admin, secure_store
from src.security import physical_key as pk
from tests.support.gate_home import Died, GateHome

WRONG = "not the password"


@pytest.fixture
def home(tmp_path, monkeypatch):
    made = GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setattr(secure_store, "_DIR", made.state / "secure")
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: True)
    monkeypatch.setattr(app, "_setup_logging", lambda *a: None)
    return made


def wiped(home, monkeypatch, *, complete: bool = True) -> None:
    """A copy whose wipe ran. With *complete* false it was cut off after the old settings."""
    home.with_password("p0")
    gate_admin.set_duress_wipe(3)
    made, real = [0], pk._secure_delete

    def dies(path):
        made[0] += 1
        if made[0] == 2 and not complete:
            raise Died("after the old settings")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(pk, "_secure_delete", dies)
        try:
            for _ in range(3):
                pk.check_access(password=WRONG, drives=home.drives)
        except Died:
            pass
    assert pk.config_state() == "wiped" and bool(duress_wipe.left()) is not complete


class Screen:
    """A screen with someone at it, who answers the question with *answer*."""

    def __init__(self, monkeypatch, answer):
        self.asked, self.told = [], []
        monkeypatch.setattr(app, "can_show_windows", lambda: True)
        monkeypatch.setattr(app, "_ask_box", lambda text: self.asked.append(text) or answer)
        monkeypatch.setattr(app, "_message_box", self.told.append)


# -- the command --------------------------------------------------------------------------------

def test_the_reset_command_starts_a_wiped_copy_fresh(home, monkeypatch, capsys):
    wiped(home, monkeypatch)

    assert app.main(["--reset-after-wipe"]) == 0

    assert pk.config_state() == "absent" and "starts fresh" in capsys.readouterr().out


@pytest.mark.parametrize("other", ["--clear-gate", "--set-admin-password", "--recover-gate",
                                   "--new-recovery-code"])
def test_the_reset_command_runs_on_its_own(home, monkeypatch, capsys, other):
    wiped(home, monkeypatch)
    monkeypatch.setattr(access_gate, "reset_after_wipe_cli", lambda: pytest.fail("it ran"))

    assert app.main(["--reset-after-wipe", other]) == 1

    assert "--reset-after-wipe runs on its own" in capsys.readouterr().err
    assert pk.config_state() == "wiped"


@pytest.mark.parametrize("change, command", [
    (["--set-admin-password"], "set_password_cli"),
    (["--create-physical-key"], "create_key_cli"),
    (["--gate-policy", "password"], "set_policy_cli"),
    (["--new-recovery-code"], "recovery_code_cli"),
    (["--remove-recovery-code"], "remove_recovery_code_cli"),
    (["--clear-gate"], "clear_cli"),
])
def test_no_change_of_the_gate_runs_on_a_wiped_copy(home, monkeypatch, capsys, change, command):
    wiped(home, monkeypatch)
    monkeypatch.setattr(access_gate, command, lambda *_args: pytest.fail("the change ran"))
    before = home.gate_file.read_bytes()

    assert app.main(change) == 1

    assert "--reset-after-wipe" in capsys.readouterr().err
    assert home.gate_file.read_bytes() == before


def test_the_status_of_a_wiped_copy_says_so(home, monkeypatch, capsys):
    wiped(home, monkeypatch)

    assert app.main(["--gate-status"]) == 0

    said = capsys.readouterr().out
    assert "WIPED" in said and "--reset-after-wipe" in said


# -- a launch -----------------------------------------------------------------------------------

def launch(monkeypatch) -> list:
    """Launch the app as far as the gate. Returns what was told to the user in place of a
    start, or ``["started"]``."""
    told = []
    monkeypatch.setattr(app, "_tell_user", lambda text, log_file=None: told.append(text))

    def started():
        told.append("started")
        raise RuntimeError("the test stops the launch here")

    monkeypatch.setattr(app, "_bootstrap", started)
    app.main(["--ui", "web", "--no-browser"])
    return told


def test_with_no_screen_a_wiped_copy_says_why_it_does_not_start(home, monkeypatch):
    wiped(home, monkeypatch)
    monkeypatch.setattr(app, "can_show_windows", lambda: False)
    monkeypatch.setattr(app, "_ask_box", lambda text: pytest.fail("nobody is there to ask"))

    told = launch(monkeypatch)

    assert len(told) == 1 and "destroyed its keys" in told[0] and "--reset-after-wipe" in told[0]
    assert pk.config_state() == "wiped"


def test_with_a_screen_a_wiped_copy_asks_and_a_no_changes_nothing(home, monkeypatch):
    wiped(home, monkeypatch)
    screen = Screen(monkeypatch, answer=False)

    told = launch(monkeypatch)

    assert len(screen.asked) == 1 and "Start it fresh now?" in screen.asked[0]
    assert told == [], "after a no the box that asked has said it all"
    assert pk.config_state() == "wiped"


def test_a_yes_starts_the_copy_fresh_and_the_launch_goes_on(home, monkeypatch):
    wiped(home, monkeypatch)
    Screen(monkeypatch, answer=True)

    told = launch(monkeypatch)

    assert told[0] == "started"
    assert pk.config_state() == "absent"


def test_the_question_names_what_a_cut_short_wipe_left_and_a_no_keeps_it(home, monkeypatch):
    wiped(home, monkeypatch, complete=False)
    screen = Screen(monkeypatch, answer=False)

    launch(monkeypatch)

    # The vault's two files. This copy has nothing in its secure container.
    assert "Destroy the 2 protected files that are still there" in screen.asked[0]
    assert "This cannot be undone." in screen.asked[0]
    assert len(duress_wipe.left()) == 2 and pk.config_state() == "wiped"


def test_a_yes_destroys_what_a_cut_short_wipe_left(home, monkeypatch):
    wiped(home, monkeypatch, complete=False)
    Screen(monkeypatch, answer=True)

    told = launch(monkeypatch)

    assert told[0] == "started" and duress_wipe.left() == [] and pk.config_state() == "absent"


def test_what_could_not_be_destroyed_is_said_and_the_copy_stays_shut(home, monkeypatch):
    wiped(home, monkeypatch, complete=False)
    Screen(monkeypatch, answer=True)
    monkeypatch.setattr(pk, "_secure_delete", lambda path: False)

    told = launch(monkeypatch)

    assert len(told) == 1 and "could not be destroyed, so this copy stays shut" in told[0]
    assert pk.config_state() == "wiped"


def test_a_copy_that_was_not_wiped_is_asked_nothing(home, monkeypatch):
    home.with_password("p0")
    access_gate.revoke_current_vault()
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_ask_box", lambda text: pytest.fail("a gate that is set was asked"))
    monkeypatch.setattr(access_gate, "_uses_gui_unlock", lambda ui: False)

    def leaves(_prompt=""):
        raise EOFError

    monkeypatch.setattr(access_gate.getpass, "getpass", leaves)

    told = launch(monkeypatch)

    assert told == ["Access denied. Cyber Controller did not start."]


# -- between tests ------------------------------------------------------------------------------

def test_a_refused_start_keeps_its_reason_for_the_rest_of_the_test(home, monkeypatch):
    wiped(home, monkeypatch)

    assert access_gate.enforce("console") is False

    assert "destroyed its keys" in access_gate.why_refused()


def test_and_the_test_after_it_is_told_of_no_refusal():
    # tests/conftest.py clears the reason. One that stayed reached the tests that stand in for
    # the gate and ask the real module why it refused.
    assert access_gate.why_refused() == ""
