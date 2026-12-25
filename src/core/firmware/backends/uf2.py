"""A copy to the drive that a board's UF2 bootloader shows."""
from __future__ import annotations

from src.core import firmware_file
from src.core.firmware.backend import Backend, bundled

BACKEND = Backend(
    "uf2", "A UF2 bootloader", takes=frozenset({firmware_file.UF2}), port="none",
    finds_board="The app looks for the board's UF2 drive itself",
    one_flash="copy to a UF2 drive", find=bundled)
