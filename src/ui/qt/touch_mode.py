"""Resolve touch sizing for layout_profile. Settings can force on or off when detection
is unreliable. The default auto checks for a nonempty QTouchDevice.devices() list. Load
the override at startup and update it from Settings so relayouts never read disk.

Automatic detection is unverified on touch hardware. Use on to force touch sizing.
"""
from __future__ import annotations

_VALID = ("auto", "on", "off")
_TOUCH_MODE = "auto"   # user override; set_touch_mode() updates it (from settings + the UI control)


def set_touch_mode(mode: str) -> None:
    """Set the override to one of auto/on/off (anything else is ignored, keeping the current)."""
    global _TOUCH_MODE
    m = str(mode).lower().strip()
    if m in _VALID:
        _TOUCH_MODE = m


def get_touch_mode() -> str:
    """The current override (auto/on/off)."""
    return _TOUCH_MODE


def _has_touch_device() -> bool:
    """True when Qt reports a touch input device. Defensive: any failure -> False (pointer)."""
    try:
        from PyQt5.QtGui import QTouchDevice
        return bool(QTouchDevice.devices())
    except Exception:  # noqa: BLE001 — no Qt / no touch API -> treat as no touch
        return False


def touch_active() -> bool:
    """Whether the layout deciders should build touch-sized chrome. ``on``/``off`` force it;
    ``auto`` detects. Tabs pass this as ``layout_profile(..., touch=touch_active())``."""
    if _TOUCH_MODE == "on":
        return True
    if _TOUCH_MODE == "off":
        return False
    return _has_touch_device()
