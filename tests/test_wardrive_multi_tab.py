"""The tab displays snapshots from MultiWardriveController. These tests need no live ports."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.wardrive_multi_tab import WardriveMultiTab  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Dev:
    def __init__(self, port: str, fw: str) -> None:
        self.port = port
        self.firmware = fw


class _FakeDM:
    def __init__(self, devs) -> None:
        self._devs = [_Dev(p, f) for p, f in devs]

    def list_connected(self):
        return list(self._devs)


class _MutableDM(_FakeDM):
    """Device manager whose connected-board list can change between refreshes."""

    def set(self, devs) -> None:
        self._devs = [_Dev(p, f) for p, f in devs]


def test_lists_connected_boards(qapp):
    tab = WardriveMultiTab(device_manager=_FakeDM([("COM3", "marauder"), ("COM4", "")]))
    assert tab._board_list.count() == 2
    assert tab._checked_boards() == [("COM3", "marauder"), ("COM4", "")]


def test_checkboxes_filter_selection(qapp):
    tab = WardriveMultiTab(device_manager=_FakeDM([("COM3", "marauder"), ("COM4", "")]))
    tab._board_list.item(1).setCheckState(Qt.Unchecked)
    assert tab._checked_boards() == [("COM3", "marauder")]


def test_apply_snapshot_renders_status_table(qapp):
    tab = WardriveMultiTab(device_manager=_FakeDM([]))
    snap = {"running": True, "fix": "48.07, 11.51", "total_aps": 3,
            "boards": [{"port": "COM3", "firmware": "marauder", "aps": 2, "started": True},
                       {"port": "COM4", "firmware": "", "aps": 1, "started": True}]}
    tab._apply_snapshot(snap)
    t = tab._status_table
    assert t.rowCount() == 2
    assert t.item(0, 0).text() == "COM3" and t.item(0, 2).text() == "2"
    assert t.item(1, 1).text() == "(auto)"
    assert "Total APs: 3" in tab._total_label.text()
    assert "48.07, 11.51" in tab._total_label.text()


def test_apply_snapshot_surfaces_open_errors(qapp):
    # A board that fails to open never appears as started. The banner is the only explanation.
    tab = WardriveMultiTab(device_manager=_FakeDM([]))
    tab._apply_snapshot({"running": True, "fix": "No Fix", "total_aps": 0, "boards": [],
                         "errors": [("COM7", "could not open port 'COM7'")]})
    assert not tab._errors_label.isHidden()
    assert "COM7" in tab._errors_label.text()
    tab._apply_snapshot({"boards": [], "errors": []})
    assert tab._errors_label.isHidden()
    # Older snapshots can omit the errors key.
    tab._apply_snapshot({"boards": []})
    assert tab._errors_label.isHidden()


def test_start_guards_when_no_board_selected(qapp):
    tab = WardriveMultiTab(device_manager=_FakeDM([("COM3", "marauder")]))
    tab._board_list.item(0).setCheckState(Qt.Unchecked)
    tab._on_start()
    assert tab._controller is None
    assert "at least one board" in tab._total_label.text().lower()


def test_no_device_manager_is_safe(qapp):
    tab = WardriveMultiTab(device_manager=None)
    assert tab._board_list.count() == 1
    assert "No boards connected" in tab._board_list.item(0).text()
    assert tab._checked_boards() == []
    tab._on_start()
    assert tab._controller is None


def test_new_board_defaults_checked_after_refresh(qapp):
    dm = _MutableDM([("COM3", "marauder"), ("COM4", "")])
    tab = WardriveMultiTab(device_manager=dm)
    assert tab._checked_boards() == [("COM3", "marauder"), ("COM4", "")]

    dm.set([("COM3", "marauder"), ("COM4", ""), ("COM5", "ghostesp")])
    tab._refresh_boards()
    assert tab._board_list.count() == 3
    assert ("COM5", "ghostesp") in tab._checked_boards()


def test_unchecked_board_stays_unchecked_across_refresh(qapp):
    # Refresh must distinguish a new board from one the user unchecked.
    dm = _MutableDM([("COM3", "marauder"), ("COM4", "")])
    tab = WardriveMultiTab(device_manager=dm)
    tab._board_list.item(1).setCheckState(Qt.Unchecked)
    assert tab._checked_boards() == [("COM3", "marauder")]

    tab._refresh_boards()
    assert tab._checked_boards() == [("COM3", "marauder")]


def test_empty_board_list_shows_guidance_placeholder(qapp):
    tab = WardriveMultiTab(device_manager=_FakeDM([]))
    assert tab._board_list.count() == 1
    item = tab._board_list.item(0)
    assert "No boards connected" in item.text()
    assert item.flags() == Qt.NoItemFlags
    assert tab._checked_boards() == []


def test_placeholder_replaced_when_a_board_appears(qapp):
    dm = _MutableDM([])
    tab = WardriveMultiTab(device_manager=dm)
    assert tab._board_list.count() == 1 and tab._checked_boards() == []
    dm.set([("COM3", "marauder")])
    tab._refresh_boards()
    assert tab._board_list.count() == 1
    assert tab._checked_boards() == [("COM3", "marauder")]
