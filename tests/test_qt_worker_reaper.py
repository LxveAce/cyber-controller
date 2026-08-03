"""FlashTab starts a variant loader during construction. If a test leaves the tab open, Qt can
abort when the widget is collected with its worker still running. The fixture must join that
worker first.
"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from conftest import reap_qt_workers  # noqa: E402  (the reaper under test)
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_reaper_joins_a_leaked_construction_worker(qapp, monkeypatch):
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt import flash_tab as FT

    # Simulate a slow fetch without contacting the network.
    monkeypatch.setattr(FlashEngine, "list_variants", lambda self, p: (time.sleep(0.4) or []))

    tab = FT.FlashTab(DeviceManager(), FlashEngine())
    running = [w for w in tab._bg_workers if w.isRunning()]
    assert running, "a construction-started _VariantLoader QThread should be running (the leak)"

    reap_qt_workers()

    assert not any(w.isRunning() for w in running), "the reaper must JOIN the leaked worker thread"
    # The tab was never closed, so only the fixture could have joined the worker.


def test_reaper_is_a_noop_without_worker_widgets(qapp):
    reap_qt_workers()
