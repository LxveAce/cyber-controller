"""The native dialog, made for real on a desktop that is never shown.

Every dialog here is a real window of Windows. It is made by a thread that has joined a desktop
of the test's own, and driven by another thread on that desktop: nothing appears on the screen.
"""
from __future__ import annotations

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the native dialog is Windows' own")

if sys.platform == "win32":
    from src.ui.native import win32_dialog
    from src.ui.native.win32_dialog import Button, Edit, Radio, Status, Text
    from tests.support import hidden_desktop as drive
    from tests.support.hidden_desktop import HiddenDesktop

TITLE = "A dialog of the tests"


@pytest.fixture
def desk():
    with HiddenDesktop() as made:
        yield made


class Shown(drive.Driven):
    """A dialog of the layer on the hidden desktop. It keeps which buttons were pressed, and a
    button ends it unless the test says what a button does."""

    def __init__(self, desk, rows, on_press=None, title=TITLE, **more) -> None:
        self.pressed: list[str] = []

        def answer(dialog, id) -> None:
            self.pressed.append(id)
            (on_press or (lambda shown, pressed: shown.close(pressed)))(dialog, id)

        super().__init__(desk, lambda: win32_dialog.run(title, rows, answer, **more), title)


OK_CANCEL = [Button("ok", "OK", default=True), Button("no", "Cancel", cancel=True)]


def test_a_dialog_shows_its_rows_from_top_to_bottom_and_its_buttons_under_them(desk):
    shown = Shown(desk, [Text("A heading", heading=True), Text("A question."), Edit("answer"),
                         Status("why"), *OK_CANCEL])

    controls = shown.controls()
    shown.press("OK")

    assert [(control.kind, control.words) for control in controls] == [
        ("Static", "A heading"), ("Static", "A question."), ("Edit", ""), ("Static", ""),
        ("Button", "OK"), ("Button", "Cancel")]
    assert all(control.shown for control in controls)
    tops = [control.top for control in controls]
    assert tops[:4] == sorted(tops[:4]) and len(set(tops[:4])) == 4, "one row under the other"
    assert tops[4] == tops[5] > tops[3], "the buttons share a line under the rows"
    assert shown.result() == "ok"
    assert shown.gone()


def test_the_dialog_has_its_title_and_is_a_dialog_of_windows(desk):
    shown = Shown(desk, [Text("Words."), *OK_CANCEL], title="Cyber Controller: a test")

    assert shown.do(lambda: drive.text_of(shown.window)) == "Cyber Controller: a test"
    shown.press("Cancel")
    assert shown.result() == "no"


def test_no_dialog_is_made_on_the_screen():
    with pytest.raises(AssertionError, match="a real dialog on the screen"):
        win32_dialog.run(TITLE, [Text("Never shown."), *OK_CANCEL], lambda dialog, id: None)


# -- fields ---------------------------------------------------------------------------------------

def test_what_is_typed_is_read_by_the_function_that_answers_the_buttons(desk):
    read = []

    def answer(dialog, id) -> None:
        read.append((id, dialog.text("first"), dialog.text("second")))
        dialog.close(id)

    shown = Shown(desk, [Edit("first"), Edit("second"), *OK_CANCEL], answer)
    shown.type("one", at=0)
    shown.type("two words, and a third", at=1)
    shown.press("OK")

    assert shown.result() == "ok"
    assert read == [("ok", "one", "two words, and a third")]


def test_a_password_field_hides_what_is_typed_and_a_plain_field_shows_it(desk):
    shown = Shown(desk, [Edit("secret", password=True), Edit("code"), *OK_CANCEL])

    secret, code = shown.control(kind="Edit", at=0), shown.control(kind="Edit", at=1)
    hidden = shown.do(lambda: (drive.hides_what_is_typed(secret), drive.hides_what_is_typed(code)))
    shown.press("Cancel")

    assert hidden == (True, False)
    assert shown.result() == "no"


def test_a_long_passphrase_is_read_whole(desk):
    read = []

    def answer(dialog, id) -> None:
        read.append(dialog.text("secret"))
        dialog.close(id)

    long = "correct horse battery staple " * 40
    shown = Shown(desk, [Edit("secret", password=True), *OK_CANCEL], answer)
    shown.type(long)
    shown.press("OK")

    assert shown.result() == "ok"
    assert read == [long] and len(long) > 1000


def test_a_field_can_be_cleared_and_given_the_keyboard(desk):
    def answer(dialog, id) -> None:
        if id == "ok":
            dialog.clear("first")
            dialog.focus("second")
        else:
            dialog.close(id)

    shown = Shown(desk, [Edit("first"), Edit("second"), *OK_CANCEL], answer)
    shown.type("typed", at=0)
    shown.press("OK")
    drive.wait_until(lambda: shown.control(kind="Edit", at=0).words == "")

    assert shown.focused().window == shown.control(kind="Edit", at=1).window
    shown.press("Cancel")
    assert shown.result() == "no"


