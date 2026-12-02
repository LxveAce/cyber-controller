"""Text the app did not write is shown in Qt as its characters, and never opens what it names.

Offscreen. No window is shown and no box waits for a click. A document that would load a
resource asks a stand-in that writes the name down and gives nothing back, so nothing is opened
even when the code under test is wrong.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtGui import QImage, QPainter, QTextDocument  # noqa: E402
from PyQt5.QtWidgets import QApplication, QLabel, QMessageBox, QWidget  # noqa: E402

from src.ui.qt import plain_text  # noqa: E402
from src.ui.qt.plain_text import escaped, plain  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class CountingDocument(QTextDocument):
    """Writes down every resource it is asked for and gives nothing back."""

    def __init__(self):
        super().__init__()
        self.asked = []

    def loadResource(self, kind, name):  # noqa: N802 (Qt name)
        self.asked.append(name.toString())
        return None


def _shown(html_text):
    """The document *html_text* makes, and what it asked for while parsed and when laid out."""
    document = CountingDocument()
    document.setHtml(html_text)
    at_parse = list(document.asked)
    document.setTextWidth(320)
    document.size()
    image = QImage(320, 120, QImage.Format_ARGB32)
    painter = QPainter(image)
    document.drawContents(painter)
    painter.end()
    return document, at_parse


def test_a_name_inside_a_line_of_the_apps_own_markup_stays_text(qapp):
    value = "<img src=//no-such-host.invalid/s/a>"
    document, _ = _shown(f"<span style='color:#8b949e'>[target]</span> {escaped(value)}")

    assert "<img" not in document.toHtml()
    assert document.asked == []
    assert document.toPlainText() == f"[target] {value}"


@pytest.mark.parametrize("end", ["\r\n", "\r", "\n", "\u2028", "\u2029"])
def test_a_piece_of_a_line_never_starts_a_line_of_its_own(end):
    assert escaped(f"a{end}<b>") == "a &lt;b&gt;"


def test_a_label_made_plain_stays_plain(qapp):
    label = QLabel()

    assert plain(label) is label
    assert label.textFormat() == Qt.PlainText


# The boxes.

LINK = '<a href="file://no-such-host.invalid/s/a">open me</a>'


def _label_of(box):
    return box.findChild(QLabel, "qt_msgbox_label")


def test_a_box_shows_its_text_as_written_and_a_link_in_it_is_no_link(qapp):
    made = plain_text.box(QMessageBox.Warning, None, "Cyber Controller", LINK)

    assert made.textFormat() == Qt.PlainText
    assert made.text() == LINK
    assert _label_of(made).textFormat() == Qt.PlainText
    assert _label_of(made).text() == LINK


def _names(made):
    return {made.standardButton(button) for button in made.buttons()}


def test_a_box_has_the_buttons_and_the_default_button_asked_for(qapp):
    made = plain_text.box(QMessageBox.Question, None, "t", "x",
                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)

    assert _names(made) == {QMessageBox.Yes, QMessageBox.No}
    assert made.defaultButton() is made.button(QMessageBox.No)


def test_a_box_without_a_default_button_takes_the_first_that_accepts_as_qt_does(qapp):
    made = plain_text.box(QMessageBox.Question, None, "t", "x",
                          QMessageBox.Cancel | QMessageBox.Save | QMessageBox.Discard)

    assert made.defaultButton() is made.button(QMessageBox.Save)


def test_of_two_buttons_that_accept_the_first_is_the_default_as_qt_makes_it(qapp):
    made = plain_text.box(QMessageBox.Question, None, "t", "x",
                          QMessageBox.Ok | QMessageBox.Save)

    assert made.defaultButton() is made.button(QMessageBox.Ok)


def test_a_box_takes_the_last_kind_of_button_qt_has(qapp):
    made = plain_text.box(QMessageBox.Question, None, "t", "x",
                          QMessageBox.Ok | QMessageBox.RestoreDefaults)

    assert _names(made) == {QMessageBox.Ok, QMessageBox.RestoreDefaults}


def test_a_box_is_made_over_the_window_it_is_given(qapp):
    window = QWidget()

    made = plain_text.box(QMessageBox.Warning, window, "t", "x")

    assert made.parent() is window


@pytest.fixture
def clicks(monkeypatch):
    """No box is shown: each one is written down and the button named is clicked on it."""
    shown = []
    press = {"button": QMessageBox.Ok, "result": 0}

    def exec_(self):
        shown.append(self)
        if press["button"] is not None:
            self.button(press["button"]).click()
        return press["result"]

    monkeypatch.setattr(QMessageBox, "exec_", exec_)
    return shown, press


@pytest.mark.parametrize("name, icon, buttons", [
    ("warn", QMessageBox.Warning, {QMessageBox.Ok}),
    ("inform", QMessageBox.Information, {QMessageBox.Ok}),
    ("ask", QMessageBox.Question, {QMessageBox.Yes, QMessageBox.No}),
    ("critical", QMessageBox.Critical, {QMessageBox.Ok}),
])
def test_each_box_answers_with_the_button_pressed_and_shows_its_text_as_written(
        qapp, clicks, name, icon, buttons):
    shown, press = clicks
    press["button"] = sorted(buttons)[0]

    answer = getattr(plain_text, name)(None, "Cyber Controller", LINK)

    (made,) = shown
    assert answer == press["button"]
    assert made.icon() == icon
    assert made.textFormat() == Qt.PlainText and made.text() == LINK
    assert made.windowTitle() == "Cyber Controller"
    assert _names(made) == buttons


def test_a_box_given_buttons_and_a_default_keeps_them(qapp, clicks):
    shown, press = clicks
    press["button"] = QMessageBox.No

    answer = plain_text.ask(None, "t", "x", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)

    assert answer == QMessageBox.No
    assert shown[0].defaultButton() is shown[0].button(QMessageBox.No)


def test_a_box_closed_without_a_button_answers_as_qt_does(qapp, clicks):
    _shown_boxes, press = clicks
    press.update(button=None, result=-1)

    assert plain_text.warn(None, "t", "x") == QMessageBox.Cancel
