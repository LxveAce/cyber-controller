"""Whether a person can see what this process puts on a screen."""

from __future__ import annotations

import os
import sys

_UOI_FLAGS = 1
_WSF_VISIBLE = 0x0001


def has_display(*, platform: str | None = None, environ=None) -> bool:
    """True when this process runs in a session with a screen a person is looking at.

    Linux needs an X11 or Wayland session. A Windows process started by a service, a scheduled
    task or an SSH session runs on a window station nobody can see.
    """
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    if platform == "win32":
        return _window_station_visible()
    if platform.startswith("linux"):
        return bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))
    return True


def can_show_windows(*, platform: str | None = None, frozen: bool | None = None,
                     environ=None) -> bool:
    """True when a dialog opened by this process would reach a person.

    Stricter than :func:`has_display` in one case: the packaged Linux build carries only the
    X11 platform plugin, so in a Wayland session without XWayland a screen exists but Qt cannot
    draw on it, and trying ends the process.
    """
    platform = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    environ = os.environ if environ is None else environ
    if platform.startswith("linux") and frozen and not environ.get("DISPLAY"):
        return False
    return has_display(platform=platform, environ=environ)


def _window_station_visible() -> bool:
    import ctypes
    from ctypes import wintypes

    class UserObjectFlags(ctypes.Structure):
        _fields_ = [("fInherit", wintypes.BOOL), ("fReserved", wintypes.BOOL),
                    ("dwFlags", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32")
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD)
    flags = UserObjectFlags()
    answered = user32.GetUserObjectInformationW(
        user32.GetProcessWindowStation(), _UOI_FLAGS, ctypes.byref(flags),
        ctypes.sizeof(flags), None)
    return bool(answered) and bool(flags.dwFlags & _WSF_VISIBLE)
