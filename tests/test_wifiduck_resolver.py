"""WiFiDuck v1.1.0 ships images for three chips. The ESP8266 profile must exclude the ATSAMD21
binary even though it has the same suffix. The filter is case-sensitive, so keep the original
asset names. These tests mock the network and cannot verify hardware."""
from __future__ import annotations

import pytest

flash_core = pytest.importorskip("src.core.flash_core")

# The actual SpacehuhnTech/WiFiDuck v1.1.0 release assets, verified against the GitHub API.
_ASSETS = [
    {"name": "dstike_wifi_duck_atmega32u4_v1.1.0.hex", "browser_download_url": "https://x/atmega-hex"},
    {"name": "dstike_wifi_duck_esp8266_v1.1.0.bin", "browser_download_url": "https://x/dstike-esp"},
    {"name": "malduino_w_atsamd21_v1.1.0.bin", "browser_download_url": "https://x/samd-bin"},
    {"name": "malduino_w_atsamd21_v1.1.0.uf2", "browser_download_url": "https://x/samd-uf2"},
    {"name": "malduino_w_esp8266_v1.1.0.bin", "browser_download_url": "https://x/malduino-esp"},
]


def _resolve(monkeypatch, assets):
    prof = flash_core.get_profile("wifi_duck")
    assert prof.image_model == flash_core.IMAGE_MERGED
    monkeypatch.setattr(flash_core, "_github_latest", lambda u: ("v1.1.0", [dict(a) for a in assets]))
    _tag, out = prof.latest_release()
    return out


def test_wifiduck_selects_only_the_two_esp8266_bins(monkeypatch):
    out = _resolve(monkeypatch, _ASSETS)
    names = sorted(a["name"] for a in out)
    assert names == [
        "dstike_wifi_duck_esp8266_v1.1.0.bin",
        "malduino_w_esp8266_v1.1.0.bin",
    ], names
    assert all(a.get("chip") == "esp8266" for a in out), out
    assert all(a.get("offset") == "0x0" and a.get("merged") is True for a in out), out


def test_wifiduck_never_offers_a_non_esp8266_asset(monkeypatch):
    out = _resolve(monkeypatch, _ASSETS)
    assert not any("atsamd21" in a["name"].lower() for a in out), out
    assert not any("atmega" in a["name"].lower() for a in out), out
    assert not any(a["name"].endswith((".hex", ".uf2")) for a in out), out
