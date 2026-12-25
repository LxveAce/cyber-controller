from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PyQt5.QtWidgets")
    from PyQt5.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_devices_tab_surfaces_capabilities(qapp):
    from src.core.device_manager import DeviceManager
    from src.ui.qt.device_tab import DeviceTab
    tab = DeviceTab(DeviceManager())
    txt = tab._caps_label.text().lower()
    assert "capabilities" in txt and "wifi" in txt and "deauth" in txt


def test_network_tab_is_honest_about_no_command_channel(qapp):
    # Explain why stream and web-controlled devices have no text commands. The Network tab gets
    # that distinction from Device.driver_type.
    from src.core.device_manager import DeviceManager
    from src.models.device import Device
    from src.ui.qt.network_tab import NetworkTab
    tab = NetworkTab(DeviceManager())

    mesh_note = tab._device_actions(Device(port="COM_M", firmware="meshtastic"))[0][0].lower()
    assert "stream" in mesh_note

    jam_note = tab._device_actions(Device(port="COM_J", firmware="bluejammer"))[0][0].lower()
    assert "web ui" in jam_note

    # A text CLI can have an empty catalog too.
    plain = tab._device_actions(Device(port="COM_G", firmware="generic"))[0][0].lower()
    assert "stream" not in plain and "web ui" not in plain
