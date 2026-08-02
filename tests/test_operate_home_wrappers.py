"""Home can offer dangerous commands. Its shortcuts must use the console's arm and confirmation
checks, including when called directly.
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
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(data)


class _FakeDM:
    def __init__(self, dev, conn=None):
        self._dev, self._conn = dev, conn

    def list_devices(self):
        return [self._dev]

    def get_device(self, port):
        return self._dev if self._dev.port == port else None

    def get_connection(self, port):
        return self._conn if (self._conn is not None and self._dev.port == port) else None


def _tab(dev, conn=None):
    from src.ui.qt.operate_tab import OperateTab
    tab = OperateTab(_FakeDM(dev, conn))
    tab._active_port = dev.port
    tab._grid_fw = ""
    tab._refresh()
    return tab


def test_run_curated_fires_a_safe_verb_through_the_guard(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    conn = _FakeConn()
    tab = _tab(Device(port="COM23", firmware="lxveos", connected=True), conn)
    tab.run_curated(CommandInfo("scan", "Recon", "scan"))
    assert conn.writes == ["scan"]


def test_run_curated_builds_the_arg_string(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    conn = _FakeConn()
    tab = _tab(Device(port="COM23", firmware="marauder", connected=True), conn)
    tab.run_curated(CommandInfo("channel", "WiFi"), arg="6")
    assert conn.writes == ["channel 6"]


def test_run_curated_dangerous_verb_still_hits_tx_hard_block(qapp, monkeypatch):
    # THE guard regression: a dangerous verb, not-armed arming firmware -> NOTHING; armed -> the SAME
    # verb lands. Home's one-tap never bypasses the safety floor, even for offensive verbs.
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    from src.ui.qt import operate_tab
    conn = _FakeConn()
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev, conn)
    ci = CommandInfo("evilportal", "Offensive", "rogue AP", danger="lab-only")
    tab.run_curated(ci)
    assert conn.writes == []
    monkeypatch.setattr(operate_tab.safety, "should_confirm", lambda *a, **k: False)
    dev.arm_state = "armed"
    tab.run_curated(ci)
    assert conn.writes == ["evilportal"]


def test_ready_for_returns_a_callable_tuple(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev, _FakeConn())
    ready = tab.ready_for(CommandInfo("evilportal", "Offensive", danger="lab-only"))
    assert callable(ready)
    ok, reason = ready()
    assert ok is False and reason == "arm to transmit"
    assert tab.ready_for(CommandInfo("scan", "Recon"))()[0] is True


def test_ready_for_disconnected(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    tab = _tab(Device(port="COM23", firmware="lxveos", connected=False), None)
    ok, reason = tab.ready_for(CommandInfo("scan", "Recon"))()
    assert ok is False and "connect" in reason


def test_safe_state_disarms_through_the_guard(qapp):
    from src.models.device import Device
    conn = _FakeConn()
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "armed"
    tab = _tab(dev, conn)
    tab.safe_state()
    assert conn.writes == ["disarm"]
