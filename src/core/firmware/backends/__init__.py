"""The backends: one module for each way to flash, with its record in ``BACKEND``."""
from __future__ import annotations

from src.core.firmware.backends import (
    adb,
    cc2538,
    dfu,
    drive,
    esptool,
    hackrf,
    nrfutil,
    qflipper,
    rtl8720,
    uf2,
)

#: Imported by a plain statement, so that a build of the app finds and packs them.
BACKENDS = (esptool, qflipper, adb, drive, rtl8720, cc2538, hackrf, dfu, uf2, nrfutil)
