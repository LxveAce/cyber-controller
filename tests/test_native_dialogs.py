"""The two dialogs the Windows build draws itself: the unlock prompt and the interface chooser.

Each is a real dialog of Windows on a desktop that is never shown, driven by its fields, its
buttons and the keyboard. Every gate is in a scratch folder, and its stick is a folder too.
"""
from __future__ import annotations

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the native dialogs are Windows'")

if sys.platform == "win32":
    from src.security import gate_admin, gate_prompt
    from src.security import physical_key as pk
    from src.ui import dialogs
    from src.ui.native import chooser_dialog, gate_dialog
    from tests.support import hidden_desktop as drive
    from tests.support.gate_home import GateHome
    from tests.support.hidden_desktop import Driven, HiddenDesktop


@pytest.fixture
def desk():
    with HiddenDesktop() as made:
        yield made


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def prompt(desk) -> "Driven":
    return Driven(desk, gate_dialog.unlock_native, gate_dialog.TITLE)


def status_of(shown) -> str:
    return [control for control in shown.controls() if control.kind == "Static"][-1].words


# -- the unlock prompt: what it shows -------------------------------------------------------------

def test_the_prompt_of_a_gate_with_a_password_asks_for_the_password_and_nothing_else(desk, home):
    home.with_password("p0")

    shown = prompt(desk)
    controls = [(control.kind, control.words) for control in shown.controls()]
    hidden = shown.do(lambda: drive.hides_what_is_typed(shown.control(kind="Edit")))
    shown.press("Cancel")

    assert controls == [
        ("Static", "This Cyber Controller is locked."), ("Static", "Enter the admin password."),
        ("Static", "Admin password:"), ("Edit", ""), ("Static", ""),
        ("Button", "Unlock"), ("Button", "Cancel")]
    assert hidden is True, "the password is shown as it is typed"
    assert shown.result() == (False, None)


def test_the_prompt_has_the_title_the_qt_prompt_has(desk, home):
    home.with_password("p0")

    shown = prompt(desk)
    title = shown.do(lambda: drive.text_of(shown.window))
    shown.press("Cancel")
    shown.result()

    assert title == "Cyber Controller — Locked"


def test_the_prompt_of_a_gate_with_a_key_shows_the_key_and_can_look_again(desk, home):
    home.with_key()
    (home.stick / pk.KEY_FILENAME).rename(home.root / "kept-aside")

    shown = prompt(desk)
    kinds = [control.kind for control in shown.controls()]
    assert shown.has("Physical key: not detected") and shown.has("Recheck key")
    assert "Edit" not in kinds, "a gate with no password has no field for one"

    (home.root / "kept-aside").rename(home.stick / pk.KEY_FILENAME)
    shown.press("Recheck key")
    drive.wait_until(lambda: shown.has("Physical key: detected ✓"))
    assert not shown.running.done(), "looking again is not an attempt and closes nothing"
    shown.press("Unlock")

    assert shown.result() == (True, None)


def test_a_gate_with_a_recovery_code_has_a_field_for_it_that_shows_what_is_typed(desk, home):
    opened = home.with_password("p0")
    gate_admin.make_recovery_code(opened)

    shown = prompt(desk)
    password, code = shown.control(kind="Edit", at=0), shown.control(kind="Edit", at=1)
    hidden = shown.do(lambda: (drive.hides_what_is_typed(password),
                               drive.hides_what_is_typed(code)))
    said = shown.has("Password forgotten or key lost? Recovery code:")
    shown.press("Cancel")
    shown.result()

    assert hidden == (True, False) and said


# -- the unlock prompt: attempts ------------------------------------------------------------------

def test_the_right_password_and_enter_open_the_gate(desk, home):
    home.with_password("p0")

    shown = prompt(desk)
    assert shown.focused().kind == "Edit", "the prompt starts in the password field"
    shown.type("p0")
    shown.key(drive.VK_RETURN)

    assert shown.result() == (True, "p0")
    assert shown.gone()


