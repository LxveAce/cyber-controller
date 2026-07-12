"""Scan checkpoints belong to one drive and firmware choices to one device. Manual sends must
report failures as well as successes. Returning to Settings must preserve unsaved edits.
"""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_flock_new_checkpoint_path_is_unique_per_scan(qapp, tmp_path, monkeypatch):
    from src.ui.qt.flock_heatmap_tab import FlockHeatmapTab

    tab = FlockHeatmapTab()
    monkeypatch.setattr(tab, "_flock_data_dir", lambda: str(tmp_path))

    p1 = tab._new_checkpoint_path()
    Path(p1).write_text("{}", encoding="utf-8")
    p2 = tab._new_checkpoint_path()

    assert p1 != p2
    assert Path(p1).name.startswith("live-drive-")
    # The Load dialog still uses this default filename.
    assert Path(tab._default_checkpoint_path()).name == "live-drive.geojson"


def test_firmware_combo_resyncs_to_selected_device(qapp):
    from types import SimpleNamespace

    from src.core.device_manager import DeviceManager
    from src.ui.qt.device_tab import DeviceTab

    tab = DeviceTab(DeviceManager())

    for i in range(tab._firmware_combo.count()):
        if "jammer" in tab._firmware_combo.itemText(i).lower():
            tab._firmware_combo.setCurrentIndex(i)
            break
    assert "jammer" in tab._firmware_combo.currentText().lower()

    # A firmware override belongs to the first device. The next one needs Auto-detect so it can
    # be identified again.
    tab._sync_firmware_combo_to(SimpleNamespace(firmware="marauder", firmware_forced=False))
    assert tab._firmware_combo.currentText() == "Auto-detect"
    tab._update_bj_panel()
    assert tab._bj_panel.isHidden()

    tab._sync_firmware_combo_to(SimpleNamespace(firmware="marauder", firmware_forced=True))
    assert "marauder" in tab._firmware_combo.currentText().lower()


def _network_tab(send_cmd, bus):
    from src.core.cross_comm import TargetPool
    from src.core.device_manager import DeviceManager
    from src.ui.qt.network_tab import NetworkTab

    return NetworkTab(DeviceManager(), TargetPool(), None, send_cmd, bus)


def test_network_device_cmd_publishes_failure(qapp, monkeypatch):
    from PyQt5.QtWidgets import QMessageBox

    from src.core.cross_comm import EventBus

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Yes))
    bus = EventBus()
    events: list = []
    bus.subscribe("action.executed", lambda topic, payload: events.append(payload))

    def _boom(port, cmd):
        raise RuntimeError("port busy")

    tab = _network_tab(_boom, bus)
    tab._run_device_cmd("COM5", "help")

    assert events, "a failed send must reach the Action History bus (was swallowed before)"
    assert events[-1]["status"] == "failed"
    assert events[-1]["port"] == "COM5"


def test_network_device_cmd_publishes_success(qapp, monkeypatch):
    from PyQt5.QtWidgets import QMessageBox

    from src.core.cross_comm import EventBus

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Yes))
    bus = EventBus()
    events: list = []
    bus.subscribe("action.executed", lambda topic, payload: events.append(payload))
    sent: list = []

    tab = _network_tab(lambda p, c: sent.append((p, c)), bus)
    tab._run_device_cmd("COM5", "help")

    assert sent == [("COM5", "help")]
    assert events and events[-1]["status"] == "sent"


def test_settings_showevent_preserves_unsaved_edits(qapp):
    from PyQt5.QtGui import QShowEvent
    from src.ui.qt.settings_tab import SettingsTab

    tab = SettingsTab()
    tab._vault_dir_edit.setText("/my/custom/vault")
    assert tab._dirty is True

    tab.showEvent(QShowEvent())
    assert tab._vault_dir_edit.text() == "/my/custom/vault"


def test_settings_showevent_reloads_when_clean(qapp, monkeypatch):
    from PyQt5.QtGui import QShowEvent
    from src.ui.qt.settings_tab import SettingsTab

    tab = SettingsTab()
    assert tab._dirty is False
    calls = {"n": 0}
    real = tab._load_into_ui
    monkeypatch.setattr(tab, "_load_into_ui", lambda s: (calls.__setitem__("n", calls["n"] + 1), real(s))[1])

    tab.showEvent(QShowEvent())
    assert calls["n"] == 1


def test_settings_save_clears_dirty(qapp, monkeypatch):
    import src.ui.qt.settings_tab as st
    from PyQt5.QtWidgets import QMessageBox
    from src.ui.qt.settings_tab import SettingsTab

    monkeypatch.setattr(st, "save_settings", lambda s: None)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))

    tab = SettingsTab()
    tab._vault_dir_edit.setText("/x")
    assert tab._dirty is True
    tab._on_save()
    assert tab._dirty is False
