"""Rebuilding a target from table cells loses its scan index. The context menu needs the pooled
target to resolve actions that require an index.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QMenu  # noqa: E402
from PyQt5.QtCore import QPoint  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_context_menu_resolves_against_pooled_target_with_index(qapp, monkeypatch):
    from src.core.cross_comm import TargetPool, EventBus
    from src.core.action_resolver import ActionResolver
    from src.core.device_manager import DeviceManager
    from src.models.target import Target, TargetType
    from src.ui.qt.targets_tab import TargetsTab

    dm = DeviceManager()
    bus = EventBus()
    pool = TargetPool(bus)
    pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, ssid="Net",
                    channel=6, rssi=-40, device_source="COM8", extra={"index": 3}))

    tab = TargetsTab(pool, bus, dm, ActionResolver(dm))
    tab._refresh()
    assert tab._table.rowCount() >= 1

    captured = {}
    monkeypatch.setattr(tab._resolver, "resolve", lambda t: captured.setdefault("t", t) or {})
    # Use the MAC cell directly so the test doesn't depend on pixel positions.
    mac_item = tab._table.item(0, 2)
    monkeypatch.setattr(tab._table, "itemAt", lambda pos: mac_item)
    # Resolution finishes before the modal menu opens. Stub exec_ to avoid blocking.
    monkeypatch.setattr(QMenu, "exec_", lambda *a, **k: None)

    tab._on_context_menu(QPoint(0, 0))

    assert captured.get("t") is not None, "resolver.resolve was not called"
    assert captured["t"].extra.get("index") == 3, "must resolve against the pooled target (with index)"
