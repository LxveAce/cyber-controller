from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_settings_tab_has_no_inert_crosscomm_toggles(qapp):
    from src.ui.qt.settings_tab import SettingsTab
    tab = SettingsTab()
    assert not hasattr(tab, "_auto_share_check"), "the inert Auto-share toggle must not exist"
    assert not hasattr(tab, "_dedup_check"), "the inert De-dup toggle must not exist"
    # The card itself remains (interface-mode hiding relies on it) but carries no consumed toggle key.
    assert getattr(tab, "_comm_card", None) is not None
    assert "cross_comm" not in tab._gather()
