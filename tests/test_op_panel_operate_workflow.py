"""OpPanel must use this console's bound _send so Start goes through the same safety checks as the
command grid.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _FakeConn:
    def __init__(self) -> None:
        self.writes: list = []

    def write(self, data: str) -> None:
        self.writes.append(data)


class _FakeDM:
    def __init__(self, dev, conn=None) -> None:
        self._dev = dev
        self._conn = conn

    def list_devices(self):
        return [self._dev]

    def get_device(self, port: str):
        return self._dev if self._dev.port == port else None

    def get_connection(self, port: str):
        return self._conn if (self._conn is not None and self._dev.port == port) else None


def _tab(dev, conn=None):
    from src.ui.qt.operate_tab import OperateTab

    tab = OperateTab(_FakeDM(dev, conn))
    tab._active_port = dev.port
    tab._grid_fw = ""
    tab._refresh()
    return tab


def _panel(ci, tab, **kw):
    from src.ui.qt.op_panel import OpPanel

    return OpPanel(ci, tab._send, **kw)


def test_oppanel_send_is_the_real_operate_tab_send(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev, _FakeConn())
    panel = _panel(CommandInfo("scan", "Recon", "Passive Wi-Fi AP scan"), tab)
    assert panel._send == tab._send
    assert panel._send.__self__ is tab


def test_oppanel_completes_a_safe_op_through_the_guarded_send(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo

    conn = _FakeConn()
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev, conn)
    panel = _panel(CommandInfo("scan", "Recon", "Passive Wi-Fi AP scan"), tab)
    panel.detail.start_requested.emit()
    assert conn.writes == ["scan"]


def test_oppanel_cannot_one_tap_an_offensive_op(qapp, monkeypatch):
    # Without a readiness callback Start is clickable. The send itself must still refuse an
    # unarmed device.
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    from src.ui.qt import operate_tab

    conn = _FakeConn()
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev, conn)
    ci = CommandInfo("evilportal", "Offensive", "rogue AP + captive portal", danger="lab-only")
    panel = _panel(ci, tab, arg="evilportal karma")

    panel.detail.start_requested.emit()
    assert conn.writes == []

    monkeypatch.setattr(operate_tab.safety, "should_confirm", lambda *a, **k: False)
    dev.arm_state = "armed"
    panel.detail.start_requested.emit()
    assert conn.writes == ["evilportal karma"]


def test_oppanel_ready_fn_gates_start_when_not_armed(qapp):
    # The readiness callback lets the panel explain the refusal before a click.
    from src.models.device import Device
    from src.protocols.base import CommandInfo

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev, _FakeConn())
    ci = CommandInfo("evilportal", "Offensive", "rogue AP + captive portal", danger="lab-only")

    def ready():
        armed = getattr(tab._active_device(), "arm_state", "") == "armed"
        return (armed, "" if armed else "arm to transmit")

    panel = _panel(ci, tab, ready_fn=ready)
    assert not panel.detail._btn.isEnabled()
    dev.arm_state = "armed"
    panel.refresh_ready()
    assert panel.detail._btn.isEnabled()
