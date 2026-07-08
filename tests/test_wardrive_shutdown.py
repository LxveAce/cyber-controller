"""Closing a tab mid-capture must stop the firmware scan, release the port and close the CSV.
Closing the window alone leaves the board scanning."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    import src.config.settings as S
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json")
    return S


@pytest.fixture(autouse=True)
def _no_blocking_sd_probe(monkeypatch):
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])


@pytest.fixture
def window(qapp, isolated_settings):
    from PyQt5.QtCore import QTimer

    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow

    bus = EventBus()
    win = CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for t in win.findChildren(QTimer):
        t.stop()
    yield win
    try:
        win.close()
    except Exception:  # noqa: BLE001
        pass
    win.deleteLater()
    qapp.processEvents()


def test_wardrive_shutdown_sends_stop_when_capturing(window):
    tab = window._wardrive_tab
    calls = []

    class _FakeWorker:
        def stop(self):
            calls.append("stop")

        def isRunning(self):  # noqa: N802
            return False

    tab._worker = _FakeWorker()
    tab._btn_stop.setEnabled(True)

    tab.shutdown()

    assert calls == ["stop"]
    assert not tab._btn_stop.isEnabled()


def test_wardrive_multi_shutdown_sends_stop_when_capturing(window):
    tab = window._wardrive_multi_tab
    calls = []

    class _FakeController:
        def stop(self):
            calls.append("stop")

        def snapshot(self):
            return {}

    tab._controller = _FakeController()
    tab._fh = None
    tab._btn_stop.setEnabled(True)

    tab.shutdown()

    assert calls == ["stop"]


def test_closeevent_shuts_down_both_wardrive_tabs(window):
    win = window
    stopped = []
    win._wardrive_tab.shutdown = lambda: stopped.append("wardrive")
    win._wardrive_multi_tab.shutdown = lambda: stopped.append("wardrive_multi")

    win.close()

    assert "wardrive" in stopped
    assert "wardrive_multi" in stopped
