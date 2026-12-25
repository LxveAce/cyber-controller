from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from conftest import reap_qt_workers  # noqa: E402  (the reaper under test)
from PyQt5.QtWidgets import QApplication  # noqa: E402


def test_reaper_is_a_noop_without_worker_widgets():
    app = QApplication.instance() or QApplication([])
    reap_qt_workers()
    assert QApplication.instance() is app
