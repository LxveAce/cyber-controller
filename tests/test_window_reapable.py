"""Constructing a window starts workers even if a test never calls close(). The Qt reaper needs
shutdown() to join them before queued signals can reach destroyed widgets. These offscreen
tests use no serial ports or transmissions."""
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
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def test_window_exposes_shutdown(qapp):
    win = _make_window()
    try:
        assert callable(getattr(win, "shutdown", None))
    finally:
        win.close()


def test_reaper_stops_unclosed_windows_health_thread(qapp):
    from conftest import reap_qt_workers
    win = _make_window()
    assert win._health.is_running
    reap_qt_workers()
    assert not win._health.is_running
    win.close()


def test_shutdown_is_idempotent(qapp):
    win = _make_window()
    win.shutdown()
    win.shutdown()
    win.close()
