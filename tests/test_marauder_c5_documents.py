"""Marauder on a C5 or a C6 flashes in full with each board's own boot files, pinned by SHA-256
from upstream's v1.21.1 installer archive, and still updates as the app alone. The documents say
both, and that the C5 and C6 writes still await hardware.
"""
from __future__ import annotations

from pathlib import Path

from src.core import flash_core

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_the_app_has_a_full_flash_of_marauder_for_a_c5_and_a_c6():
    marauder = flash_core.get_profile("marauder")

    assert marauder.has_boot_chain("esp32c5") and marauder.has_boot_chain("esp32c6")


def test_the_bffb_guide_gives_the_app_alone_and_the_full_flash_with_its_pinned_files():
    guide = read("docs/BFFB.md")
    start = guide.index("## Flashing the ESP32-C5 with Cyber Controller")
    flashing = guide[start:guide.index("\n## ", start + 1)]

    assert "**app alone**" in flashing and "**in full**" in flashing
    assert "0x2000" in flashing and "marauder-installer-assets.zip" in flashing
    assert "SHA-256" in flashing
    assert "cannot flash Marauder to it in full" not in flashing


def test_the_readme_lists_the_c5_and_the_c6_with_the_other_chips():
    row = next(line for line in read("README.md").splitlines()
               if line.startswith("| **ESP32 Marauder** |"))

    assert row.split("|")[3].strip() == "ESP32 / S2 / S3 / C5 / C6"
    assert "await hardware verification" in read("README.md")


def test_the_matrix_does_not_call_marauder_on_a_c5_proven():
    row = next(line for line in read("docs/HARDWARE-FIRMWARE-MATRIX.md").splitlines()
               if line.startswith("| Marauder-C5 |"))

    assert row.split("|")[2].strip() == "🟡 Full flash and app update, untested on hardware"
    assert "SHA-256 pinned" in row


def test_the_matrix_summary_counts_marauder_among_the_c5_builds():
    line = next(line for line in read("docs/HARDWARE-FIRMWARE-MATRIX.md").splitlines()
                if line.startswith("- **Untested but compatible:**"))

    assert "all **C5** builds," in line and "app update only" not in line
