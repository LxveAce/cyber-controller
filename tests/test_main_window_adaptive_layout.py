"""Constructed profiles bypass the desktop window's minimum size so the shell can exercise compact
layouts. Offscreen widgets always report isVisible() as false, so these tests check isHidden().
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make_window():
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def test_apply_shell_layout_collapses_the_rail_on_compact(qapp):
    from src.ui.qt.layout_profile import layout_profile
    win = _make_window()
    try:
        assert win._main_splitter.count() == 1, "shell-only splitter (terminal is a rail surface now)"

        win._apply_shell_layout(layout_profile(1440, 900, dpi=96))
        assert not win._app_shell.collapsed

        win._apply_shell_layout(layout_profile(480, 800, dpi=96))
        assert win._app_shell.collapsed, "sidebar should fold to an icon rail on a compact canvas"

        win._apply_shell_layout(layout_profile(900, 700, dpi=96))
        assert not win._app_shell.collapsed
    finally:
        win.close()


def test_relayout_debounces_on_nav_mode(qapp):
    # Reapplying the same navigation mode on every resize would undo a manual collapse.
    win = _make_window()
    try:
        win._relayout_shell()
        first = win._last_nav_key
        assert first in ("sidebar", "rail", "bottombar")

        win._app_shell.set_collapsed(True)
        win._relayout_shell()
        assert win._last_nav_key == first
        assert win._app_shell.collapsed, "debounce: same-mode relayout must not fight the user"
    finally:
        win.close()


def test_touch_deck_collapses_to_rail(qapp):
    # At 800 by 480 a touch screen needs the icon rail even though the width is regular.
    from src.ui.qt.layout_profile import layout_profile
    win = _make_window()
    try:
        win._apply_shell_layout(layout_profile(800, 480, touch=True))
        assert win._app_shell.nav_mode == "rail", "the 800x480 touch deck renders the icon rail"
        assert win._app_shell.collapsed, "the 800x480 touch deck must fold to an icon rail"

        win._apply_shell_layout(layout_profile(800, 480, touch=False))
        assert win._app_shell.nav_mode == "sidebar", "a pointer window keeps the full sidebar"
        assert not win._app_shell.collapsed
    finally:
        win.close()

# Construction can trigger resizeEvent before _app_shell exists.


def test_operate_home_external_tiles_route_to_their_real_tabs(qapp):
    # Tools and Settings have no inline screen. The tiles must open Crack Lab and the Settings
    # tab.
    win = _make_window()
    try:
        win._operate_home.navigate_requested.emit("tools")
        assert win._tabs.currentWidget() is win._crack_surface
        assert win._crack_surface.currentWidget() is win._crack_lab_tab

        win._operate_home.navigate_requested.emit("settings")
        assert win._tabs.currentWidget() is win._settings_tab
    finally:
        win.close()
