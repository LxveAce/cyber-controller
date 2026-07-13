"""The pool publishes an event for each sighting. Rebuilding the whole table on each event makes
a scan quadratic on the GUI thread. Both tabs should batch visible updates and defer hidden
ones.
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


def _targets_tab():
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.targets_tab import TargetsTab

    return TargetsTab(TargetPool(), EventBus())


def _cross_comm_tab():
    from src.core.cross_comm import AutoRouter, EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.ui.qt.cross_comm_tab import CrossCommTab

    bus = EventBus()
    return CrossCommTab(bus, TargetPool(), AutoRouter(bus, lambda port, cmd: None), DeviceManager())


def test_targets_tab_coalesces_burst_into_one_refresh(qapp):
    tab = _targets_tab()
    tab.show()
    qapp.processEvents()

    calls = {"n": 0}
    tab._refresh = lambda: calls.__setitem__("n", calls["n"] + 1)

    for _ in range(50):
        tab._bus_callback("target.updated", {})
    qapp.processEvents()  # Deliver queued changes to the refresh timer.

    assert calls["n"] == 0
    assert tab._refresh_timer.isActive()

    tab._debounced_refresh()
    assert calls["n"] == 1


def test_targets_tab_defers_rebuild_while_hidden(qapp):
    from PyQt5.QtGui import QShowEvent
    tab = _targets_tab()
    tab.hide()
    calls = {"n": 0}
    tab._refresh = lambda: calls.__setitem__("n", calls["n"] + 1)

    tab._debounced_refresh()
    assert calls["n"] == 0

    tab.showEvent(QShowEvent())
    assert calls["n"] == 1


def test_cross_comm_tab_coalesces_burst_into_one_pool_refresh(qapp):
    tab = _cross_comm_tab()
    tab.show()
    qapp.processEvents()

    calls = {"n": 0}
    tab._refresh_pool = lambda: calls.__setitem__("n", calls["n"] + 1)

    for _ in range(50):
        tab._on_bus_event("target.updated", {"mac": "AA:BB", "ssid": "x"})

    assert calls["n"] == 0
    assert tab._pool_refresh_timer.isActive()

    tab._debounced_refresh_pool()
    assert calls["n"] == 1


def test_cross_comm_event_log_still_updates_per_event(qapp):
    # Only the table can batch updates. The log needs every event.
    tab = _cross_comm_tab()
    tab.show()
    qapp.processEvents()

    appended = {"n": 0}
    tab._append_event = lambda topic, payload: appended.__setitem__("n", appended["n"] + 1)

    for _ in range(5):
        tab._on_bus_event("target.updated", {"mac": "AA:BB"})

    assert appended["n"] == 5
