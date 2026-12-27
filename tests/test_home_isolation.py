"""The suite must never read or write the developer's real home directory.

``conftest`` redirects the home before any ``src`` import. These checks fail if a module starts
computing a user-data path some other way, or if the redirect stops covering it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import TEST_HOME

from src.core.storage import paths


def _inside_test_home(path) -> bool:
    return Path(path).resolve().is_relative_to(TEST_HOME.resolve())


def test_home_directory_is_the_throwaway_one():
    assert _inside_test_home(Path.home())
    assert _inside_test_home(os.path.expanduser("~"))


# Keep the collected case IDs stable for callers that select one of these checks.
@pytest.mark.parametrize("places", [
    pytest.param(("gate",),
                 id="src.security.physical_key-_CONFIG_DIR"),
    pytest.param(("vault",),
                 id="src.security.vault-_DEFAULT_DIR"),
    pytest.param(("secure",),
                 id="src.security.secure_store-_DIR"),
    pytest.param(("web-secret", "web-auth"),
                 id="src.security.web_auth-_CONFIG_DIR"),
    pytest.param(("settings", "ruview-starts"),
                 id="src.config.settings-SETTINGS_DIR"),
    pytest.param(("captures", "recon", "drive", "sdr", "aircraft", "alerts", "uploads",
                  "qm-import"),
                 id="src.core.install-_CONFIG_DIR"),
    pytest.param(("macros",),
                 id="src.core.macro_recorder-_DEFAULT_MACROS_DIR"),
    pytest.param(("firmware-vault", "firmware-profiles", "logs", "tools", "qflipper", "wordlists",
                  "tile-cache", "os-writes", "os-images", "audit-trail"),
                 id="src.core.firmware_vault-_DEFAULT_VAULT_DIR"),
])
def test_user_data_paths_resolve_inside_the_throwaway_home(places, monkeypatch):
    monkeypatch.delenv("CC_CAPTURES_DIR", raising=False)
    assert _inside_test_home(paths.root())
    rows = {place.name: place for place in paths.PLACES}
    for name in places:
        assert _inside_test_home(getattr(paths, rows[name].kind)(name)), name


@pytest.mark.parametrize("module, getter", [
    ("src.security.vault", "_dir"),
    ("src.security.physical_key", "_config_path"),
    ("src.core.node_provision", "_lock_dir"),
    ("src.core.tool_installer", "default_tools_dir"),
    ("src.core.wordlist_manager", "default_wordlist_dir"),
    ("src.core.qflipper_tool", "default_qflipper_dir"),
    ("src.core.map_tiles", "default_cache_root"),
])
def test_data_locations_ignore_overrides_inherited_from_the_shell(module, getter):
    # These functions honour an environment variable. One left set in the shell that started the
    # run must not send the suite to a real folder.
    loaded = pytest.importorskip(module)
    assert _inside_test_home(getattr(loaded, getter)()), f"{module}.{getter}()"


def test_default_backup_and_tool_locations_stay_inside_the_throwaway_home(monkeypatch):
    from src.core import backup, tool_installer

    monkeypatch.delenv("CC_TOOLS_DIR", raising=False)
    assert _inside_test_home(backup.folder())
    assert _inside_test_home(tool_installer.default_tools_dir())


def test_what_a_flash_downloads_is_kept_inside_the_throwaway_home():
    from src.core import flash_core
    from src.core.backends import adb_backend

    assert _inside_test_home(flash_core.cache_dir())
    assert _inside_test_home(adb_backend.cache_dir())
