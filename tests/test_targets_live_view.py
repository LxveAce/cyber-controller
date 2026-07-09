"""Live view filters recent sightings in the table. The shared pool keeps the whole session."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.models.target import Target, TargetType  # noqa: E402
from src.ui.qt.targets_tab import TargetsTab, _LIVE_VIEW_WINDOW_S  # noqa: E402


@pytest.fixture(scope="module")
def _app():
    app = QApplication.instance() or QApplication([])
    yield app


def _mk(mac: str, ssid: str, age_s: float) -> Target:
    seen = datetime.now(timezone.utc) - timedelta(seconds=age_s)
    return Target(
        target_type=TargetType.AP, mac=mac, ssid=ssid, rssi=-50, channel=6,
        timestamp=seen, last_seen=seen,
    )


def _visible(tab: TargetsTab) -> set[str]:
    return {
        tab._table.item(r, 1).text()
        for r in range(tab._table.rowCount())
        if not tab._table.isRowHidden(r)
    }


def test_live_view_toggle_filters_by_freshness(_app):
    bus = EventBus()
    pool = TargetPool(bus)
    tab = TargetsTab(pool, bus)

    pool.add(_mk("AA:AA:AA:AA:AA:01", "FreshNet", age_s=1))
    pool.add(_mk("AA:AA:AA:AA:AA:02", "StaleNet", age_s=_LIVE_VIEW_WINDOW_S + 60))
    tab._refresh()

    assert not tab._live_view.isChecked()
    assert _visible(tab) == {"FreshNet", "StaleNet"}

    tab._live_view.setChecked(True)
    assert _visible(tab) == {"FreshNet"}

    tab._live_view.setChecked(False)
    assert _visible(tab) == {"FreshNet", "StaleNet"}


def test_live_view_combines_with_search(_app):
    bus = EventBus()
    pool = TargetPool(bus)
    tab = TargetsTab(pool, bus)

    pool.add(_mk("BB:BB:BB:BB:BB:01", "AlphaFresh", age_s=1))
    pool.add(_mk("BB:BB:BB:BB:BB:02", "BravoFresh", age_s=1))
    pool.add(_mk("BB:BB:BB:BB:BB:03", "AlphaStale", age_s=_LIVE_VIEW_WINDOW_S + 60))
    tab._refresh()

    tab._live_view.setChecked(True)
    tab._search_input.setText("alpha")

    # Both names match the text filter. Only AlphaFresh is recent.
    assert _visible(tab) == {"AlphaFresh"}


def test_epoch_helper_handles_types():
    now = datetime.now(timezone.utc)
    assert abs(TargetsTab._epoch(now) - now.timestamp()) < 0.001
    assert TargetsTab._epoch(1234.5) == 1234.5
    assert TargetsTab._epoch(None) is None
    assert TargetsTab._epoch("not-a-time") is None


def test_export_csv_writes_whole_pool_ignoring_filters(_app, tmp_path):
    bus = EventBus()
    pool = TargetPool(bus)
    tab = TargetsTab(pool, bus)

    pool.add(_mk("CC:CC:CC:CC:CC:01", "FreshNet", age_s=1))
    pool.add(_mk("CC:CC:CC:CC:CC:02", "StaleNet", age_s=_LIVE_VIEW_WINDOW_S + 60))
    tab._refresh()

    # Export must include targets hidden by the view filter.
    tab._live_view.setChecked(True)
    tab._search_input.setText("fresh")
    assert _visible(tab) == {"FreshNet"}

    out = tmp_path / "targets.csv"
    n = tab.export_csv_to(str(out))
    assert n == 2
    body = out.read_text(encoding="utf-8")
    assert "FreshNet" in body and "StaleNet" in body
