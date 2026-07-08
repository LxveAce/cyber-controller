"""HaleHound OTA images contain only the app. Only a full merged image belongs at offset 0. The
release is mocked, so these tests cannot verify a flash on hardware.
"""
from __future__ import annotations

import pytest

flash_core = pytest.importorskip("src.core.flash_core")

# Names follow HaleHound's own label_suffix_rules convention: FULL = full merged image, OTA = update.
_ASSETS = [
    {"name": "HaleHound-CYD-v3.6.2-FULL.bin", "browser_download_url": "https://x/full"},
    {"name": "HaleHound-CYD-v3.6.2-OTA.bin", "browser_download_url": "https://x/ota"},
    {"name": "halehound-v355-release.png", "browser_download_url": "https://x/png"},
]


def _resolve(monkeypatch, assets):
    prof = flash_core.get_profile("halehound")
    assert prof.image_model == flash_core.IMAGE_MERGED
    monkeypatch.setattr(flash_core, "_github_latest", lambda u: ("v3.6.2", [dict(a) for a in assets]))
    _tag, out = prof.latest_release()
    return out


def test_halehound_excludes_the_ota_update_image(monkeypatch):
    out = _resolve(monkeypatch, _ASSETS)
    names = [a["name"] for a in out]
    assert not any("OTA" in n.upper() for n in names), f"OTA image must be excluded, got {names}"
    assert any("FULL" in n.upper() for n in names), f"FULL merged image must remain, got {names}"
    assert all(a.get("offset") == "0x0" and a.get("merged") is True for a in out), out


def test_halehound_lowercase_ota_also_excluded(monkeypatch):
    # The resolver compares filenames case-sensitively, so the profile needs both spellings.
    assets = [
        {"name": "halehound_full.bin", "browser_download_url": "https://x/full"},
        {"name": "halehound_ota.bin", "browser_download_url": "https://x/ota"},
    ]
    out = _resolve(monkeypatch, assets)
    assert [a["name"] for a in out] == ["halehound_full.bin"]


def test_halehound_plain_full_bin_still_resolves(monkeypatch):
    assets = [{"name": "HaleHound_FULL_merged.bin", "browser_download_url": "https://x/full"}]
    out = _resolve(monkeypatch, assets)
    assert len(out) == 1 and out[0].get("offset") == "0x0" and out[0].get("merged") is True
