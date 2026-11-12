"""Offscreen test: the in-app access-gate SETUP dialog actually configures the password + vault."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_gate_setup_dialog_sets_and_clears(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    from src.ui.qt import gate_setup_dialog as gsd
    # neutralize modal dialogs + hardware scan
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "question", lambda *a, **k: gsd.QMessageBox.Yes)
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [])

    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    assert pk.is_configured() is False

    # set a password through the dialog
    d._pw1.setText("s3cret!"); d._pw2.setText("s3cret!")
    d._set_password()
    assert pk.is_configured() is True
    assert pk.has_admin_password() is True
    assert vault.is_provisioned() is True
    assert pk.check_access(password="s3cret!")[0] is True
    assert pk.check_access(password="nope")[0] is False

    # policy change
    idx = d._policy.findText("password"); d._policy.setCurrentIndex(idx)
    d._apply_policy()
    assert pk.get_policy() == "password"

    # clear
    d._clear()
    assert pk.is_configured() is False


def test_gate_setup_dialog_password_change_rekeys_vault_in_sync(qapp, monkeypatch, tmp_path):
    """Regression: changing the admin password from the GUI must re-key the vault in lock-step with the
    gate verifier (parity with access_gate.set_password_cli). The old handler committed the NEW gate
    verifier FIRST, then failed to re-key a password-only vault (no current-password prompt) — leaving
    the gate on the new password and the vault keyslot on the old one: a permanent, silent lockout."""
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    from src.ui.qt import gate_setup_dialog as gsd
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [])

    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    # first-time provisioning (no existing vault -> no current-password prompt is issued)
    d._pw1.setText("old"); d._pw2.setText("old")
    d._set_password()
    assert vault.is_provisioned() and "password" in vault.factors()
    v = vault.open_vault({"password": b"old"})
    assert v is not None
    v.set("note", "launch codes")                       # prove the encrypted DATA survives a re-key

    # change old -> new: the dialog must prompt for the CURRENT password to re-key the vault
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("old", True))
    d._pw1.setText("new"); d._pw2.setText("new")
    d._set_password()

    # gate + vault BOTH moved to the new password and agree; the old opens neither; data intact
    assert pk.verify_admin_password("new") is True
    assert pk.verify_admin_password("old") is False
    v_new = vault.open_vault({"password": b"new"})
    assert v_new is not None and v_new.get("note") == "launch codes"   # same DEK, data preserved
    assert vault.open_vault({"password": b"old"}) is None


def test_gate_setup_dialog_wrong_current_password_no_desync(qapp, monkeypatch, tmp_path):
    """A password change with the WRONG (or absent) current password must fail-closed: the vault cannot
    be re-keyed, so the gate verifier must NOT be advanced — gate and vault stay on the old password."""
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    from src.ui.qt import gate_setup_dialog as gsd
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [])

    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    d._pw1.setText("old"); d._pw2.setText("old")
    d._set_password()
    vault.open_vault({"password": b"old"}).set("note", "keep")

    # attempt a change with the WRONG current password -> must change NOTHING (no desync)
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("WRONG", True))
    d._pw1.setText("new"); d._pw2.setText("new")
    d._set_password()

    # the ORIGINAL password still passes the gate AND opens the vault; the new opens neither
    assert pk.verify_admin_password("old") is True
    assert pk.verify_admin_password("new") is False
    v_old = vault.open_vault({"password": b"old"})
    assert v_old is not None and v_old.get("note") == "keep"
    assert vault.open_vault({"password": b"new"}) is None


def _quiet_dialog(monkeypatch, tmp_path):
    """The dialog module with its message boxes recorded instead of shown."""
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    from src.ui.qt import gate_setup_dialog as gsd
    asked, told = [], []
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: told.append(a[2]))
    monkeypatch.setattr(gsd.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or gsd.QMessageBox.Yes)
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [])
    return gsd, asked, told


def test_clearing_the_gate_says_the_app_stays_locked_while_a_vault_remains(
        qapp, monkeypatch, tmp_path):
    gsd, asked, told = _quiet_dialog(monkeypatch, tmp_path)
    from src.security import vault

    d = gsd.GateSetupDialog()
    d._pw1.setText("s3cret!")
    d._pw2.setText("s3cret!")
    d._set_password()
    assert vault.exists()

    d._clear()

    assert "stays locked" in asked[-1] and "stays locked" in told[-1]
    assert str(vault._data_path()) in told[-1] and str(vault._hdr_path()) in told[-1]
    assert "without asking" not in asked[-1] + told[-1]
    assert vault.exists(), "clearing the gate deletes no file"


def test_clearing_a_gate_with_no_vault_says_the_app_starts_without_asking(
        qapp, monkeypatch, tmp_path):
    gsd, asked, told = _quiet_dialog(monkeypatch, tmp_path)
    from src.security import physical_key as pk
    from src.security import vault

    pk.set_admin_password("s3cret!")        # a gate with no vault behind it
    assert pk.is_configured() and not vault.exists()

    gsd.GateSetupDialog()._clear()

    assert "without asking" in asked[-1] and "without asking" in told[-1]
    assert "stays locked" not in asked[-1] + told[-1]
    assert pk.is_configured() is False


def test_a_key_that_is_not_a_vault_slot_does_not_replace_the_password_prompt(
        qapp, monkeypatch, tmp_path):
    """The gate has a key, the vault has only a password slot, and the key is plugged in. The key
    cannot open the vault, so the change needs the current password and must ask for it."""
    gsd, _asked, told = _quiet_dialog(monkeypatch, tmp_path)
    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    d._pw1.setText("old")
    d._pw2.setText("old")
    d._set_password()
    usb = tmp_path / "usb"
    usb.mkdir()
    pk.create_physical_key(str(usb))
    secret = pk._read_key_secret(usb / pk.KEY_FILENAME)
    assert pk.has_physical_key() and vault.factors() == ["password"]
    monkeypatch.setattr(gsd.pk, "present_key_secret", lambda: secret)

    prompts = []
    monkeypatch.setattr(gsd.QInputDialog, "getText",
                        lambda *a, **k: prompts.append(a[1]) or ("old", True))
    d._pw1.setText("new")
    d._pw2.setText("new")
    d._set_password()

    assert prompts == ["Current admin password"]
    assert pk.verify_admin_password("new") is True, told[-1]
    assert vault.open_vault({"password": b"new"}) is not None
    assert vault.open_vault({"password": b"old"}) is None


def test_settings_tab_has_gate_button(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    from src.ui.qt.settings_tab import SettingsTab
    t = SettingsTab()
    assert t._gate_setup_btn is not None
    assert "Status:" in t._gate_status_lbl.text()
