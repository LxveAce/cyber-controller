"""Render each tab in the assembled window at all three size classes. Shared layout and
terminal interactions can escape isolated screen tests. Qt runs offscreen with no serial
traffic.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QTabWidget  # noqa: E402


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


def _leaf_tabs(tabw):
    """Recurse into nested tab widgets to reach each leaf screen."""
    for i in range(tabw.count()):
        w = tabw.widget(i)
        if isinstance(w, QTabWidget):
            yield from _leaf_tabs(w)
        else:
            yield w


# (w, h) per size class the resolver keys off: compact folds the shell, expanded is 3-col.
_SIZE_CLASSES = ((1440, 900), (900, 700), (480, 800))


def test_app_launch_render_resize_smoke(qapp):
    from src.ui.qt.layout_profile import layout_profile
    win = _make_window()
    try:
        leaves = list(_leaf_tabs(win._tabs))
        assert len(leaves) >= 12, f"expected the full screen set, walked only {len(leaves)}"

        for w, h in _SIZE_CLASSES:
            win._apply_shell_layout(layout_profile(w, h, dpi=96))
            win.resize(w, h)
            qapp.processEvents()
            shell_pm = win.grab()
            assert not shell_pm.isNull(), f"assembled window rendered null at {w}x{h}"

            for leaf in leaves:
                leaf.resize(w, max(240, h - 140))
                qapp.processEvents()
                pm = leaf.grab()
                assert not pm.isNull(), f"{type(leaf).__name__} rendered null at {w}x{h}"
    finally:
        win.close()