def test_the_dialog_starts_in_its_first_field(desk):
    shown = Shown(desk, [Text("Words."), Edit("first"), Edit("second"), *OK_CANCEL])

    assert shown.focused().window == shown.control(kind="Edit", at=0).window
    shown.press("Cancel")
    shown.result()


def test_a_dialog_with_no_field_starts_on_its_default_button(desk):
    shown = Shown(desk, [Text("Words."), *OK_CANCEL])

    assert shown.focused().words == "OK"
    shown.press("Cancel")
    shown.result()


def test_it_starts_on_the_default_button_also_when_another_button_comes_first(desk):
    # Left to itself Windows starts a dialog on its first control that takes the keyboard.
    shown = Shown(desk, [Text("Words."), Button("more", "Recheck key", left=True), *OK_CANCEL])

    started_on = shown.focused().words
    shown.press("Cancel")
    shown.result()

    assert started_on == "OK"


# -- the keyboard ---------------------------------------------------------------------------------

def test_enter_in_a_field_presses_the_default_button(desk):
    shown = Shown(desk, [Edit("answer"), *OK_CANCEL])
    shown.type("typed")

    shown.key(drive.VK_RETURN)

    assert shown.result() == "ok" and shown.pressed == ["ok"]


def test_esc_presses_the_button_that_cancels(desk):
    shown = Shown(desk, [Edit("answer"), *OK_CANCEL])

    shown.key(drive.VK_ESCAPE)

    assert shown.result() == "no" and shown.pressed == ["no"]


def test_the_close_box_is_the_button_that_cancels(desk):
    shown = Shown(desk, [Edit("answer"), *OK_CANCEL])

    shown.close_box()

    assert shown.result() == "no" and shown.pressed == ["no"]


def test_esc_and_the_close_box_end_a_dialog_with_no_cancel_button_and_press_nothing(desk):
    by_esc = Shown(desk, [Text("Words."), Button("go", "Launch", default=True)])
    by_esc.key(drive.VK_ESCAPE)
    by_box = Shown(desk, [Text("Words."), Button("go", "Launch", default=True)])
    by_box.close_box()

    assert (by_esc.result(), by_esc.pressed) == (None, [])
    assert (by_box.result(), by_box.pressed) == (None, [])


def test_tab_goes_through_the_fields_and_the_buttons_in_the_order_they_are_shown(desk):
    shown = Shown(desk, [Edit("first"), Edit("second"), Button("more", "Recheck", left=True),
                         *OK_CANCEL])
    stops = [shown.focused()]

    for _ in range(4):
        shown.key(drive.VK_TAB)
        last = stops[-1]
        drive.wait_until(lambda: shown.focused().window != last.window)
        stops.append(shown.focused())
    shown.press("Cancel")
    shown.result()

    assert [(stop.kind, stop.words) for stop in stops] == [
        ("Edit", ""), ("Edit", ""), ("Button", "Recheck"), ("Button", "OK"), ("Button", "Cancel")]
    assert stops[0].window != stops[1].window


# -- choices --------------------------------------------------------------------------------------

ABOUT = ("What the first is, said in enough words that they do not fit on one line of a dialog "
         "that is as wide as these are.")
CHOICES = [Radio("a", "The first", on=True, about=ABOUT),
           Radio("b", "The second", about="What the second is."),
           Button("go", "Launch", default=True)]
FIRST, SECOND = "The first\n" + ABOUT, "The second\nWhat the second is."


def test_one_choice_is_on_and_the_function_that_answers_reads_which(desk):
    read = []

    def answer(dialog, id) -> None:
        read.append((dialog.on("a"), dialog.on("b")))
        dialog.close(id)

    shown = Shown(desk, CHOICES, answer)
    first, second = shown.control(FIRST), shown.control(SECOND)
    before = shown.do(lambda: (drive.is_on(first), drive.is_on(second)))
    shown.press("Launch")

    assert before == (True, False)
    assert shown.result() == "go" and read == [(True, False)]


def test_the_arrow_key_moves_the_choice_and_the_other_goes_off(desk):
    read = []

    def answer(dialog, id) -> None:
        read.append((dialog.on("a"), dialog.on("b")))
        dialog.close(id)

    shown = Shown(desk, CHOICES, answer)
    assert shown.focused().words == FIRST, "the dialog starts on the choice that is on"

    shown.key(drive.VK_DOWN)
    drive.wait_until(lambda: shown.do(lambda: drive.is_on(shown.control(SECOND))))
    assert shown.focused().words == SECOND and not shown.do(
        lambda: drive.is_on(shown.control(FIRST)))
    shown.key(drive.VK_UP)
    drive.wait_until(lambda: shown.do(lambda: drive.is_on(shown.control(FIRST))))
    shown.key(drive.VK_DOWN)
    drive.wait_until(lambda: shown.do(lambda: drive.is_on(shown.control(SECOND))))
    shown.key(drive.VK_RETURN)

    assert shown.result() == "go" and read == [(False, True)]


