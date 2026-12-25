"""The Realtek ImageTool, for the RTL8720 family."""
from __future__ import annotations

from src.core.firmware.backend import Backend

BACKEND = Backend("rtl8720", "Realtek ImageTool", "the Realtek AmebaD ImageTool", offered=True)
