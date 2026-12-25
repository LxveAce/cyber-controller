"""An image that the app writes to an SD card or another drive itself."""
from __future__ import annotations

from src.core.firmware.backend import Backend, bundled

BACKEND = Backend("sd", "SD card image", port="none", find=bundled)
