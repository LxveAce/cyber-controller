"""The one way to show text that the app did not write in a Qt widget.

A QLabel, a QMessageBox, ``QTextEdit.append`` and a tooltip read their text as HTML when Qt
guesses that it is HTML, and HTML can make Qt open the files it names. A name a board printed
or a network sent is text, so it goes through here: as a string that is always read as HTML
and holds no element (``as_text``), as a piece of a line the app builds with its own tags
(``escaped``), or into a label or box that never reads markup (``plain`` and the boxes).
"""

from __future__ import annotations

import html
import re

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel, QMessageBox

_LINE_END = re.compile("\r\n|[\r\n\u2028\u2029]")


def as_text(value: object) -> str:
    """``str(value)`` for any Qt call that reads markup, shown as exactly its characters.

    ``<qt>`` makes Qt read the string as HTML every time, so its guess never decides, and the
    span keeps runs of spaces and tabs as they are.
    """
    escaped_text = _LINE_END.sub("<br>", html.escape(str(value)))
    return f'<qt><span style="white-space:pre-wrap">{escaped_text}</span></qt>'


def escaped(value: object) -> str:
    """``str(value)`` as a piece of a line that the app builds with its own markup.

    The line must start with the app's own tag, such as a coloured ``<span>``: that is what makes
    Qt read it as HTML. A line end becomes a space, so the piece never starts a line of its own.
    The piece stands only as the content of an element: inside a tag or an attribute, or in a
    ``<style>`` sheet, escaping does not stop a link, a tag or a style that loads a file.
    """
    return _LINE_END.sub(" ", html.escape(str(value)))


def plain(label: QLabel) -> QLabel:
    """Make *label* show its text as written, whatever it is given later, and return it."""
    label.setTextFormat(Qt.PlainText)
    return label


def box(icon: QMessageBox.Icon, parent, title: str, text: str,
        buttons=QMessageBox.Ok, default=QMessageBox.NoButton) -> QMessageBox:
    """A message box that shows *text* as written, with the buttons and default button that
    ``QMessageBox.warning`` and its kin would give it. It is made, not shown."""
    made = QMessageBox(icon, title, "", QMessageBox.NoButton, parent)
    made.setTextFormat(Qt.PlainText)
    made.setText(text)
    mask = int(QMessageBox.FirstButton)
    while mask <= int(QMessageBox.LastButton):
        if int(buttons) & mask:
            button = made.addButton(QMessageBox.StandardButton(mask))
            # Qt's own rule: the button asked for, else the first that accepts.
            wanted = (mask == int(default) if default != QMessageBox.NoButton
                      else made.buttonRole(button) == QMessageBox.AcceptRole)
            if wanted and made.defaultButton() is None:
                made.setDefaultButton(button)
        mask <<= 1
    return made


def _answer(shown: QMessageBox) -> QMessageBox.StandardButton:
    if shown.exec_() == -1:
        return QMessageBox.Cancel
    return shown.standardButton(shown.clickedButton())


def warn(parent, title: str, text: str, buttons=QMessageBox.Ok,
         default=QMessageBox.NoButton) -> QMessageBox.StandardButton:
    """``QMessageBox.warning``, with *text* shown as written."""
    return _answer(box(QMessageBox.Warning, parent, title, text, buttons, default))


def inform(parent, title: str, text: str, buttons=QMessageBox.Ok,
           default=QMessageBox.NoButton) -> QMessageBox.StandardButton:
    """``QMessageBox.information``, with *text* shown as written."""
    return _answer(box(QMessageBox.Information, parent, title, text, buttons, default))


def ask(parent, title: str, text: str, buttons=QMessageBox.Yes | QMessageBox.No,
        default=QMessageBox.NoButton) -> QMessageBox.StandardButton:
    """``QMessageBox.question``, with *text* shown as written."""
    return _answer(box(QMessageBox.Question, parent, title, text, buttons, default))


def critical(parent, title: str, text: str, buttons=QMessageBox.Ok,
             default=QMessageBox.NoButton) -> QMessageBox.StandardButton:
    """``QMessageBox.critical``, with *text* shown as written."""
    return _answer(box(QMessageBox.Critical, parent, title, text, buttons, default))
