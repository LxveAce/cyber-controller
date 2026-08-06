"""Transient notices belong in the shell toast. A second status bar would duplicate the shell's
controls.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QLabel  # noqa: E402

from src.ui.qt.page_layout import PageLayout  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_toast_shows_and_clears(qapp):
    p = PageLayout()
    assert p._toast_label.isHidden()
    p.toast("hi", timeout=0)
    assert not p._toast_label.isHidden()
    assert p._toast_label.text() == "hi"
    assert not p._toast_timer.isActive()
    p._clear_toast()
    assert p._toast_label.isHidden()


def test_toast_timeout_arms_the_autoclear_timer(qapp):
    p = PageLayout()
    p.toast("bye", timeout=3000)
    assert p._toast_timer.isActive()


def test_toast_level_tints_the_text(qapp):
    p = PageLayout()
    p.toast("boom", level="error")
    assert "#f85149" in p._toast_label.styleSheet()
    p.toast("ok", level="success")
    assert "#3fb950" in p._toast_label.styleSheet()


def test_add_status_widget_folds_into_the_shell_bar(qapp):
    p = PageLayout()
    before = p._status_bar_layout.count()
    w = QLabel("CPU 5%")
    p.add_status_widget(w)
    assert p._status_bar_layout.count() == before + 1
    assert p._status_bar_layout.itemAt(p._status_bar_layout.count() - 1).widget() is not w


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def test_window_keeps_status_alive_offbar_and_toasts(qapp):
    # Dashboard gauges already show system health. The refresh timer must still update the
    # hidden label for readers.
    win = _make_window()
    try:
        shell = win._app_shell
        bar = shell._status_bar_layout
        widgets = {bar.itemAt(i).widget() for i in range(bar.count())}
        assert win._status_label not in widgets
        assert win._mode_badge not in widgets
        assert win._status_label is not None and win._mode_badge is not None
        win.toast("action ran", timeout=0)
        assert shell._toast_label.text() == "action ran"
        assert not shell._toast_label.isHidden()
    finally:
        win.close()


def test_tab_notify_routes_to_window_toast(qapp):
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.targets_tab import TargetsTab

    bus = EventBus()
    tab = TargetsTab(TargetPool(bus), bus)
    seen = []

    class _Host:
        def toast(self, msg, level="info", timeout=4000):
            seen.append((msg, level, timeout))

    tab.window = lambda: _Host()   # type: ignore[assignment]
    tab._notify("heads up")
    assert seen == [("heads up", "info", 4000)]