def test_a_choice_says_what_it_is_in_its_own_label_and_is_as_tall_as_its_words(desk):
    shown = Shown(desk, [Text("One line."), *CHOICES])

    line, first, second, launch = (shown.control("One line."), shown.control(FIRST),
                                   shown.control(SECOND), shown.control("Launch"))
    shown.press("Launch")
    shown.result()

    one = line.bottom - line.top
    assert first.kind == second.kind == "Button"
    assert second.bottom - second.top == 2 * one, "its name and one line of what it is"
    assert first.bottom - first.top >= 3 * one, "the longer one did not wrap"
    assert first.bottom <= second.top < second.bottom <= launch.top


def test_no_other_control_stands_between_two_choices(desk):
    # Windows moves the arrow keys through a group one control after the other.
    shown = Shown(desk, [Text("Pick one."), *CHOICES])

    kinds = [control.kind for control in shown.controls()]
    shown.press("Launch")
    shown.result()

    assert kinds == ["Static", "Button", "Button", "Button"]


def test_an_ampersand_in_the_words_of_a_button_or_a_choice_is_an_ampersand(desk):
    shown = Shown(desk, [Radio("a", "Wi-Fi & Bluetooth", on=True, about="This & that."),
                         Button("go", "Save & close", default=True)])

    words = [control.words for control in shown.controls()]
    shown.press("Save && close")
    shown.result()

    assert words == ["Wi-Fi && Bluetooth\nThis && that.", "Save && close"], (
        "doubled is how Windows is told that it is no underline")


# -- words ----------------------------------------------------------------------------------------

def test_a_status_line_is_empty_until_it_is_set_and_keeps_room_for_a_long_reason(desk):
    def answer(dialog, id) -> None:
        if id == "ok":
            dialog.set("why", "Access denied: the password is wrong. 4 attempt(s) left.")
        else:
            dialog.close(id)

    shown = Shown(desk, [Text("One line."), Edit("answer"), Status("why"), *OK_CANCEL], answer)
    line, status = shown.control("One line."), shown.control(kind="Static", at=1)
    shown.press("OK")
    drive.wait_until(lambda: shown.control(kind="Static", at=1).words != "")
    said = shown.control(kind="Static", at=1).words
    shown.press("Cancel")
    shown.result()

    assert status.words == ""
    assert said == "Access denied: the password is wrong. 4 attempt(s) left."
    assert status.bottom - status.top == 3 * (line.bottom - line.top), "room for three lines"


def test_the_status_line_is_in_the_warning_colour_and_other_words_are_not(desk):
    shown = Shown(desk, [Text("Plain words."), Status("why"), *OK_CANCEL])

    plain, status = shown.control("Plain words."), shown.control(kind="Static", at=1)
    colours = shown.do(lambda: (drive.colour_of_words(shown.window, plain),
                                drive.colour_of_words(shown.window, status)))
    shown.press("Cancel")
    shown.result()

    assert colours[1] == win32_dialog._WARNING == 0x001C2BC4
    assert colours[0] != colours[1]


def test_the_default_button_is_drawn_as_the_default_and_no_other_is(desk):
    shown = Shown(desk, [Text("Words."), Button("more", "Recheck", left=True), *OK_CANCEL])

    kinds = {control.words: control.style & 0xF for control in shown.controls()
             if control.kind == "Button"}
    shown.press("Cancel")
    shown.result()

    assert kinds == {"Recheck": win32_dialog.BS_PUSHBUTTON, "OK": win32_dialog.BS_DEFPUSHBUTTON,
                     "Cancel": win32_dialog.BS_PUSHBUTTON}


def test_a_long_text_wraps_inside_the_dialog_and_pushes_the_next_row_down(desk):
    long = ("Cyber Controller in a native desktop window: the single-window workspace. Choose the "
            "download for your operating system and processor, and check its system requirements.")
    shown = Shown(desk, [Text("Short."), Text(long), Text("After."), *OK_CANCEL])

    short, wrapped, after = (shown.control("Short."), shown.control(long), shown.control("After."))
    wide, _tall = shown.do(lambda: drive.inside_of(shown.window))
    shown.press("Cancel")
    shown.result()

    assert wrapped.bottom - wrapped.top >= 2 * (short.bottom - short.top), "it did not wrap"
    assert wrapped.right - wrapped.left <= wide
    assert after.top >= wrapped.bottom


