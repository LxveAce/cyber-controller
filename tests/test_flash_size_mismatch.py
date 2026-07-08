"""A merged image can verify and still boot-loop on a smaller board. Automatic size detection
patches only the header at the write offset. A Bruce-Awok-Mini image, for example,
declares 16 MB at 0x1000 even when esptool detects 4 MB.
"""
import glob
import os

import pytest

from src.core import flash_core


def _merged(size_code: int, *, at_zero: bool = False) -> bytes:
    """A minimal merged blob with a bootloader ESP image header (magic 0xE9; byte3 high nibble =
    flash-size code, low nibble = an arbitrary freq code) at 0x0 (S3-style) or 0x1000 (classic)."""
    header = bytes([0xE9, 0x02, 0x02, (size_code << 4) | 0x0F])
    if at_zero:
        return header + b"\x00" * 64
    return b"\xFF" * 0x1000 + header + b"\x00" * 64


def test_declared_16mb_classic_esp32_is_the_bruce_bug():
    assert flash_core.declared_flash_size_mb(_merged(0x4), "esp32") == 16


def test_declared_4mb_classic_esp32():
    assert flash_core.declared_flash_size_mb(_merged(0x2), "esp32") == 4


def test_declared_reads_bootloader_at_zero_for_s3():
    assert flash_core.declared_flash_size_mb(_merged(0x4, at_zero=True), "esp32s3") == 16


def test_declared_none_without_magic():
    # a 0x1004-byte blob of zeros: no 0xE9 magic at the bootloader offset
    assert flash_core.declared_flash_size_mb(b"\x00" * 0x1004, "esp32") is None


def test_declared_none_when_too_short():
    assert flash_core.declared_flash_size_mb(b"\xE9\x00\x00", "esp32") is None


def test_declared_matches_real_bruce_image_if_cached():
    hits = glob.glob(os.path.join(flash_core.cache_dir(), "**", "Bruce-Awok-Mini.bin"), recursive=True)
    if not hits:
        pytest.skip("Bruce merged image not in cache")
    with open(hits[0], "rb") as f:
        assert flash_core.declared_flash_size_mb(f.read(0x2004), "esp32") == 16


def test_parse_detected_flash_real_esptool_lines():
    assert flash_core.parse_detected_flash_mb("Detected flash size: 4MB") == 4
    assert flash_core.parse_detected_flash_mb("   Detected flash size: 16MB") == 16


def test_parse_detected_flash_ignores_other_lines():
    assert flash_core.parse_detected_flash_mb("Connecting....") is None
    assert flash_core.parse_detected_flash_mb("") is None


def test_warning_fires_when_image_needs_more_than_board_has():
    w = flash_core.flash_size_mismatch_warning(16, 4)
    assert w is not None
    assert "16MB" in w and "4MB" in w and "NOT BOOT" in w


def test_no_warning_when_sizes_match():
    assert flash_core.flash_size_mismatch_warning(4, 4) is None


def test_no_warning_when_image_smaller_than_board():
    assert flash_core.flash_size_mismatch_warning(4, 16) is None


def test_no_warning_when_either_size_unknown():
    assert flash_core.flash_size_mismatch_warning(None, 4) is None
    assert flash_core.flash_size_mismatch_warning(16, None) is None
    assert flash_core.flash_size_mismatch_warning(None, None) is None
