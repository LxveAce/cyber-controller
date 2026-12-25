"""hackrf_spiflash, for the HackRF One."""
from __future__ import annotations

from src.core import firmware_file
from src.core.firmware.backend import Backend, on_path

BACKEND = Backend(
    "hackrf_spiflash", "hackrf_spiflash", "the hackrf tools",
    # Raw binaries have no signature. Reject anything recognisable as another format.
    frozenset({firmware_file.UNKNOWN}), port="none", find=on_path(("hackrf_spiflash",)))
