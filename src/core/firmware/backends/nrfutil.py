"""adafruit-nrfutil or Nordic's nrfutil, for the nRF52 family."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from src.core import firmware_file
from src.core.firmware.backend import PRINTED_VERSION, Backend, FromTool, on_path


@dataclass(frozen=True, slots=True)
class Package:
    """What a DFU package is made with where the release holds a bare hex file."""

    hw_version: int = 52
    #: The SoftDevice the firmware needs. "0x00" is none.
    sd_req: str = "0x00"


@dataclass(frozen=True, slots=True)
class Options:
    #: The program to look for first. Empty: either.
    tool: Literal["", "adafruit-nrfutil", "nrfutil"] = ""
    transport: Literal["serial", "ble"] = "serial"
    baud: int = 115200
    #: None is not 0: with 0 the tool is told to use none, and with None it is told nothing.
    flow_control: int | None = None
    #: None: the release holds a package.
    package: Package | None = None


VERSION = FromTool({
    "adafruit-nrfutil": (("version",),),
    "nrfutil": (("--version",), ("version",)),
}, PRINTED_VERSION)

BACKEND = Backend(
    "nrf_dfu", "nrfutil", "adafruit-nrfutil", frozenset({firmware_file.NRF_DFU_PACKAGE}),
    options=Options, find=on_path(("adafruit-nrfutil", "nrfutil")),
    version=VERSION)
