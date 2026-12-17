"""The device manager and the flash engine the app starts with ask one owner of the desktop's
ports. A flash is refused a port the app holds open, and may have it once the app lets it go.

The connection is a stand-in: nothing opens a real port, and the flash writes nothing.
"""
from __future__ import annotations

import pytest

from src import app
from src.core import device_manager as dm_module
from src.core.flash_engine import _PortBusy
from src.models.device import Device
from tests.test_web_send_gate import FakeSerial


class _NoHotplug(dm_module.DeviceManager):
    """The app's own manager, without the watch for boards plugged in and out."""

    def start_hotplug(self, poll_interval: float = 2.0) -> None:
        pass

    def shutdown(self) -> None:
        pass


def test_the_app_s_flash_engine_is_refused_a_port_its_manager_holds_open(monkeypatch):
    monkeypatch.setattr(dm_module, "DeviceManager", _NoHotplug)
    monkeypatch.setattr(app.atexit, "register", lambda function: function)
    monkeypatch.setattr(dm_module, "SerialConnection",
                        lambda port, baud=115200, line_ending="\n", dtr=False:
                        FakeSerial(port, line_ending))
    dm, engine, *_rest = app._bootstrap()
    dm.add_device(Device(port="COM7", firmware="marauder"))
    dm.open_connection("COM7", owner="web")

    with pytest.raises(_PortBusy, match="Disconnect the serial connection first"):
        with engine._port_guard("COM7", "flash"):
            pytest.fail("A flash claimed a port the app holds open")

    dm.close_connection("COM7", owner="web")
    with engine._port_guard("COM7", "flash"):
        assert engine.is_port_busy("COM7")
    assert not engine.is_port_busy("COM7")
