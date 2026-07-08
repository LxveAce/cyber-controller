"""The Settings tab can stay open while other views change the loadout, mode or acknowledgments.
Saving must update only the fields the tab controls.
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


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    from src.config import settings as S
    path = tmp_path / "settings.json"
    monkeypatch.setattr(S, "SETTINGS_PATH", path)
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    return path


def test_settings_save_preserves_interface_and_acks(qapp, isolated_settings):
    from src.config import settings as S
    from src.config.settings import DEFAULTS, _deep_merge
    from src.ui.qt.settings_tab import SettingsTab

    S.save_settings({
        "interface": {"mode": "simple", "loadout": {
            "full_stack": False, "configured": True,
            "firmwares": ["marauder"], "hardware": ["esp32"]}},
        "_interface_mode_ack": True,
        "_disclaimer_ack": True,
    })

    tab = SettingsTab()
    gathered = tab._gather()
    assert gathered["interface"]["mode"] == "simple"
    assert gathered["interface"]["loadout"]["configured"] is True
    assert gathered["_interface_mode_ack"] is True
    assert gathered["_disclaimer_ack"] is True

    merged = _deep_merge(DEFAULTS, gathered)
    assert merged["interface"]["mode"] == "simple"
    assert "loadout" in merged["interface"]
    assert merged["_interface_mode_ack"] is True


def test_save_does_not_revert_a_concurrent_disk_write(qapp, isolated_settings):
    """Dismissing an update prompt can change settings on disk without triggering showEvent."""
    from src.config import settings as S
    from src.ui.qt.settings_tab import SettingsTab

    S.save_settings({"updates": {"enabled": True, "suppressed": False, "dismissed_version": ""}})

    tab = SettingsTab()   # snapshots the pre-suppression state on construct (no showEvent in tests)

    # Dismiss the update while the tab is still visible.
    cur = S.load_settings()
    cur["updates"]["suppressed"] = True
    cur["updates"]["dismissed_version"] = "v9.9.9"
    S.save_settings(cur)

    gathered = tab._gather()
    assert gathered["updates"]["suppressed"] is True
    assert gathered["updates"]["dismissed_version"] == "v9.9.9"
    assert gathered["updates"]["enabled"] is True
