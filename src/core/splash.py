"""The picture a one-file build shows while it unpacks itself."""

from __future__ import annotations

import os


def close_splash() -> None:
    """Take the unpacking picture down. Only a one-file build has one.

    PyInstaller puts its ``pyi_splash`` module into every build that names it, and importing it
    in a build without a splash logs a warning with a traceback on every start. The bootloader
    sets ``_PYI_SPLASH_IPC`` only while it shows one, so that is asked first. A splash that
    cannot be closed must never stop a launch.
    """
    if "_PYI_SPLASH_IPC" not in os.environ:
        return
    try:
        import pyi_splash  # type: ignore[import-not-found]
        pyi_splash.close()
    except Exception:  # noqa: BLE001
        pass
