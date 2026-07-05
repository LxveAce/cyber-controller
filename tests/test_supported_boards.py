"""Firmware tooltips list supported boards without changing the flash picker's labels."""
import glob
from pathlib import Path

from src.core.flash_engine import FirmwareProfile, supported_boards_text

_PROFILE_DIR = Path("src/config/profiles")


def _profile(stem: str) -> FirmwareProfile:
    return FirmwareProfile.from_file(_PROFILE_DIR / f"{stem}.json")


def test_lists_real_boards_with_chip():
    text = supported_boards_text(_profile("airtag_scanner"))
    assert text.startswith("Supported boards:")
    assert "ESP32 Generic (esp32)" in text
    assert "ESP32-S3 Generic (esp32s3)" in text
    assert text.count("•") >= 2


def test_empty_boards_returns_empty_string():
    assert supported_boards_text(_profile("custom")) == ""


def test_dedupes_and_handles_missing_fields():
    p = FirmwareProfile(boards=[
        {"name": "CYD", "chip": "esp32"},
        {"name": "CYD", "chip": "esp32"},
        {"name": "NoChip"},
        {"chip": "esp32s3"},
        {},
        "not-a-dict",
    ])
    text = supported_boards_text(p)
    assert text.count("CYD (esp32)") == 1
    assert "NoChip" in text
    assert "esp32s3" in text


def test_every_shipped_profile_is_safe():
    for fp in glob.glob(str(_PROFILE_DIR / "*.json")):
        out = supported_boards_text(FirmwareProfile.from_file(fp))
        assert isinstance(out, str)
