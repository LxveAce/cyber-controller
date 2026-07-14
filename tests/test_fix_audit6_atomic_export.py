"""A failed export must leave any existing file intact.
The tests use a temporary store without hardware or network access.
"""
from __future__ import annotations

import json
import os

import pytest


def test_atomic_write_text_preserves_prior_file_on_write_failure(monkeypatch, tmp_path):
    from src.core import wardrive

    dest = tmp_path / "export.csv"
    dest.write_text("PRIOR GOOD EXPORT\n", encoding="utf-8")

    # Simulate disk failure after opening the temporary file but before replacement.
    real_replace = os.replace

    def _boom(_src, _dst):
        raise OSError("ENOSPC: no space left on device")

    monkeypatch.setattr(wardrive.os, "replace", _boom)
    with pytest.raises(OSError):
        wardrive._atomic_write_text(str(dest), "NEW CONTENT THAT FAILS TO LAND\n")

    assert dest.read_text(encoding="utf-8") == "PRIOR GOOD EXPORT\n", "prior file must survive"
    leftovers = [p for p in os.listdir(tmp_path) if p.startswith(".cc-export-")]
    assert leftovers == [], f"temp file leaked on failure: {leftovers}"
    monkeypatch.setattr(wardrive.os, "replace", real_replace)


def test_atomic_write_text_writes_content_and_replaces(tmp_path):
    from src.core import wardrive

    dest = tmp_path / "out.txt"
    dest.write_text("old", encoding="utf-8")
    wardrive._atomic_write_text(str(dest), "brand new content")
    assert dest.read_text(encoding="utf-8") == "brand new content"
    assert [p for p in os.listdir(tmp_path) if p.startswith(".cc-export-")] == []


class _FakeTarget:
    class _T:
        def __init__(self, v):
            self.value = v

    def __init__(self, ssid):
        self.target_type = self._T("ap")
        self.ssid = ssid
        self.mac = "aa:bb:cc:dd:ee:ff"
        self.rssi = -52
        self.channel = 6
        self.device_source = "marauder"
        self.encryption = "WPA2"
        self.vendor = "TestVendor"
        self.timestamp = None
        self.last_seen = None


def test_export_targets_csv_is_atomic_and_correct(tmp_path):
    from src.core import target_export

    dest = tmp_path / "targets.csv"
    dest.write_text("STALE", encoding="utf-8")
    n = target_export.export_targets_csv([_FakeTarget("HomeNet")], str(dest))
    assert n == 1
    body = dest.read_text(encoding="utf-8")
    assert body.startswith(",".join(target_export.TARGET_CSV_COLUMNS))
    assert "HomeNet" in body and "STALE" not in body
    assert [p for p in os.listdir(tmp_path) if p.startswith(".cc-export-")] == []


def test_export_targets_csv_failure_keeps_prior(monkeypatch, tmp_path):
    from src.core import target_export, wardrive

    dest = tmp_path / "targets.csv"
    dest.write_text("PRIOR TARGETS EXPORT\n", encoding="utf-8")
    monkeypatch.setattr(wardrive.os, "replace",
                        lambda _s, _d: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        target_export.export_targets_csv([_FakeTarget("X")], str(dest))
    assert dest.read_text(encoding="utf-8") == "PRIOR TARGETS EXPORT\n"


def test_export_captures_json_is_atomic_and_valid(tmp_path):
    from src.core import capture_export

    class _Cap:
        def to_dict(self):
            return {"ssid": "Net", "bssid": "aa:bb:cc:dd:ee:ff"}

    dest = tmp_path / "caps.json"
    dest.write_text("NOT JSON", encoding="utf-8")
    n = capture_export.export_captures_json([_Cap()], str(dest))
    assert n == 1
    parsed = json.loads(dest.read_text(encoding="utf-8"))
    assert parsed == [{"ssid": "Net", "bssid": "aa:bb:cc:dd:ee:ff"}]
    assert [p for p in os.listdir(tmp_path) if p.startswith(".cc-export-")] == []
