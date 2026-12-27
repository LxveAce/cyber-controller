"""Callers use .get() on each settings section. A null or non-object section needs its default
dictionary even when the rest of the file is valid.
"""

from __future__ import annotations

import json

import pytest

from src.config import settings as S


@pytest.mark.parametrize("junk", [None, 5, "x", [1, 2]])
def test_deep_merge_coerces_null_section_to_default(junk):
    merged = S._deep_merge(S.DEFAULTS, {"serial": junk})
    assert isinstance(merged["serial"], dict)
    assert merged["serial"]["default_baud"] == S.DEFAULTS["serial"]["default_baud"]


def test_deep_merge_still_merges_a_real_section():
    merged = S._deep_merge(S.DEFAULTS, {"serial": {"default_baud": 9600}})
    assert merged["serial"]["default_baud"] == 9600
    assert merged["serial"]["default_port"] == S.DEFAULTS["serial"]["default_port"]


def test_load_settings_survives_null_section(data_root):
    data_root.mkdir()
    path = data_root / "settings.json"
    path.write_text(json.dumps({"serial": None, "ui": None}), encoding="utf-8")
    loaded = S.load_settings()
    assert isinstance(loaded["serial"], dict)
    assert loaded["serial"]["default_baud"] == S.DEFAULTS["serial"]["default_baud"]


def test_save_settings_fsyncs_temp_file_before_replace(data_root, monkeypatch):
    """Atomic replacement alone doesn't flush data. A power loss could leave an empty settings
    file and reset every preference unless fsync runs before the rename.
    """
    import os

    fsynced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (fsynced.append(fd), real_fsync(fd))[1])

    replaced: dict[str, bool] = {"ok": False}
    real_replace = os.replace

    def tracking_replace(src, dst):
        assert fsynced, "temp file was not fsync'd before os.replace"
        replaced["ok"] = True
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", tracking_replace)

    S.save_settings({"serial": {"default_baud": 9600}})
    assert replaced["ok"] is True
    assert fsynced, "save_settings did not fsync the temp file"
    assert S.load_settings()["serial"]["default_baud"] == 9600