def test_a_wrong_password_is_refused_in_the_prompt_and_the_field_is_emptied_for_the_next(
        desk, home):
    home.with_password("p0")

    shown = prompt(desk)
    shown.type("not it")
    shown.press("Unlock")
    drive.wait_until(lambda: status_of(shown) != "")
    said, field = status_of(shown), shown.control(kind="Edit")
    still_open = not shown.running.done()
    focused = shown.focused()
    shown.type("p0")
    shown.press("Unlock")

    assert said.startswith("Access denied: ") and said.endswith(". 4 attempt(s) left.")
    assert field.words == "" and still_open
    assert focused is not None and focused.window == field.window
    assert shown.result() == (True, "p0")


def test_after_a_click_on_unlock_the_keyboard_is_back_in_the_password_field(desk, home):
    home.with_password("p0")

    shown = prompt(desk)
    shown.type("not it")
    shown.click("Unlock")                   # a mouse click takes the keyboard to the button
    drive.wait_until(lambda: status_of(shown) != "")
    focused = shown.focused()
    shown.press("Cancel")
    shown.result()

    assert focused is not None and focused.kind == "Edit", "the next try has to be clicked for"


def test_the_prompt_of_a_gate_with_only_a_key_starts_on_unlock(desk, home):
    home.with_key()

    shown = prompt(desk)
    started_on = shown.focused().words
    shown.press("Cancel")
    shown.result()

    assert started_on == "Unlock", "it started on Recheck key, which comes first"


def test_the_fifth_wrong_answer_closes_the_prompt_with_the_gate_shut(desk, home):
    home.with_password("p0")

    shown = prompt(desk)
    for left in (4, 3, 2, 1):
        shown.type("not it")
        shown.press("Unlock")
        drive.wait_until(lambda: f"{left} attempt(s) left" in status_of(shown))
    shown.type("not it")
    shown.press("Unlock")

    assert shown.result() == (False, None)
    assert gate_prompt.MAX_TRIES == 5


@pytest.mark.parametrize("leave", ["Cancel", "Esc", "the close box"])
def test_leaving_the_prompt_opens_nothing_and_is_no_attempt(desk, home, monkeypatch, leave):
    home.with_password("p0")
    attempts = []
    real = pk.check_access
    monkeypatch.setattr(pk, "check_access",
                        lambda **given: attempts.append(given) or real(**given))

    shown = prompt(desk)
    shown.type("p0")
    {"Cancel": lambda: shown.press("Cancel"), "Esc": lambda: shown.key(drive.VK_ESCAPE),
     "the close box": shown.close_box}[leave]()

    assert shown.result() == (False, None)
    assert attempts == [], "leaving the prompt was counted as an attempt"


def test_a_recovery_code_typed_into_its_field_opens_the_gate(desk, home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)

    shown = prompt(desk)
    shown.type("a password nobody remembers", at=0)
    shown.type("  " + code + " ", at=1)
    shown.press("Unlock")

    assert shown.result() == (True, code)


