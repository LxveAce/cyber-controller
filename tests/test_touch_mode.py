"""A saved touch preference overrides runtime detection. Reset the process-wide override between
tests so layout choices stay independent.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt import touch_mode as TM  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _reset_touch_mode():
    TM.set_touch_mode("auto")
    yield
    TM.set_touch_mode("auto")


def test_override_forces_touch_active():
    TM.set_touch_mode("on")
    assert TM.touch_active() is True
    TM.set_touch_mode("off")
    assert TM.touch_active() is False


def test_bogus_mode_is_ignored():
    TM.set_touch_mode("on")
    TM.set_touch_mode("nonsense")
    assert TM.get_touch_mode() == "on"


def test_auto_falls_back_to_detection():
    TM.set_touch_mode("auto")
    # Auto delegates to the detector even on machines without touch input.
    assert TM.touch_active() == TM._has_touch_device()


def _maxcol(tab) -> int:
    g = tab._btn_grid
    return max((g.getItemPosition(j)[1] for j in range(g.count())), default=-1) + 1


def test_a_tab_relayout_uses_touch_active(qapp):
    # Reset the size-class cache because switching input modes leaves the width unchanged.
    from src.ui.qt.nodes_tab import NodesTab
    tab = NodesTab()
    TM.set_touch_mode("on")
    tab._last_nodes_size = None
    tab.resize(480, 800)
    qapp.processEvents()
    tab._relayout_nodes()
    assert _maxcol(tab) == 1
    TM.set_touch_mode("off")
    tab._last_nodes_size = None
    tab.resize(480, 800)
    qapp.processEvents()
    tab._relayout_nodes()
    assert _maxcol(tab) == 2


def test_settings_control_loads_and_persists_touch_mode(qapp):
    from src.ui.qt.settings_tab import SettingsTab
    tab = SettingsTab()
    tab._load_into_ui({"interface": {"mode": "pro", "touch_mode": "on"}})
    assert tab._touch_mode_combo.currentData() == "on"
    tab._touch_mode_combo.setCurrentIndex(tab._touch_mode_combo.findData("off"))
    assert TM.get_touch_mode() == "off"
    gathered = tab._gather()
    assert gathered["interface"]["touch_mode"] == "off"
    assert "mode" in gathered["interface"]
