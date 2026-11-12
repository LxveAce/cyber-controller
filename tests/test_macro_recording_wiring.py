"""A recording depends on the Devices tab forwarding each command it sends to MacroRecorder."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Conn:
    def __init__(self):
        self.line_ending = "\n"
        self.sent = []

    def write(self, s):
        self.sent.append(s)


def test_qt_devicetab_send_captures_into_recording(qapp, tmp_path, monkeypatch):
    from src.core import safety
    from src.core.device_manager import DeviceManager
    from src.core.macro_recorder import MacroRecorder
    from src.models.device import Device
    from src.ui.qt.device_tab import DeviceTab

    # A confirmation dialog would block the offscreen test.
    monkeypatch.setattr(safety, "should_confirm", lambda *a, **k: False)

    dm = DeviceManager()
    dm.add_device(Device(port="COM9", name="Marauder", firmware="marauder", connected=True))
    recorder = MacroRecorder(macros_dir=tmp_path)
    tab = DeviceTab(dm, recorder=recorder)
    tab._active_port = "COM9"
    tab._active_conn = _Conn()

    recorder.start_recording("COM9", protocol="marauder")
    for cmd in ("scanap", "stopscan", "sysinfo"):
        tab._cmd_input.setText(cmd)
        tab._on_send()
    macro = recorder.stop_recording(name="rec")

    assert tab._active_conn.sent == ["scanap", "stopscan", "sysinfo"], "commands must still reach the wire"
    assert [s.command for s in macro.steps] == ["scanap", "stopscan", "sysinfo"], (
        "each command sent from the Devices tab must be captured as a macro step"
    )


def test_qt_send_without_recorder_is_safe(qapp, tmp_path, monkeypatch):
    from src.core import safety
    from src.core.device_manager import DeviceManager
    from src.models.device import Device
    from src.ui.qt.device_tab import DeviceTab

    monkeypatch.setattr(safety, "should_confirm", lambda *a, **k: False)

    dm = DeviceManager()
    dm.add_device(Device(port="COM9", name="Marauder", firmware="marauder", connected=True))
    tab = DeviceTab(dm)
    tab._active_port = "COM9"
    tab._active_conn = _Conn()
    tab._cmd_input.setText("scanap")
    tab._on_send()

    assert tab._active_conn.sent == ["scanap"]
