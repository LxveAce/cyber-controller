"""qFlipper, for the Flipper Zero."""
from __future__ import annotations

from src.core import firmware_file
from src.core.firmware.backend import PRINTED_VERSION, Backend, FromTool

BACKEND = Backend(
    "qflipper", "qFlipper", "the qFlipper app", frozenset({firmware_file.FLIPPER_PACKAGE}),
    offered=True, port="freed",
    version=FromTool({"qflipper-cli": (("--version",),)}, PRINTED_VERSION))
