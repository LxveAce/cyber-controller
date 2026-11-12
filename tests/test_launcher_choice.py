"""The interface chooser: what its two choices say, and what closing it means.

Qt is doubled. No application object is created and no dialog is shown.
"""
from __future__ import annotations

import types

import pytest

pytest.importorskip("PyQt5")

from src.ui import launcher


class FakeDialog:
    """Launch records the checked choice and accepts. Closing the dialog records nothing."""

    launched: str | None = None

    def __init__(self):
        self.selected_ui = None

    def exec_(self):
        self.selected_ui = type(self).launched


@pytest.fixture
def chooser(monkeypatch):
    monkeypatch.setattr(launcher, "QApplication",
                        types.SimpleNamespace(instance=lambda: object()))
    monkeypatch.setattr(launcher, "LauncherDialog", FakeDialog)
    monkeypatch.setattr(FakeDialog, "launched", None)
    return FakeDialog


def test_closing_the_chooser_returns_quit(chooser):
    assert launcher.select_ui() == "quit"


@pytest.mark.parametrize("choice", ["desktop", "web"])
def test_launch_returns_the_checked_interface(chooser, monkeypatch, choice):
    monkeypatch.setattr(chooser, "launched", choice)
    assert launcher.select_ui() == choice


def _description(key):
    (text,) = [description for option, _label, description in launcher.OPTIONS if option == key]
    return text


def test_web_choice_says_it_opens_in_the_browser_on_this_computer():
    assert "in the browser on this computer" in _description("web")


def test_web_choice_names_what_another_device_needs():
    text = _description("web")
    for needed in ("--host 0.0.0.0", "CC_WEB_ALLOW_LAN=1", "CC_WEB_ALLOW_DEV_SERVER=1"):
        assert needed in text


def test_web_choice_makes_no_promise_about_the_network():
    text = _description("web").lower()
    for promise in ("your lan", "over your network", "phone", "headless"):
        assert promise not in text


def test_the_two_choices_are_the_two_interfaces():
    assert [option for option, _label, _description in launcher.OPTIONS] == ["desktop", "web"]
