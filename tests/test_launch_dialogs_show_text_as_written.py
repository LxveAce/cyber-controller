"""The unlock prompt and the interface chooser show every line they are given as written.

Both are Qt windows a launch reaches on Linux and macOS. Offscreen: neither is shown, and what the
gate says is stood in for, with a tag in every line.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication, QLabel  # noqa: E402

from src.ui import launcher  # noqa: E402
from src.ui.qt import access_gate_dialog as dialog  # noqa: E402

MARKUP = '<a href="file://no-such-host.invalid/s/a">open</a><img src=//no-such-host.invalid/s>'


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class TaggedUnlock:
    """A gate that asks for everything and says every line with a tag in it."""

    def __init__(self):
        self.asks = SimpleNamespace(policy="policy " + MARKUP, password=True, key=True,
                                    recovery=True)

    def key_line(self):
        return "key " + MARKUP, False

    def attempt(self, password, code):
        return SimpleNamespace(granted=False, message="refused " + MARKUP, over=False,
                               secret=None)


def _given(window):
    """The labels of *window* that hold a line it was given, by the line's first word."""
    return {label.text().split()[0]: label for label in window.findChildren(QLabel)
            if MARKUP in label.text()}


def test_the_unlock_prompt_shows_its_policy_key_and_refusal_lines_as_written(qapp, monkeypatch):
    monkeypatch.setattr(dialog, "Unlock", TaggedUnlock)
    shown = dialog._GateDialog()
    shown._pw_edit.setText("not the password")

    shown._attempt()

    given = _given(shown)
    assert sorted(given) == ["key", "policy", "refused"]
    for word, label in given.items():
        assert label.textFormat() == Qt.PlainText, word
        assert label.text() == f"{word} {MARKUP}"


def test_the_key_line_stays_as_written_when_it_is_read_again(qapp, monkeypatch):
    monkeypatch.setattr(dialog, "Unlock", TaggedUnlock)
    shown = dialog._GateDialog()

    shown._refresh_key()

    assert shown._key_label.textFormat() == Qt.PlainText
    assert shown._key_label.text() == "key " + MARKUP


def test_the_chooser_shows_each_description_as_written(qapp, monkeypatch):
    monkeypatch.setattr(launcher, "OPTIONS", [("desktop", "Desktop", "first " + MARKUP),
                                              ("web", "Web", "second " + MARKUP)])
    shown = launcher.LauncherDialog()

    given = _given(shown)
    assert sorted(given) == ["first", "second"]
    for word, label in given.items():
        assert label.textFormat() == Qt.PlainText, word
        assert label.text() == f"{word} {MARKUP}"
