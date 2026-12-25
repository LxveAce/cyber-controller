"""The unlock warning's Enter key is tested without showing a window."""

from src.ui import dialogs
from src.ui.native import gate_dialog, win32_dialog
from src.ui.native.win32_dialog import Button
from src.ui.qtshell import access_gate_dialog, plain_text


def test_native_warning_enter_chooses_not_now(monkeypatch):
    shown = []

    def run(_title, rows, _pressed):
        shown.extend(row for row in rows if isinstance(row, Button))
        return next(row.id for row in shown if row.default)

    monkeypatch.setattr(win32_dialog, "run", run)

    assert gate_dialog.ask_native("Warning") is False
    assert [(row.id, row.default, row.cancel) for row in shown] == [
        ("yes", False, False), ("later", True, True)]


def test_qt_warning_enter_chooses_not_now(monkeypatch):
    class Box:
        def __init__(self):
            self.buttons = []
            self.default = None

        def addButton(self, words, role):
            button = (words, role)
            self.buttons.append(button)
            return button

        def setDefaultButton(self, button):
            self.default = button

        def exec_(self):
            self.clicked = self.default

        def clickedButton(self):
            return self.clicked

    asked = Box()
    monkeypatch.setattr(plain_text, "box", lambda *_args: asked)

    assert access_gate_dialog.ask_after_unlock("Warning") is False
    assert asked.buttons[0][0] == "Yes, go on without a recovery code"
    assert asked.default[0] == "Not now"


def test_dialog_router_uses_the_native_warning_on_windows(monkeypatch):
    seen = []
    monkeypatch.setattr(dialogs.sys, "platform", "win32")
    monkeypatch.setattr(gate_dialog, "ask_native", lambda words, _yes: seen.append(words) or False)

    assert dialogs.ask_after_unlock("Warning") is False
    assert seen == ["Warning"]
