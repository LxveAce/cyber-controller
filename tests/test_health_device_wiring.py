from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.models.device import Device  # noqa: E402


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
    """SD detection can block window construction while PowerShell runs on Windows."""
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])


class _FakeConn:
    def __init__(self, connected: bool = True) -> None:
        self.is_connected = connected

    def disconnect(self) -> None:  # called by DeviceManager.shutdown on window close
        self.is_connected = False


def test_window_wires_health_monitor_to_device_manager(qapp, isolated_settings):
    from PyQt5.QtCore import QTimer

    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow

    bus = EventBus()
    dm = DeviceManager()
    win = CyberControllerWindow(dm, FlashEngine(), bus, TargetPool(bus))
    try:
        # Quiesce background activity so no thread/timer leaks into later tests.
        try:
            win._health.stop()
        except Exception:
            pass
        for t in win.findChildren(QTimer):
            t.stop()

        assert win._health.get_all_device_health() == {}

        # attach_connection fires the same event as a physical hotplug.
        dev = Device(port="COM_TEST", name="Test Board")
        dm.attach_connection(dev, _FakeConn(connected=True), owner="test")

        health = win._health.get_all_device_health()
        assert "COM_TEST" in health, (
            "the window must wire HealthMonitor to the DeviceManager so a connected "
            "device populates the Device Health table"
        )
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()
