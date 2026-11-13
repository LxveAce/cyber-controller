"""Wrong offsets leave the ROM unable to find the bootloader. Compare universal-flasher's
table with esptool for supported targets. No hardware or network access is needed.
"""
from __future__ import annotations

import pytest

from src.core import flash_core


@pytest.mark.parametrize("chip,offset", [
    ("esp32", "0x1000"),      # classic ESP32
    ("esp32s2", "0x1000"),
    ("esp32s3", "0x0"),
    ("esp32c2", "0x0"),
    ("esp32c3", "0x0"),
    ("esp32c6", "0x0"),
    ("esp32c61", "0x0"),
    ("esp32h2", "0x0"),
    ("esp32c5", "0x2000"),
    ("esp32p4", "0x2000"),
    ("esp32h4", "0x2000"),
    ("esp32h21", "0x0"),
    ("esp32e22", "0x0"),
    ("esp32s31", "0x2000"),
    ("esp8266", "0x0"),
])
def test_bootloader_offset_matches_esptool(chip, offset):
    assert flash_core._bootloader_offset(chip) == offset


def test_c5_p4_h4_never_treated_as_zero_offset():
    # The 0x2000 chips must never be resolved to 0x0 (that silently bricks boot).
    for chip in ("esp32c5", "esp32p4", "esp32h4"):
        assert chip not in flash_core._BOOTLOADER_0
        assert flash_core._bootloader_offset(chip) == "0x2000"


def test_c61_resolves_to_zero_not_classic_default():
    # C61 is a RISC-V part (0x0); it must not fall through to the 0x1000 classic default.
    assert "esp32c61" in flash_core._BOOTLOADER_0
    assert flash_core._bootloader_offset("esp32c61") == "0x0"


def test_unknown_chip_falls_back_to_classic_default():
    # Unlisted chips inherit the classic ESP32 and S2 offset.
    assert flash_core._bootloader_offset("esp32-does-not-exist") == "0x1000"


def test_every_family_esptool_has_is_given_the_place_esptool_gives_it():
    """The table above was written by hand, and three families that came later were missing
    from it. This one asks the installed esptool, for every family it has."""
    targets = pytest.importorskip("esptool.targets")
    families = {loader.CHIP_NAME.replace("-", "").lower(): loader.BOOTLOADER_FLASH_OFFSET
                for loader in vars(targets).values()
                if isinstance(loader, type) and getattr(loader, "IMAGE_CHIP_ID", None) is not None}

    assert len(families) >= 14, "esptool's families were not found"
    assert {chip: flash_core._bootloader_offset(chip) for chip in families} == {
        chip: hex(offset) for chip, offset in families.items()}