def test_a_mistyped_code_is_named_and_stays_in_its_field_to_be_corrected(desk, home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    slip = code[:-1] + ("0" if code[-1] != "0" else "1")

    shown = prompt(desk)
    shown.type(slip, at=1)
    shown.press("Unlock")
    drive.wait_until(lambda: status_of(shown) != "")
    said, kept = status_of(shown), shown.control(kind="Edit", at=1).words
    shown.press("Cancel")
    shown.result()

    assert "a character mistyped" in said
    assert kept == slip


def test_the_prompt_closes_when_an_attempt_sets_the_wipe_off(desk, home, monkeypatch):
    from src.security import secure_store

    monkeypatch.setattr(secure_store, "_DIR", home.state / "secure")
    home.with_password("p0")
    gate_admin.set_duress_wipe(3)

    shown = prompt(desk)
    for left in (4, 3):
        shown.type("not the password")
        shown.press("Unlock")
        drive.wait_until(lambda: f"{left} attempt(s) left" in status_of(shown))
    shown.type("not the password")
    shown.press("Unlock")

    assert shown.result() == (False, None)
    assert pk.config_state() == "wiped"


def test_the_key_s_line_is_looked_at_again_when_an_attempt_is_refused(desk, home):
    home.with_key()

    shown = prompt(desk)
    assert shown.has("Physical key: detected ✓")
    (home.stick / pk.KEY_FILENAME).unlink()                 # pulled out before Unlock is pressed
    shown.press("Unlock")
    drive.wait_until(lambda: "4 attempt(s) left" in status_of(shown))
    said = shown.has("Physical key: not detected")
    shown.press("Cancel")
    shown.result()

    assert said, "the prompt went on saying that the key is in"


def test_a_gate_whose_key_is_out_refuses_and_says_so_in_the_prompt(desk, home):
    home.with_key()
    (home.stick / pk.KEY_FILENAME).unlink()

    shown = prompt(desk)
    shown.press("Unlock")
    drive.wait_until(lambda: "4 attempt(s) left" in status_of(shown))
    shown.press("Cancel")

    assert shown.result() == (False, None)


# -- the chooser ----------------------------------------------------------------------------------

def chooser(desk) -> "Driven":
    return Driven(desk, lambda: chooser_dialog.select_native(dialogs.OPTIONS),
                  chooser_dialog.TITLE)


def test_the_chooser_offers_the_two_interfaces_each_with_what_it_is(desk):
    shown = chooser(desk)
    title = shown.do(lambda: drive.text_of(shown.window))
    controls = [(control.kind, control.words) for control in shown.controls()]
    on = shown.do(lambda: [drive.is_on(control) for control in drive.controls_of(shown.window)
                           if control.kind == "Button"][:2])
    shown.press("Launch")

    (first_key, first, first_about), (_key, second, second_about) = dialogs.OPTIONS
    assert title == "Cyber Controller — Select Interface"
    assert controls == [("Static", "Select your interface"),
                        ("Button", first + "\n" + first_about),
                        ("Button", second + "\n" + second_about), ("Button", "Launch")]
    assert on == [True, False], "the recommended interface is the one that is on"
    assert shown.result() == first_key == "desktop"


def test_the_other_interface_is_chosen_with_the_arrow_key_and_enter(desk):
    shown = chooser(desk)
    shown.key(drive.VK_DOWN)
    drive.wait_until(lambda: shown.focused() is not None
                     and shown.focused().words.startswith("Web based"))
    shown.key(drive.VK_RETURN)

    assert shown.result() == "web"


@pytest.mark.parametrize("leave", ["Esc", "the close box"])
def test_leaving_the_chooser_starts_nothing(desk, leave):
    shown = chooser(desk)
    {"Esc": lambda: shown.key(drive.VK_ESCAPE), "the close box": shown.close_box}[leave]()

    assert shown.result() == "quit"


def test_the_whole_of_what_an_interface_is_fits_in_the_chooser(desk):
    shown = chooser(desk)
    wide, tall = shown.do(lambda: drive.inside_of(shown.window))
    choices = [control for control in shown.controls() if "\n" in control.words]
    launch = shown.control("Launch")
    origin = shown.control("Select your interface")
    shown.press("Launch")
    shown.result()

    assert len(choices) == 2
    assert all(choice.right - choice.left <= wide for choice in choices)
    assert choices[0].bottom <= choices[1].top and choices[1].bottom <= launch.top
    assert launch.bottom - origin.top < tall


# -- who draws a dialog ---------------------------------------------------------------------------

def test_on_windows_the_app_s_two_dialogs_are_the_native_ones(monkeypatch):
    import types

    monkeypatch.setattr(chooser_dialog, "select_native", lambda options: ("chosen", options))
    monkeypatch.setattr(gate_dialog, "unlock_native", lambda: (True, "from the native prompt"))
    # Stood in for too: were the Qt ones asked, this test would say so and open no window.
    monkeypatch.setitem(sys.modules, "src.ui.launcher",
                        types.SimpleNamespace(select_ui=lambda: "from the Qt chooser"))
    monkeypatch.setitem(sys.modules, "src.ui.qt.access_gate_dialog",
                        types.SimpleNamespace(unlock_gui=lambda: (True, "from the Qt prompt")))

    assert dialogs.select_ui() == ("chosen", dialogs.OPTIONS)
    assert dialogs.unlock_gui() == (True, "from the native prompt")
