from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from tests.test_broadcast import _Bus
from tests.test_stop_all_during_macro_playback import _playing, _stopped_and_stop_line_followed
from tests.test_target_action_run import Bench


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def test_stop_all_from_the_desktop_broadcast_tab_stops_the_macro(bench, tmp_path, monkeypatch):
    pytest.importorskip("PyQt5.QtWidgets")
    from PyQt5.QtWidgets import QApplication, QMessageBox

    from src.ui.qt.broadcast_tab import BroadcastBar

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Yes))
    board, ended = _playing(bench, tmp_path)
    tab = BroadcastBar(BroadcastEngine(bench.dm, _Bus(), answer_seconds=0), bench.dm, _Bus())
    began = time.monotonic()

    tab._on_verb_clicked(BroadcastVerb.STOP_ALL)

    _stopped_and_stop_line_followed(board, ended, began)
    assert app is not None


def test_stop_from_the_desktop_ble_scan_stops_the_macro(bench, tmp_path):
    from src.ui.qt.ble_analyzer_tab import BleScanController

    board, ended = _playing(bench, tmp_path)
    began = time.monotonic()

    BleScanController(BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)).stop()

    _stopped_and_stop_line_followed(board, ended, began)
