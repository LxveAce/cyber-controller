"""Bruce 1.17 supplies the names except for synthetic xk404, esp32c5 and C6
examples where the release lacks a matching fragment. Sky-Spy has no release.
"""

import pytest

from src.core.flash_core import get_profile

BRUCE: dict[str, str] = {
    "Bruce-esp32-s3-devkitc-1.bin": "esp32s3",
    "Bruce-seeedstudio-xiao-esp32s3.bin": "esp32s3",
    "Bruce-elecrow-advance-35-s3.bin": "esp32s3",
    "Bruce-m5stack-cardputer.bin": "esp32s3",
    "Bruce-m5stack-sticks3.bin": "esp32s3",
    "Bruce-m5stack-cores3.bin": "esp32s3",
    "Bruce-m5stack-dinmeter.bin": "esp32s3",
    "Bruce-smoochiee-board.bin": "esp32s3",
    "Bruce-reaper.bin": "esp32s3",
    "Bruce-xk404.bin": "esp32s3",
    "Bruce-ES3C28P.bin": "esp32s3",
    "Bruce-lilygo-t-embed.bin": "esp32s3",
    "Bruce-lilygo-t-deck.bin": "esp32s3",
    "Bruce-lilygo-t-watch-s3.bin": "esp32s3",
    "Bruce-lilygo-t-hmi.bin": "esp32s3",
    "Bruce-lilygo-t-lora-pager.bin": "esp32s3",
    "Bruce-lilygo-t-display-s3.bin": "esp32s3",
    "Bruce-esp32-c5.bin": "esp32c5",
    "Bruce-esp32c5.bin": "esp32c5",
    "Bruce-nm-cyd-c5.bin": "esp32c5",
    "Bruce-waveshare-c5-35.bin": "esp32c5",
    "Bruce-esp32-c6.bin": "esp32c6",
    "Bruce-esp32c6.bin": "esp32c6",
    "Bruce-arduino-nesso-n1.bin": "esp32c6",
    "Bruce-board-c6.bin": "esp32c6",
    "Bruce-m5stack-core2.bin": "esp32",
}


def _builds(monkeypatch, profile_id, names):
    assets = [{"name": name, "browser_download_url": f"https://example.invalid/{name}"} for name in names]
    monkeypatch.setattr("src.core.flash_core._github_latest", lambda url: ("v1", assets))
    _, builds = get_profile(profile_id).latest_release()
    return {build["name"]: build["chip"] for build in builds}


def test_bruce_build_chips(monkeypatch):
    assert _builds(monkeypatch, "bruce", BRUCE) == BRUCE


def test_sky_spy_c5(monkeypatch):
    assert _builds(monkeypatch, "sky-spy", ["Sky-Spy_XIAO_C5.bin"]) == {"Sky-Spy_XIAO_C5.bin": "esp32c5"}


def test_ghostesp_boot_files_are_not_a_build(monkeypatch):
    names = ["boot_app0.bin", "bootloader.bin", "partitions.bin"]
    assert _builds(monkeypatch, "ghostesp", names) == {}


@pytest.mark.parametrize("profile_id", ["momentum", "unleashed"])
@pytest.mark.parametrize("archive", ["sdk.tgz", "scripts.tgz"])
def test_flipper_development_archives_are_not_updates(monkeypatch, profile_id, archive):
    assert _builds(monkeypatch, profile_id, [archive]) == {}
