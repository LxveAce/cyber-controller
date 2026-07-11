"""The persistent terminal receives plain text from every subsystem via
``activity_log().emit_line(...)``.

Unlike ``cross_comm.EventBus``, a Qt signal queues worker messages on the receiver's GUI
thread. Flash, crack and broadcast workers must never touch widgets. Import only
``PyQt5.QtCore`` so the frozen PyInstaller build can load this module.

Device and tool output is untrusted. The terminal applies ``html.escape`` to the text
and trusts only its own colour span, as it does for serial input.
"""
from __future__ import annotations

from PyQt5.QtCore import QObject, pyqtSignal

# Recognised levels (drive the terminal colour). Unknown levels render in the muted default.
LEVELS = ("info", "warn", "error", "success")


class ActivityLog(QObject):
    """One signal carries ``(source, level, text)``. The terminal shows the source tag
    in brackets. Use a level from :data:`LEVELS` and a plain text line. Any thread can
    call :meth:`emit_line`.
    """

    line = pyqtSignal(str, str, str)  # (source, level, text)

    def emit_line(self, source: str, text: str, level: str = "info") -> None:
        """Queue the line on the subscriber's thread from any thread. Ignore blank text."""
        if not text:
            return
        self.line.emit(source, level if level in LEVELS else "info", text)


_singleton: ActivityLog | None = None


def _alive(obj: ActivityLog) -> bool:
    """True if the QObject's underlying C++ side is still valid. A cached QObject can outlive its
    C++ object (sip/PyQt teardown, e.g. between tests); touching it then raises RuntimeError."""
    try:
        obj.objectName()
        return True
    except RuntimeError:
        return False


def activity_log() -> ActivityLog:
    """Create the shared log on first use or after C++ teardown. Call first on the GUI
    thread at window creation so worker signals queue there.
    """
    global _singleton
    if _singleton is None or not _alive(_singleton):
        _singleton = ActivityLog()
    return _singleton
