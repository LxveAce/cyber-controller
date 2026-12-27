"""The firmware cache shares the downloads store. The Vault Directory setting still needs to
resolve to a validated path.
"""

from __future__ import annotations

from pathlib import Path

from src.core import firmware_vault as fv
from src.core.storage import paths


def test_configured_vault_dir_reads_setting(monkeypatch, tmp_path):
    target = tmp_path / "custom_fw"
    # load_settings is imported lazily inside configured_vault_dir, so patch it on the source module.
    import src.config.settings as st
    monkeypatch.setattr(st, "load_settings", lambda: {"vault": {"dir": str(target)}})
    assert fv.configured_vault_dir() == target


def test_configured_vault_dir_blank_falls_back_to_default(monkeypatch):
    import src.config.settings as st
    monkeypatch.setattr(st, "load_settings", lambda: {"vault": {"dir": "   "}})
    assert fv.configured_vault_dir() == paths.dir("firmware-vault")


def test_default_setting_matches_real_vault_dir(monkeypatch):
    from src.config.settings import DEFAULTS
    assert Path(DEFAULTS["vault"]["dir"]).expanduser() == paths.dir("firmware-vault")
