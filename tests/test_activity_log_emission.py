from __future__ import annotations

import pytest
from PyQt5.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_activity_log_emit_shape_and_blank_drop(qapp):
    from src.core.activity_log import ActivityLog
    bus = ActivityLog()
    seen = []
    bus.line.connect(lambda s, lvl, t: seen.append((s, lvl, t)))
    bus.emit_line("flash", "")
    bus.emit_line("flash", "hello")
    bus.emit_line("crack", "bad", "nonsense")
    bus.emit_line("crack", "err", "error")
    assert seen == [("flash", "info", "hello"), ("crack", "info", "bad"), ("crack", "error", "err")]
