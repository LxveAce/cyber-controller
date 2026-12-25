"""adb, for devices that run Android."""
from __future__ import annotations

from src.core.firmware.backend import Backend

BACKEND = Backend("adb", "adb", "Android platform-tools (adb)", port="none")
