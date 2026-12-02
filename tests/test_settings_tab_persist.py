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


def test_format_update_status_never_checked():
    from src.ui.qt.settings_tab import format_update_status
    s = format_update_status("1.8.0", {})
    assert "Current: v1.8.0" in s and "not checked yet" in s


def test_format_update_status_up_to_date():
    from src.ui.qt.settings_tab import format_update_status
    s = format_update_status(
        "1.8.0", {"last_check_iso": "2026-07-21T14:30:00+00:00", "last_seen_latest": "v1.8.0"})
    assert "last checked 2026-07-21 14:30:00+00:00" in s   # the display replaces 'T' with a space
    assert "up to date" in s


def test_format_update_status_flags_a_newer_release():
    from src.ui.qt.settings_tab import format_update_status
    s = format_update_status(
        "1.8.0", {"last_check_iso": "2026-07-21T00:00:00+00:00", "last_seen_latest": "v1.9.0"})
    assert "newer release available: v1.9.0" in s


@pytest.mark.parametrize("current, seen, expected", [
    ("2.1.0-beta.1", "v2.1.0-beta.2", "newer release available"),
    ("2.1.0-beta.2", "v2.1.0-beta.1", "up to date"),
    ("2.1.0-beta.2", "v2.1.0", "newer release available"),
    ("2.1.0", "v2.1.0-beta.2", "up to date"),
])
def test_format_update_status_orders_prereleases(current, seen, expected):
    from src.ui.qt.settings_tab import format_update_status

    assert expected in format_update_status(current, {"last_seen_latest": seen})


def test_settings_update_status_label_is_wired(qapp, isolated_settings):
    from src.config import settings as S
    from src.ui.qt.settings_tab import SettingsTab
    from src.version import __version__
    S.save_settings({"updates": {
        "enabled": True, "last_check_iso": "2026-07-21T14:30:00+00:00", "last_seen_latest": "v99.9.9"}})
    tab = SettingsTab()
    txt = tab._update_status_lbl.text()
    assert f"v{__version__}" in txt
    assert "newer release available: v99.9.9" in txt       # 99.9.9 is ahead of any real current version
