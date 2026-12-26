"""esptool, for the ESP32 and ESP8266 families. The app brings it."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from src.core.firmware.backend import Backend, FromPackage, bundled
from src.core.firmware.schema import FlashFreq


@dataclass(frozen=True, slots=True)
class Options:
    #: "full" writes the boot files and the app, "app" the app alone.
    mode: Literal["full", "app"] = "full"
    #: The flash frequency to write with, by the chip.
    freq_by_chip: Mapping[str, FlashFreq] = MappingProxyType({})


BACKEND = Backend(
    "esptool", "esptool bundled", offered=True, options=Options, find=bundled,
    version=FromPackage("esptool"))
