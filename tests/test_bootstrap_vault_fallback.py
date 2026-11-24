"""Firmware downloads share a store. Startup must leave the vault folder alone because a
missing drive or invalid parent could prevent the first window from opening. A fake manager
avoids port enumeration and hot-plug monitoring.
"""
from __future__ import annotations

import pytest

from src import app
from src.core import device_manager, firmware_vault


class InertDeviceManager:
    def start_hotplug(self):
        pass

    def shutdown(self):
        pass


@pytest.mark.parametrize("shape", ["under-a-regular-file", "a folder that can be made"])
def test_start_up_makes_no_firmware_vault(monkeypatch, tmp_path, shape):
    default = tmp_path / "default-vault"
    stored = tmp_path / "chosen" / "firmware"
    if shape == "under-a-regular-file":
        (tmp_path / "afile").write_text("x", encoding="ascii")
        stored = tmp_path / "afile" / "firmware"
    monkeypatch.setattr(device_manager, "DeviceManager", InertDeviceManager)
    monkeypatch.setattr(app.atexit, "register", lambda function: function)
    monkeypatch.setattr(firmware_vault, "_DEFAULT_VAULT_DIR", default)
    monkeypatch.setattr(firmware_vault, "configured_vault_dir", lambda: stored)

    made = app._bootstrap()

    assert len(made) == 7, "the device manager, engine, bus, pool, health, macros and log"
    assert not default.exists() and not stored.exists()
