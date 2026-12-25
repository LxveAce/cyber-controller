"""Qt unlock dialog for the physical-key access gate.

Shown at startup when a gate is configured, where Qt draws the windows. It is a face of
``src.security.gate_prompt.Unlock``, which says what the prompt asks for and when it closes.
Returns True only on a satisfied policy; Cancel/close returns False.
"""

from __future__ import annotations

import logging
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from src.security.gate_prompt import Unlock
from src.ui.qtshell.plain_text import plain

log = logging.getLogger(__name__)


class _GateDialog(QDialog):
    def __init__(self) -> None:
        super().__init__()
        self._unlock = Unlock()
        asks = self._unlock.asks
        self._accepted_pw = None
        self.setWindowTitle("Cyber Controller — Locked")
        self.setModal(True)
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        head = QLabel("This Cyber Controller is locked.")
        head.setStyleSheet("font-weight: bold; font-size: 11pt;")
        layout.addWidget(head)
        layout.addWidget(plain(QLabel(asks.policy)))

        self._pw_edit = None
        if asks.password:
            layout.addWidget(QLabel("Admin password:"))
            self._pw_edit = QLineEdit()
            self._pw_edit.setEchoMode(QLineEdit.Password)
            self._pw_edit.returnPressed.connect(self._attempt)
            layout.addWidget(self._pw_edit)

        self._key_label = None
        if asks.key:
            row = QHBoxLayout()
            self._key_label = plain(QLabel())
            row.addWidget(self._key_label, 1)
            recheck = QPushButton("Recheck key")
            recheck.clicked.connect(self._refresh_key)
            row.addWidget(recheck)
            layout.addLayout(row)
            self._refresh_key()

        # Shown as it is typed: 28 characters copied from paper, by someone already locked out.
        self._code_edit = None
        if asks.recovery:
            layout.addWidget(QLabel("Password forgotten or key lost? Recovery code:"))
            self._code_edit = QLineEdit()
            self._code_edit.returnPressed.connect(self._attempt)
            layout.addWidget(self._code_edit)

        self._status = plain(QLabel(""))
        self._status.setStyleSheet("color: #d9534f;")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        unlock = QPushButton("Unlock")
        unlock.setDefault(True)
        unlock.clicked.connect(self._attempt)
        btns.addWidget(unlock)
        layout.addLayout(btns)

    def _refresh_key(self) -> None:
        words, present = self._unlock.key_line()
        self._key_label.setText(words)
        self._key_label.setStyleSheet("color: %s;" % ("#5cb85c" if present else "#aaaaaa"))

    def _attempt(self) -> None:
        answer = self._unlock.attempt(
            self._pw_edit.text() if self._pw_edit is not None else "",
            self._code_edit.text() if self._code_edit is not None else "")
        if answer.granted:
            self._accepted_pw = answer.secret
            self.accept()
            return
        if self._pw_edit is not None:
            self._pw_edit.clear()
        if self._key_label is not None:
            self._refresh_key()
        self._status.setText(answer.message)
        if answer.over:
            # No attempt is left, or this one set the duress wipe off. After a wipe the start
            # that follows says what happened.
            self.reject()


def recovery_input(words: str) -> str | None:
    app = QApplication.instance() or QApplication(sys.argv)
    answer, ok = QInputDialog.getText(app.activeWindow(), "Recover the access gate",
                                      words, QLineEdit.Password)
    return answer if ok else None


def ask_after_unlock(words: str, yes_words: str = "Yes, go on without a recovery code") -> bool:
    """The question once the gate is passed (src.ui.dialogs.ask_after_unlock). True for yes."""
    from PyQt5.QtWidgets import QMessageBox

    from src.ui.qtshell.plain_text import box
    asked = box(QMessageBox.Warning, None, "Cyber Controller", words, QMessageBox.NoButton)
    yes = asked.addButton(yes_words, QMessageBox.AcceptRole)
    asked.setDefaultButton(asked.addButton("Not now", QMessageBox.RejectRole))
    asked.exec_()
    return asked.clickedButton() is yes


def unlock_gui() -> bool:
    """Show the unlock dialog. Returns (granted, password_or_None)."""
    app = QApplication.instance()
    owns_app = app is None
    if owns_app:
        from src.ui.qtshell.screen import enable_high_dpi
        enable_high_dpi()  # before the first QApplication so high-DPI scaling is on app-wide
        app = QApplication(sys.argv)
    try:
        from src.ui.qtshell.theme import apply_theme
        apply_theme(app)
    except Exception:
        pass
    dlg = _GateDialog()
    dlg.setWindowModality(Qt.ApplicationModal)
    result = dlg.exec_()
    return (result == QDialog.Accepted, getattr(dlg, "_accepted_pw", None))
