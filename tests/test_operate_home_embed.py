"""The shell routes Home tiles to the existing analyzers in HUNT."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.ui.qt.main_window import CyberControllerWindow  # noqa: E402
from src.ui.qt.operate_home import OperateHome  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


# Build a fresh window because its constructor queries drives using this test's stub.
@pytest.fixture
def window(qapp):
    return CyberControllerWindow(DeviceManager(), FlashEngine(), EventBus(), TargetPool())


def _tab_labels(win):
    return [win._tabs.tabText(i) for i in range(win._tabs.count())]


def test_operate_home_tab_is_embedded_additively(window):
    labels = _tab_labels(window)
    assert "OPERATE" in labels
    # The shell still constructs Home but opens OPERATE on the console.
    assert window._operate_surface.widget(0) is window._operate_action
    for existing in ("DEVICE", "HUNT", "OPERATE", "CRACK", "MAP", "Settings"):
        assert existing in labels


def test_operate_home_has_no_duplicate_analyzers(window):
    assert isinstance(window._operate_home, OperateHome)
    assert not hasattr(window, "_oh_wifi") and not hasattr(window, "_oh_ble")
    assert window._operate_home.domain_view("wifi") is None
    assert window._operate_home.domain_view("ble") is None


def test_operate_home_wifi_tile_navigates_to_the_real_analyzer(window):
    if window._wifi_analyzer is None:
        pytest.skip("no Wi-Fi analyzer in this build")
    window._operate_home._grid.domain_selected.emit("wifi")
    assert window._hunt_surface.currentWidget() is window._wifi_analyzer


def test_the_one_real_wifi_analyzer_is_fed_by_the_shared_tap(window):
    sig = getattr(window, "_wifi_event_signal", None)
    if sig is None or window._wifi_analyzer is None:
        pytest.skip("Wi-Fi analyzer tap not wired in this construction")
    window._wifi_analyzer.set_clock(lambda: 5000.0)
    sig.wifi_event.emit("COM4", "ap_found",
                        {"bssid": "aa:bb:cc:dd:ee:09", "ssid": "Z", "rssi": -55,
                         "encryption": "WPA2"})
    window._wifi_analyzer._refresh()
    assert window._wifi_analyzer._table.rowCount() >= 1
