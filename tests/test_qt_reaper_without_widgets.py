from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from conftest import reap_qt_workers  # noqa: E402  (the reaper under test)
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])



def test_reaper_is_a_noop_without_worker_widgets(qapp):
    reap_qt_workers()
