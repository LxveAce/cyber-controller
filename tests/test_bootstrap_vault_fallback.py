"""Start-up survives a stored firmware folder that can no longer be created.

The firmware vault is built before any window exists, so a folder on a drive that is gone, or
under something that is now a regular file, used to stop the app with nothing on screen. The
device manager is a double: no hot-plug thread starts and no port is enumerated.
"""
from __future__ import annotations

import logging
import os
import string
import sys

import pytest

from src import app
from src.core import device_manager, firmware_vault


class InertDeviceManager:
    def start_hotplug(self):
        pass

    def shutdown(self):
        pass


@pytest.fixture
def bootstrap(monkeypatch, tmp_path):
    default = tmp_path / "default-vault"
    monkeypatch.setattr(device_manager, "DeviceManager", InertDeviceManager)
    monkeypatch.setattr(app.atexit, "register", lambda function: function)
    monkeypatch.setattr(firmware_vault, "_DEFAULT_VAULT_DIR", default)

    def run(stored):
        monkeypatch.setattr(firmware_vault, "configured_vault_dir", lambda: stored)
        return app._bootstrap()[4]

    return run, default


def _unusable(shape, tmp_path):
    if shape == "under-a-regular-file":
        blocker = tmp_path / "afile"
        blocker.write_text("x", encoding="ascii")
        return blocker / "firmware"
    if sys.platform != "win32":
        pytest.skip("drive letters are a Windows shape")
    free = next((c for c in reversed(string.ascii_uppercase) if not os.path.exists(f"{c}:\\")),
                None)
    if free is None:
        pytest.skip("every drive letter exists on this machine")
    return type(tmp_path)(f"{free}:\\cc-vault-probe\\firmware")


@pytest.mark.parametrize("shape", ["under-a-regular-file", "missing-drive"])
def test_unusable_stored_folder_falls_back_to_the_default(bootstrap, tmp_path, caplog, shape):
    run, default = bootstrap
    stored = _unusable(shape, tmp_path)
    caplog.set_level(logging.WARNING)
    vault = run(stored)
    assert vault.vault_dir == default and default.is_dir()
    assert vault.list_cached() == {}, "the vault on the default folder works"
    warned = [r.getMessage() for r in caplog.records
              if r.levelno == logging.WARNING and str(stored) in r.getMessage()]
    assert len(warned) == 1, "one warning names the folder that could not be used"
    assert str(default) in warned[0], "and says which folder is used instead"


def test_usable_stored_folder_is_kept(bootstrap, tmp_path, caplog):
    run, default = bootstrap
    stored = tmp_path / "chosen" / "firmware"
    caplog.set_level(logging.WARNING)
    vault = run(stored)
    assert vault.vault_dir == stored and stored.is_dir()
    assert not default.exists()
    assert not [r for r in caplog.records if "firmware folder" in r.getMessage()]
