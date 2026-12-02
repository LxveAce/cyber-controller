"""Access-gate SETUP dialog (Qt) — configure the admin password / physical key from inside the app.

Until now the gate could only be UNLOCKED from the GUI (access_gate_dialog) and SET UP from the CLI
(``--set-admin-password`` / ``--create-physical-key`` / ``--gate-policy``). This dialog gives the app
itself the ability to set up the password feature: it drives the same hardened backend
(:mod:`src.security.physical_key` + the gate-keyed :mod:`src.security.vault`), so a password/key set
here is a salted scrypt verifier (no plaintext) and provisions the encrypted-vault keyslot.

Changes take effect on the next launch (the gate is enforced at startup, before any UI loads).
Owner-only, defensive use on hardware you own.
"""

from __future__ import annotations

import logging

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from src.security import access_gate, duress_wipe, gate_admin, vault
from src.security import physical_key as pk
from src.ui.qt.plain_text import warn

log = logging.getLogger(__name__)


def wipe_question(after: int) -> str:
    """What is asked before the wipe is turned on: what it destroys and what it leaves, in the
    wipe's own words, so that the dialog and the Settings card cannot say different things."""
    return (f"Turn the duress wipe on, after {after} wrong secrets in a row?\n\n"
            "It destroys:\n" + "\n".join("  " + item.words for item in duress_wipe.WIPED)
            + "\n\nIt leaves:\n" + "\n".join("  " + item.words for item in duress_wipe.KEPT)
            + "\n\nThis cannot be undone. Continue?")


