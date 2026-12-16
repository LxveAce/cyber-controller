"""The dialogs the app shows before any window of its own, and who draws them.

On Windows they are drawn by Windows itself (``src/ui/native``), so that the Windows build
carries no toolkit for these dialogs. Everywhere else Qt draws them, as it draws the window.
This is the one place that decides. Nothing here, and nothing this imports at its top, imports
Qt: the Windows build has none.
"""

from __future__ import annotations

import sys

#: The interfaces the chooser offers: the key ``--ui`` takes, the name, and what it is.
OPTIONS = (
    ("desktop", "Normal GUI (Recommended)",
     "Cyber Controller in a native desktop window: the single-window workspace (Device, "
     "Hunt, Operate, Crack, Map, Terminal, Settings). Choose the download for your operating "
     "system and processor, and check its system requirements."),
    ("web", "Web based",
     "The same workspace in the browser on this computer. To use it from another device, "
     "start with --ui web --host 0.0.0.0 and set CC_WEB_ALLOW_LAN=1 and "
     "CC_WEB_ALLOW_DEV_SERVER=1."),
)


def select_ui() -> str:
    """Show the interface chooser. Returns the key of the chosen interface, or ``quit`` when
    the chooser was closed without Launch."""
    if sys.platform == "win32":
        from src.ui.native.chooser_dialog import select_native
        return select_native(OPTIONS)
    from src.ui.launcher import select_ui as select_qt
    return select_qt()


def ask_after_unlock(words: str, yes: str = "Yes, go on without a recovery code") -> bool:
    """Ask, once the gate is passed, whether to go on as *words* say. *yes* is the words of
    the button that does. True for yes; Not now and closing are no."""
    if sys.platform == "win32":
        from src.ui.native.gate_dialog import ask_native
        return ask_native(words, yes)
    from src.ui.qt.access_gate_dialog import ask_after_unlock as ask_qt
    return ask_qt(words, yes)


def recovery_input(words: str) -> str | None:
    """None means cancel. An empty answer can request recovery with an inserted key."""
    if sys.platform == "win32":
        from src.ui.native.gate_dialog import recovery_input_native
        return recovery_input_native(words)
    from PyQt5.QtWidgets import QApplication, QInputDialog, QLineEdit
    app = QApplication.instance() or QApplication(sys.argv)
    answer, ok = QInputDialog.getText(app.activeWindow(), "Recover the access gate",
                                      words, QLineEdit.Password)
    return answer if ok else None


def unlock_gui() -> tuple[bool, str | None]:
    """Show the access gate's unlock prompt. Returns whether the gate opened, and the password
    or recovery code that opened it, which opens the vault too."""
    if sys.platform == "win32":
        from src.ui.native.gate_dialog import unlock_native
        return unlock_native()
    from src.ui.qt.access_gate_dialog import unlock_gui as unlock_qt
    return unlock_qt()
