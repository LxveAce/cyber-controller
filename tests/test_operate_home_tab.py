"""The shell owns the status bar, posture indicator and omnibar. Wrapping Home in another
PageLayout would duplicate them.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.page_layout import PageLayout  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def _quiesce(win):
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for t in win.findChildren(QTimer):
        t.stop()


@pytest.fixture
def win(qapp):
    w = _make_window()
    _quiesce(w)
    yield w
    try:
        w.close()
    except Exception:  # noqa: BLE001
        pass
    w.deleteLater()
    qapp.processEvents()


_EXPECTED_TABS = {"DEVICE", "HUNT", "OPERATE", "CRACK", "MAP", "Settings"}


def test_all_top_level_tabs_survive_the_reconcile(win):
    labels = {win._tabs.tabText(i) for i in range(win._tabs.count())}
    assert _EXPECTED_TABS <= labels, f"a tab was lost: missing {_EXPECTED_TABS - labels}"


def test_operate_home_tab_is_the_operate_home_directly(win):
    from src.ui.qt.operate_home import OperateHome
    assert isinstance(win._operate_home, OperateHome)
    assert not isinstance(win._operate_home, PageLayout)    # the frame wrapper is gone
    # P2.5: Operate Home is the launcher sub-view of the ONE OPERATE surface (the double-Operate died),
    # so it resolves inside _operate_surface, and focusing it via _show_subtab still works.
    assert win._operate_surface.indexOf(win._operate_home) >= 0
    win._show_subtab(win._operate_surface, win._operate_home)
    assert win._tabs.currentWidget() is win._operate_surface
    assert win._operate_surface.currentWidget() is win._operate_home
    assert not hasattr(win, "_oh_wifi") and not hasattr(win, "_oh_ble")


def test_no_stray_home_frame_or_binder(win):
    assert not hasattr(win, "_home_frame")
    assert not hasattr(win, "_home_binder")


def test_global_chrome_lives_once_on_the_app_shell(win):
    assert isinstance(win._app_shell, PageLayout)
    assert "armed" in win._app_shell._status
    assert win._app_shell._posture_lbl is not None


def test_operate_home_grid_navigates_domains(win):
    home = win._operate_home
    assert "gps" in home._grid.domain_keys() and "gps" in home._grid.roadmap_keys()
    seen: list[str] = []
    home.navigate_requested.connect(seen.append)
    home._grid.domain_selected.emit("wifi")
    assert seen == ["wifi"] and home.current_domain() is None
    assert home.domain_view("gps") is None
