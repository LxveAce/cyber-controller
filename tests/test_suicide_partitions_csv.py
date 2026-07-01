"""An unknown size or variant must fail. Falling back to the 4 MB layout could put guardcfg at
the wrong offset and leave the board booting without a password gate. Path resolution needs no
hardware.
"""

from __future__ import annotations

import pytest

from src.core.suicide_setup import SuicideConfig, partitions_csv


def test_partitions_csv_canonicalizes_freeform_flash_size():
    assert partitions_csv(SuicideConfig(flash_size="16mb", variant="fork")).name == "suicide_16MB.csv"
    assert partitions_csv(SuicideConfig(flash_size="16 MB", variant="fork")).name == "suicide_16MB.csv"
    assert partitions_csv(SuicideConfig(flash_size="8mb", variant="fork")).name == "suicide_8MB.csv"


def test_partitions_csv_raises_instead_of_silent_4mb_fallback():
    with pytest.raises(ValueError):
        partitions_csv(SuicideConfig(flash_size="16gb", variant="fork"))


def test_partitions_csv_valid_combos_unchanged():
    assert partitions_csv(SuicideConfig(flash_size="4MB", variant="fork")).name == "suicide_4MB.csv"
    assert partitions_csv(SuicideConfig(flash_size="16MB", variant="guardian")).name == "suicide_guardian_16MB.csv"
