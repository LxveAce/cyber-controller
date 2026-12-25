from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PyQt5.QtWidgets")
    from PyQt5.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_apply_line_ending_follows_selected_firmware(qapp):
    from src.core.device_manager import DeviceManager
    from src.ui.qt.device_tab import DeviceTab

    class _Conn:
        line_ending = "\n"

    tab = DeviceTab(DeviceManager())
    tab._active_conn = _Conn()
    idx = next((i for i in range(tab._firmware_combo.count())
                if "flipper" in tab._firmware_combo.itemText(i).lower()), -1)
    assert idx >= 0, "Flipper should be a firmware choice"
    tab._firmware_combo.setCurrentIndex(idx)             # fires _update_bj_panel -> _apply_line_ending
    assert tab._active_conn.line_ending == "\r"