class GateSetupDialog(QDialog):
    """Set/clear the admin password, create a physical key, and choose the gate policy."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Access Gate — password / physical key setup")
        self.setMinimumWidth(460)
        self._build_ui()
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        intro = QLabel("Lock Cyber Controller behind an admin password and/or a physical USB key. "
                       "Secrets are stored as salted hashes (no plaintext) and the protected vault stays "
                       "encrypted until unlocked. Changes apply on the next launch. Owner-only use.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        self._status = QLabel()
        self._status.setObjectName("muted")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

        root.addWidget(self._hline())

        # Policy
        prow = QHBoxLayout()
        prow.addWidget(QLabel("Policy:"))
        self._policy = QComboBox()
        self._policy.addItems(list(pk.POLICIES))
        self._policy.setToolTip("both = password AND key · either = password OR key · password-only · key-only")
        prow.addWidget(self._policy, 1)
        btn_policy = QPushButton("Apply policy")
        btn_policy.clicked.connect(self._apply_policy)
        prow.addWidget(btn_policy)
        root.addLayout(prow)

        # Admin password
        root.addWidget(self._label("Admin password"))
        self._pw1 = QLineEdit(); self._pw1.setEchoMode(QLineEdit.Password)
        self._pw1.setPlaceholderText("New admin password")
        self._pw2 = QLineEdit(); self._pw2.setEchoMode(QLineEdit.Password)
        self._pw2.setPlaceholderText("Confirm password")
        root.addWidget(self._pw1)
        root.addWidget(self._pw2)
        btn_pw = QPushButton("Set / change admin password")
        btn_pw.setToolTip("Stores a salted scrypt verifier and provisions the encrypted-vault keyslot.")
        btn_pw.clicked.connect(self._set_password)
        root.addWidget(btn_pw)

        # Physical key
        root.addWidget(self._label("Physical USB key"))
        krow = QHBoxLayout()
        self._drive = QComboBox()
        self._drive.setToolTip("Removable drive to provision as an unlock key (writes a key file to it).")
        krow.addWidget(self._drive, 1)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._refresh_drives)
        krow.addWidget(btn_refresh)
        root.addLayout(krow)
        btn_key = QPushButton("Create physical key on this drive")
        btn_key.clicked.connect(self._create_key)
        root.addWidget(btn_key)

        # Recovery code
        root.addWidget(self._label("Recovery code"))
        note = QLabel("For the day the password is forgotten or the key is lost. Typed where the "
                      "password is asked for, it opens the app in place of both.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        root.addWidget(note)
        rrow = QHBoxLayout()
        btn_code = QPushButton("Make a recovery code")
        btn_code.clicked.connect(self._make_recovery_code)
        rrow.addWidget(btn_code)
        btn_no_code = QPushButton("Remove it")
        btn_no_code.clicked.connect(self._remove_recovery_code)
        rrow.addWidget(btn_no_code)
        rrow.addStretch()
        root.addLayout(rrow)

        root.addWidget(self._hline())

        # Brute-force / duress self-wipe (opt-in, destructive)
        root.addWidget(self._label("Duress self-wipe (advanced — destructive)"))
        wrow = QHBoxLayout()
        wrow.addWidget(QLabel(
            f"Destroy the app's keys after N wrong secrets in a row (0 = off, or "
            f"{duress_wipe.FLOOR} to {duress_wipe.LIMIT}):"))
        self._wipe_spin = QSpinBox()
        self._wipe_spin.setRange(0, duress_wipe.LIMIT)
        self._wipe_spin.setSpecialValueText("off")
        self._wipe_spin.setToolTip(
            "After this many wrong secrets in a row the app destroys its own keys: the encrypted "
            "vault, the gate's settings and the secure container. Off by default. Only a wrong "
            "password, a wrong recovery code or another gate's key counts. A stick that is not in "
            "does not. A cooldown slows guessing whatever this is set to.")
        wrow.addWidget(self._wipe_spin, 1)
        btn_wipe = QPushButton("Apply")
        btn_wipe.clicked.connect(self._apply_wipe)
        wrow.addWidget(btn_wipe)
        root.addLayout(wrow)
        wnote = QLabel("When triggered this destroys THIS app's secrets only (never other files) and "
                       "cannot be undone. Honest limit: on SSDs, overwrite is not a forensic guarantee.")
        wnote.setObjectName("muted"); wnote.setWordWrap(True)
        root.addWidget(wnote)

        root.addWidget(self._hline())

        brow = QHBoxLayout()
        self._btn_clear = QPushButton("Clear gate (remove password + key)")
        self._btn_clear.setObjectName("erase_btn")
        self._btn_clear.clicked.connect(self._clear)
        brow.addWidget(self._btn_clear)
        brow.addStretch()
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        brow.addWidget(btn_close)
        root.addLayout(brow)

    @staticmethod
    def _label(text: str) -> QLabel:
        lbl = QLabel(f"<b>{text}</b>")
        return lbl

    @staticmethod
    def _hline() -> QFrame:
        ln = QFrame(); ln.setFrameShape(QFrame.HLine); ln.setFrameShadow(QFrame.Sunken)
        return ln

    # ── state ────────────────────────────────────────────────────────

    def _refresh(self) -> None:
        state = access_gate.gate_state()
        idx = self._policy.findText(state["policy"])
        if idx >= 0:
            self._policy.setCurrentIndex(idx)
        self._wipe_spin.setValue(state["duress_threshold"])
        self._status.setText(access_gate.state_line())
        self._refresh_drives()

    def _refresh_drives(self) -> None:
        self._drive.clear()
        for d in pk.key_drives():
            self._drive.addItem(str(d.top) + ("" if d.removable else f"  ({pk.FIXED_MARK})"),
                                str(d.top))
        if self._drive.count() == 0:
            self._drive.addItem("(no drive that can hold a key was found)", None)

    # ── actions ──────────────────────────────────────────────────────

    def _apply_policy(self) -> None:
        policy, state = self._policy.currentText(), access_gate.gate_state()
        # With a password and a key the vault's slots follow the policy: the vault is opened,
        # and the password is asked for when a slot needs it.
        typed = authority = None
        if state["has_password"] and state["has_key"] and state["vault"] == "ok":
            if "password" in gate_admin.secrets_for_policy(policy):
                typed = self._ask_password()
            authority = access_gate.open_vault_for_change(
                (lambda: typed) if typed is not None else self._ask_password)
        without_code = False
        while True:
            try:
                gate_admin.set_policy(policy, authority, password=typed,
                                      without_code=without_code)
                QMessageBox.information(
                    self, "Access gate", f"Policy set to '{self._policy.currentText()}'.")
            except gate_admin.NeedsAnswer as price:
                if warn(self, "Access gate", f"{price}\n\nGo on without a recovery code? "
                        "To make one first, press Cancel and use the recovery code button.",
                        QMessageBox.Yes | QMessageBox.Cancel,
                        QMessageBox.Cancel) == QMessageBox.Yes:
                    without_code = True
                    continue
            except (ValueError, gate_admin.Refused, gate_admin.Unfinished) as exc:
                QMessageBox.warning(self, "Access gate", str(exc))
            break
        self._refresh()

    def _apply_wipe(self) -> None:
        n = self._wipe_spin.value()
        if 0 < n < duress_wipe.FLOOR:
            QMessageBox.warning(
                self, "Duress self-wipe",
                f"The wipe is off at 0, or set to {duress_wipe.FLOOR} or more: one slip at the "
                "prompt, or two, must not destroy everything. Nothing was changed.")
            self._refresh()
            return
        if n > 0 and QMessageBox.warning(
                self, "Duress self-wipe", wipe_question(n),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            self._refresh()
            return
        try:
            gate_admin.set_duress_wipe(n)
        except (ValueError, gate_admin.Refused) as refused:
            said = str(refused)
            QMessageBox.warning(self, "Duress self-wipe",
                                said[:1].upper() + said[1:] + ("" if said.endswith(".") else "."))
            self._refresh()
            return
        QMessageBox.information(
            self, "Access gate",
            (f"The duress wipe is on, after {n} wrong secrets in a row." if n
             else "The duress wipe is off.") + " Applies immediately.")
        self._refresh()

    def _set_password(self) -> None:
        pw, pw2 = self._pw1.text(), self._pw2.text()
        if not pw or pw != pw2:
            QMessageBox.warning(self, "Access gate", "Passwords are empty or do not match.")
            return
        # The vault is opened before anything is written, and the change is made in the order
        # that cannot lose it (src/security/gate_admin.py).
        try:
            gate_admin.change_password(pw, access_gate.open_vault_for_change(self._ask_password))
        except gate_admin.Refused as refused:
            QMessageBox.warning(self, "Access gate", f"Admin password NOT changed. {refused}")
            return
        self._pw1.clear(); self._pw2.clear()
        QMessageBox.information(
            self, "Access gate",
            "Admin password set; encrypted-vault keyslot provisioned. Applies on next launch.")
        self._refresh()

    def _create_key(self) -> None:
        drive = self._drive.currentData()
        if not drive:
            QMessageBox.warning(self, "Access gate", "Select a removable drive first.")
            return
        if QMessageBox.question(
                self, "Create physical key",
                f"Write a Cyber Controller key file to:\n\n    {drive}\n\nKeep this USB safe — anyone with "
                "the file holds the key. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        # A vault that needs the password and the key together pairs the new key with the
        # password, so it is asked here.
        typed = (self._ask_password() if vault.JOINT in access_gate.gate_state()["vault_factors"]
                 else None)
        try:
            kid = gate_admin.enroll_key(
                drive, access_gate.open_vault_for_change(
                    (lambda: typed) if typed is not None else self._ask_password),
                password=typed)
        except gate_admin.Refused as refused:
            QMessageBox.warning(self, "Access gate", f"Physical key NOT created. {refused}")
            return
        except OSError as exc:
            QMessageBox.critical(
                self, "Access gate",
                f"Physical key NOT created: {drive} could not be written.\n{exc}\n"
                "Nothing was changed.")
            return
        QMessageBox.information(self, "Access gate",
                                f"Physical key {kid} created on {drive}. Applies on next launch.")
        self._refresh()

    def _make_recovery_code(self) -> None:
        earlier = access_gate.gate_state()["has_recovery"]
        authority = access_gate.open_vault_for_change(self._ask_password)
        try:
            code = gate_admin.make_recovery_code(authority)
        except gate_admin.Refused as refused:
            QMessageBox.warning(self, "Access gate", f"No recovery code was made. {refused}")
            return
        if self._written_down(code):
            gate_admin.confirm_recovery_code(code, authority)
            QMessageBox.information(
                self, "Access gate", "This is the gate's recovery code now"
                + (", and one from before no longer works." if earlier else "."))
        else:
            QMessageBox.information(
                self, "Access gate", "Not confirmed. The code works all the same"
                + (", and so does one from before," if earlier else "")
                + " until it is confirmed, used at the gate, or replaced by a new one.")
        self._refresh()

    def _written_down(self, code: str) -> bool:
        """Show the code, once. True when the user says it is written down."""
        box = QMessageBox(self)
        box.setWindowTitle("Recovery code")
        box.setText("Write this code down and keep it away from this computer. It is shown this "
                    "once and is stored nowhere.")
        box.setInformativeText(code)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        done = box.addButton("I have written it down", QMessageBox.AcceptRole)
        box.addButton("Not yet", QMessageBox.RejectRole)
        box.exec_()
        return box.clickedButton() is done

    def _remove_recovery_code(self) -> None:
        if not access_gate.gate_state()["has_recovery"]:
            QMessageBox.information(self, "Access gate", "The gate has no recovery code.")
            return
        if QMessageBox.question(
                self, "Remove the recovery code",
                "The gate will accept no recovery code any more. A forgotten password or a lost "
                "key then has no way back. Remove it?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        authority = access_gate.open_vault_for_change(self._ask_password)
        without_code = gate_only = False
        while True:
            try:
                gate_admin.remove_recovery_code(
                    authority, without_code=without_code, gate_only=gate_only)
                break
            except gate_admin.NeedsAnswer as price:
                answer = warn(self, "Remove the recovery code", str(price),
                              QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
                if answer != QMessageBox.Yes:
                    return
                without_code = True
            except gate_admin.NeedsOpenVault as closed:
                answer = warn(self, "Remove it from the gate anyway", str(closed),
                              QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
                if answer != QMessageBox.Yes:
                    return
                gate_only = True
            except gate_admin.Refused as refused:
                QMessageBox.warning(self, "Recovery code not removed", str(refused))
                return
            except gate_admin.Unfinished as unfinished:
                QMessageBox.warning(self, "Recovery code removal unfinished", str(unfinished))
                return
        self._refresh()

    def _ask_password(self):
        """The current admin password, typed now, to open the vault for a change. None if the
        dialog was dismissed."""
        typed, ok = QInputDialog.getText(
            self, "Current admin password",
            "Enter the CURRENT admin password to open the encrypted vault:",
            QLineEdit.Password)
        return typed if ok and typed else None

    def _clear(self) -> None:
        if QMessageBox.question(
                self, "Remove the access gate",
                "Remove the admin password, the physical key, the recovery code and the duress "
                "threshold?\n\nThe app will then start without asking."
                + ("\n\nThe encrypted vault is kept and the app opens it by itself. Its data is "
                   "then protected by nothing but the file permissions of this account."
                   if vault.exists() else ""),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            kept = gate_admin.remove_gate(access_gate.open_vault_for_change(self._ask_password))
        except gate_admin.Refused as refused:
            QMessageBox.warning(self, "Access gate", f"The access gate was NOT removed. {refused}")
            return
        QMessageBox.information(
            self, "Access gate", "The access gate is removed. The app starts without asking."
            + (" The encrypted vault is kept, with nothing but the file permissions to protect "
               "it. Set a password or make a key to protect it again." if kept else ""))
        self._refresh()
