"""The dashboard reuses live HealthTab and DeviceTab widgets. Offscreen tests leave the
serial port and monitor thread idle.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core.device_manager import DeviceManager  # noqa: E402
from src.ui.qt.device_dashboard import DeviceDashboard  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make():
    from src.core.health_monitor import HealthMonitor
    from src.ui.qt.device_tab import DeviceTab
    from src.ui.qt.health_tab import HealthTab
    dm = DeviceManager()
    health = HealthTab(HealthMonitor())   # No polling thread.
    dev = DeviceTab(dm)
    dash = DeviceDashboard(health, dev, cross_comm=None)
    return dash, health, dev


def test_rehomes_live_widgets_into_the_dashboard(qapp):
    dash, health, dev = _make()
    assert isinstance(dash, DeviceDashboard)
    assert dash.isAncestorOf(health._cpu_gauge)
    assert dash.isAncestorOf(dev._terminal)
    assert dash.isAncestorOf(dev._device_list)
    assert dash.isAncestorOf(dev._bj_panel)          # STOP must remain ungated after the move.


def test_selected_device_rendered_fresh_and_readable(qapp):
    # Selected Device needs separate widgets so its readouts can be styled independently.
    dash, _health, _dev = _make()
    assert dash.isAncestorOf(dash._sd_arm)
    assert dash._sd_arm.text()
    dash._render_selected_device()


def test_pumps_host_refreshes(qapp):
    # the hosts are headless, so the dashboard owns timers that pump their refresh (else widgets freeze)
    dash, _health, _dev = _make()
    assert dash._health_timer.interval() == 5000
    assert dash._dev_timer.interval() == 3000


def test_responsive_reflow_for_small_screens(qapp):
    # The three columns must stack on a narrow cyberdeck.
    from PyQt5.QtWidgets import QBoxLayout
    dash, _health, _dev = _make()
    dash._apply_responsive(1400)
    assert dash._stacked is False and dash._grid.direction() == QBoxLayout.LeftToRight
    dash._apply_responsive(400)
    assert dash._stacked is True and dash._grid.direction() == QBoxLayout.TopToBottom


def test_set_ui_mode_forwards_without_raising(qapp):
    dash, _health, _dev = _make()
    dash.set_ui_mode("simple")
    dash.set_ui_mode("pro")