def test_an_ampersand_in_words_is_an_ampersand(desk):
    shown = Shown(desk, [Text("Wi-Fi & Bluetooth"), *OK_CANCEL])

    words = shown.control(kind="Static")
    shown.press("Cancel")
    shown.result()

    assert words.words == "Wi-Fi & Bluetooth"
    assert words.style & win32_dialog.SS_NOPREFIX


def test_words_that_are_set_later_are_changed_in_their_place(desk):
    def answer(dialog, id) -> None:
        if id == "ok":
            dialog.set("key", "Physical key: not detected")
        else:
            dialog.close(id)

    shown = Shown(desk, [Text("Physical key: detected", id="key", lines=1), *OK_CANCEL], answer)
    shown.press("OK")
    drive.wait_until(lambda: shown.control(kind="Static").words == "Physical key: not detected")
    shown.press("Cancel")

    assert shown.result() == "no"


# -- buttons --------------------------------------------------------------------------------------

def test_buttons_stand_in_the_order_given_at_the_right_edge_and_one_can_stand_at_the_left(desk):
    shown = Shown(desk, [Text("Words."), Button("more", "Recheck key", left=True), *OK_CANCEL])

    recheck, ok, cancel = (shown.control("Recheck key"), shown.control("OK"),
                           shown.control("Cancel"))
    words = shown.control("Words.")
    shown.press("Cancel")
    shown.result()

    assert recheck.left == words.left, "at the left margin"
    assert recheck.right < ok.left < ok.right < cancel.left
    assert cancel.right == words.right, "the last button ends at the right margin"
    assert recheck.top == ok.top == cancel.top
    assert recheck.right - recheck.left >= ok.right - ok.left, "wide enough for its words"


def test_a_button_at_the_left_is_as_wide_as_its_words_need(desk):
    long = "Look for the physical key again"
    shown = Shown(desk, [Text("Words."), Button("more", long, left=True), *OK_CANCEL])

    more, ok = shown.control(long), shown.control("OK")
    shown.press("Cancel")
    shown.result()

    assert more.right - more.left > 1.5 * (ok.right - ok.left), "its words do not fit"
    assert more.right < ok.left, "and it still stands clear of the others"


def test_every_button_is_handed_to_the_function_that_answers_and_only_close_ends_the_dialog(desk):
    def answer(dialog, id) -> None:
        if id == "no":
            dialog.close(id)

    shown = Shown(desk, [Text("Words."), Button("more", "Recheck key", left=True), *OK_CANCEL],
                  answer)
    shown.press("Recheck key")
    shown.press("OK")
    drive.wait_until(lambda: shown.pressed == ["more", "ok"])
    still_there = not shown.running.done()
    shown.press("Cancel")

    assert still_there
    assert shown.result() == "no" and shown.pressed == ["more", "ok", "no"]


def test_an_error_in_the_function_that_answers_ends_the_dialog_and_is_raised(desk):
    def answer(dialog, id) -> None:
        raise RuntimeError("the answer went wrong")

    shown = Shown(desk, [Text("Words."), *OK_CANCEL], answer)
    shown.press("OK")

    with pytest.raises(RuntimeError, match="the answer went wrong"):
        shown.result()
    assert shown.gone(), "a dialog that nothing answers was left on the desktop"


@pytest.mark.parametrize("which", ["two defaults", "two cancels", "no choice on", "two choices on"])
def test_a_dialog_that_makes_no_sense_is_refused_before_anything_is_shown(desk, which):
    rows, reason = {
        "two defaults": ([Button("a", "A", default=True), Button("b", "B", default=True)],
                         "one default button"),
        "two cancels": ([Button("a", "A", cancel=True), Button("b", "B", cancel=True)],
                        "one button that cancels"),
        "no choice on": ([Radio("a", "A"), Radio("b", "B")], "exactly one choice"),
        "two choices on": ([Radio("a", "A", on=True), Radio("b", "B", on=True)],
                           "exactly one choice"),
    }[which]

    with pytest.raises(ValueError, match=reason):
        desk.call(lambda: win32_dialog.run(TITLE, rows, lambda dialog, id: None))
    assert TITLE not in [drive.text_of(window) for window in desk.call(desk.windows)]


def test_the_dialog_is_as_wide_as_it_is_asked_to_be(desk):
    narrow = Shown(desk, [Text("Words."), *OK_CANCEL], width=160)
    narrow_inside = narrow.do(lambda: drive.inside_of(narrow.window))
    narrow.press("Cancel")
    narrow.result()
    wide = Shown(desk, [Text("Words."), *OK_CANCEL], width=320)
    wide_inside = wide.do(lambda: drive.inside_of(wide.window))
    wide.press("Cancel")
    wide.result()

    assert wide_inside[0] == pytest.approx(2 * narrow_inside[0], abs=4)
    assert wide_inside[1] == narrow_inside[1]
