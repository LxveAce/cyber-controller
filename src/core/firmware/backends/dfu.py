"""dfu-util, for boards with a USB DFU bootloader."""
from __future__ import annotations

from dataclasses import dataclass

from src.core import firmware_file
from src.core.firmware.backend import Backend, on_path


@dataclass(frozen=True, slots=True)
class Options:
    #: The number of the memory to write, which dfu-util calls the alternate setting.
    alt: int = 0
    #: The board's USB "VID:PID". Empty: the one DFU device there is.
    device: str = ""


BACKEND = Backend(
    "dfu", "dfu-util", "dfu-util", frozenset({firmware_file.DFUSE}), port="none",
    options=Options, find=on_path(("dfu-util",)))
