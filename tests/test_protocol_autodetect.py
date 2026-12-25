from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")



def test_detected_protocol_name_from_firmware_field():
    from src.ui.qt.device_tab import DeviceTab

    dev = SimpleNamespace(firmware="ghostesp", fw_banner="")
    assert DeviceTab._detected_protocol_name(dev) == "ghost-esp"

    dev2 = SimpleNamespace(firmware="Bruce", fw_banner="")
    assert DeviceTab._detected_protocol_name(dev2) == "bruce"


def test_detected_protocol_name_from_banner_fallback():
    from src.ui.qt.device_tab import DeviceTab

    dev = SimpleNamespace(firmware="", fw_banner="GhostESP v1.4.2 ready")
    assert DeviceTab._detected_protocol_name(dev) == "ghost-esp"


def test_detected_protocol_name_none_when_undetected():
    from src.ui.qt.device_tab import DeviceTab

    assert DeviceTab._detected_protocol_name(None) is None
    assert DeviceTab._detected_protocol_name(SimpleNamespace(firmware="", fw_banner="")) is None
    assert DeviceTab._detected_protocol_name(
        SimpleNamespace(firmware="", fw_banner="boot ok, heap 200000")
    ) is None
