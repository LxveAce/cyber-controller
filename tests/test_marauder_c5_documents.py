"""The app lacks bootloader and partition files for Marauder on C5 and C6, so only the app image is
available. The release provides no SHA-256 to verify. Documentation must state both limits.
"""
from __future__ import annotations

from pathlib import Path

from src.core import flash_core

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_the_app_has_no_full_flash_of_marauder_for_a_c5_or_a_c6():
    marauder = flash_core.get_profile("marauder")

    assert not marauder.has_boot_chain("esp32c5") and not marauder.has_boot_chain("esp32c6")


def test_the_bffb_guide_says_the_app_alone_and_sends_a_blank_board_to_the_installer():
    guide = read("docs/BFFB.md")
    start = guide.index("## Flashing the ESP32-C5 with Cyber Controller")
    flashing = guide[start:guide.index("\n## ", start + 1)]

    assert "**app alone**" in flashing and "Marauder Installer" in flashing
    assert "cannot flash Marauder to it in full" in flashing
    assert "SHA-256" not in flashing, "a build of the release carries none"
    assert "offsets automatically" not in flashing


def test_the_readme_lists_the_c5_and_the_c6_for_an_app_update_only():
    row = next(line for line in read("README.md").splitlines()
               if line.startswith("| **ESP32 Marauder** |"))

    assert row.split("|")[3].strip() == "ESP32 / S2 / S3; C5 / C6 app update only"


def test_the_matrix_does_not_call_marauder_on_a_c5_compatible():
    row = next(line for line in read("docs/HARDWARE-FIRMWARE-MATRIX.md").splitlines()
               if line.startswith("| Marauder-C5 |"))

    assert row.split("|")[2].strip() == "🟡 App update only"
    assert "Marauder Installer" in row


def test_the_matrix_summary_leaves_marauder_out_of_the_c5_builds_it_calls_compatible():
    line = next(line for line in read("docs/HARDWARE-FIRMWARE-MATRIX.md").splitlines()
                if line.startswith("- **Untested but compatible:**"))

    assert "all **C5** builds (" not in line
    assert "all **C5** builds except Marauder's, which is an app update only" in line
