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
    assert merged["serial"]["timeout"] == S.DEFAULTS["serial"]["timeout"]


def test_load_settings_survives_null_section(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"serial": None, "ui": None}), encoding="utf-8")
    monkeypatch.setattr(S, "SETTINGS_PATH", path)
    loaded = S.load_settings()
    assert isinstance(loaded["serial"], dict)
    assert loaded["serial"]["default_baud"] == S.DEFAULTS["serial"]["default_baud"]
