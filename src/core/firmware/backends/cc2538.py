"""cc2538-bsl, for the CC13xx and CC26xx families of Texas Instruments."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from src.core import firmware_file
from src.core.firmware.backend import Backend, on_path


@dataclass(frozen=True, slots=True)
class Options:
    #: How the board is put into its bootloader.
    bsl_trigger: Literal["sonoff-usb", "catnip_rp2040_bridge"] = "sonoff-usb"


BACKEND = Backend(
    "cc2538_bsl", "cc2538-bsl", "cc2538-bsl", frozenset({firmware_file.INTEL_HEX}),
    options=Options, find=on_path(("cc2538-bsl", "cc2538-bsl.py")))
