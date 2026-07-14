"""With nothing checked, Connect can safely choose a lone device. With multiple devices the user
must choose.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.main_window import CyberControllerWindow  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_resolve_checked_wins():
    r = CyberControllerWindow._resolve_pterm_connect_ports(["COM4"], ["COM4", "COM7"])
    assert r == (["COM4"], None)


def test_resolve_sole_device_when_nothing_checked():
    ports, msg = CyberControllerWindow._resolve_pterm_connect_ports([], ["COM4"])
    assert ports == ["COM4"]
    assert msg is None


def test_resolve_no_devices_gives_message():
    ports, msg = CyberControllerWindow._resolve_pterm_connect_ports([], [])
    assert ports == []
    assert msg and "No devices" in msg


def test_resolve_multiple_unchecked_stays_explicit():
    ports, msg = CyberControllerWindow._resolve_pterm_connect_ports([], ["COM4", "COM7"])
    assert ports == []
    assert msg and "tick" in msg.lower()


def _build_window(qapp):
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine

    dm = DeviceManager()
    win = CyberControllerWindow(dm, FlashEngine(), EventBus(), TargetPool())
    return win, dm


def test_pterm_connect_opens_sole_device_with_no_tick(qapp, monkeypatch):
    from src.models.device import Device

    win, dm = _build_window(qapp)
    try:
        dm.add_device(Device(port="COM_TESTA", name="Marauder", firmware="marauder"))

        opened: list[str] = []

        class _FakeConn:
            is_connected = True

            def on_line(self, cb):
                pass

        def _fake_open(port, baud=115200, owner=None):
            opened.append(port)
            return _FakeConn()

        monkeypatch.setattr(dm, "open_connection", _fake_open)

        win._pterm_refresh_ports()
        assert win._pterm_checked_ports() == []

        win._pterm_on_connect()

        assert opened == ["COM_TESTA"], "bottom-left Connect must open the sole device with no tick"
        assert "COM_TESTA" in win._pterm_conns
    finally:
        win.close()


def test_pterm_connect_multiple_unticked_opens_nothing(qapp, monkeypatch):
    from src.models.device import Device

    win, dm = _build_window(qapp)
    try:
        dm.add_device(Device(port="COM_TESTB", name="Marauder", firmware="marauder"))
        dm.add_device(Device(port="COM_TESTC", name="Flipper", firmware="flipper"))

        opened: list[str] = []
        monkeypatch.setattr(dm, "open_connection", lambda port, **kw: opened.append(port))

        win._pterm_refresh_ports()
        win._pterm_on_connect()

        assert opened == [], "with several devices and none ticked, Connect must not open any"
    finally:
        win.close()


def test_pterm_disconnect_gives_feedback_when_nothing_connected(qapp):
    """Give feedback even when there is nothing to disconnect."""
    win, _dm = _build_window(qapp)
    try:
        assert win._pterm_conns == {}
        win._pterm_on_disconnect()
        assert "No connected devices to disconnect" in win._pterm_output.toPlainText()
    finally:
        win.close()


# Connecting the only device leaves its box unchecked. Send then falls back to the connected
# ports.

def test_resolve_send_checked_and_connected_wins():
    r = CyberControllerWindow._resolve_pterm_send_targets(["COM4", "COM7"], ["COM4"])
    assert r == ["COM4"]


def test_resolve_send_falls_back_to_all_connected_when_none_ticked():
    assert CyberControllerWindow._resolve_pterm_send_targets([], ["COM4"]) == ["COM4"]
    both = CyberControllerWindow._resolve_pterm_send_targets([], ["COM4", "COM7"])
    assert both == ["COM4", "COM7"]


def test_resolve_send_empty_when_nothing_connected():
    assert CyberControllerWindow._resolve_pterm_send_targets([], []) == []
    assert CyberControllerWindow._resolve_pterm_send_targets(["COM4"], []) == []


def test_pterm_send_reaches_no_tick_connected_device(qapp, monkeypatch):
    from src.models.device import Device

    win, dm = _build_window(qapp)
    try:
        dm.add_device(Device(port="COM_TESTD", name="Marauder", firmware="marauder"))

        written: list[str] = []

        class _FakeConn:
            is_connected = True
            line_ending = "\n"

            def on_line(self, cb):
                pass

            def write(self, data):
                written.append(data)

        monkeypatch.setattr(dm, "open_connection", lambda port, **kw: _FakeConn())

        win._pterm_refresh_ports()
        win._pterm_on_connect()
        assert win._pterm_checked_ports() == []
        assert "COM_TESTD" in win._pterm_conns

        win._pterm_input.setText("reboot")
        win._pterm_on_send()

        assert written == ["reboot"], "Send must reach the no-tick-connected device"
        assert "connect a device first" not in win._pterm_output.toPlainText()
    finally:
        win.close()
