"""The provisioner chooses the bootloader offset by exact chip name. A spelling mismatch can
leave the board unable to boot despite a successful build. Normalize known aliases and reject
unknown chips before provisioning.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.suicide_setup import SuicideConfig, _canon_chip, build


def test_canon_chip_maps_branding_and_shorthand_variants():
    # Espressif spells the part ESP32-S3.
    assert _canon_chip("ESP32-S3") == "esp32s3"
    assert _canon_chip("esp32-s3") == "esp32s3"
    assert _canon_chip("ESP32S3") == "esp32s3"
    assert _canon_chip("  esp32_s3 ") == "esp32s3"
    assert _canon_chip("s3") == "esp32s3"          # bare-suffix shorthand
    assert _canon_chip("C3") == "esp32c3"
    assert _canon_chip("ESP32-C6") == "esp32c6"
    assert _canon_chip("H2") == "esp32h2"
    assert _canon_chip("ESP32") == "esp32"
    assert _canon_chip("esp32s2") == "esp32s2"


def test_canon_chip_raises_on_unknown():
    with pytest.raises(ValueError):
        _canon_chip("esp32s9")
    with pytest.raises(ValueError):
        _canon_chip("banana")


def test_build_fails_loud_on_unknown_chip(tmp_path: Path):
    cfg = SuicideConfig(chip="totally-not-a-chip")
    with pytest.raises(ValueError):
        build(cfg, "correct horse", tmp_path / "bundle")


def test_canon_chip_yields_correct_bootloader_offset_downstream():
    """The real provisioner interprets ESP32-S3 as a classic part unless the name is normalized."""
    from src.core.suicide_setup import _load_provision

    try:
        prov = _load_provision()
    except FileNotFoundError:
        pytest.skip("deadmans-switch submodule not initialised")

    assert prov.bootloader_offset("ESP32-S3") == 0x1000
    assert prov.bootloader_offset(_canon_chip("ESP32-S3")) == 0x0
    for raw, expected in (("esp32-c3", 0x0), ("C6", 0x0), ("h2", 0x0), ("ESP32", 0x1000),
                          ("esp32-s2", 0x1000)):
        assert prov.bootloader_offset(_canon_chip(raw)) == expected
