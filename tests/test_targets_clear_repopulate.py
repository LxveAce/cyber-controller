from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.models.target import Target, TargetType  # noqa: E402
from src.ui.qt.targets_tab import TargetsTab  # noqa: E402


@pytest.fixture(scope="module")
def _app():
    app = QApplication.instance() or QApplication([])
    yield app


def test_targets_tab_clear_hint_is_intentional_then_repopulates(_app):
    bus = EventBus()
    pool = TargetPool(bus)
    tab = TargetsTab(pool, bus)

    def _ap(mac: str, ssid: str) -> Target:
        return Target(target_type=TargetType.AP, mac=mac, ssid=ssid, rssi=-50, channel=6)

    assert tab._empty_hint.text() == tab._HINT_NEVER_SCANNED
    assert not tab._cleared_empty

    pool.add(_ap("AA:AA:AA:AA:AA:01", "HomeNet"))
    tab._refresh()
    assert tab._table.rowCount() == 1
    # isHidden() reflects the setVisible() call regardless of top-level show state (offscreen).
    assert tab._empty_hint.isHidden()

    pool.clear()
    assert tab._cleared_empty
    tab._refresh()
    assert tab._table.rowCount() == 0
    assert not tab._empty_hint.isHidden()
    assert tab._empty_hint.text() == tab._HINT_AFTER_CLEAR

    pool.add(_ap("AA:AA:AA:AA:AA:01", "HomeNet"))
    assert not tab._cleared_empty
    tab._refresh()
    assert tab._table.rowCount() == 1
    assert tab._empty_hint.isHidden()
