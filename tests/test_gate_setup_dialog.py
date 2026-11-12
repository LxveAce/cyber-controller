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
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "question", lambda *a, **k: gsd.QMessageBox.Yes)
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [])

    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    assert pk.is_configured() is False

    d._pw1.setText("s3cret!"); d._pw2.setText("s3cret!")
    d._set_password()
    assert pk.is_configured() is True
    assert pk.has_admin_password() is True
    assert vault.is_provisioned() is True
    assert pk.check_access(password="s3cret!")[0] is True
    assert pk.check_access(password="nope")[0] is False

    idx = d._policy.findText("password"); d._policy.setCurrentIndex(idx)
    d._apply_policy()
    assert pk.get_policy() == "password"

    # clear
    d._clear()
    assert pk.is_configured() is False


def test_gate_setup_dialog_password_change_rekeys_vault_in_sync(qapp, monkeypatch, tmp_path):
    """Updating the gate before opening a password-only vault could lock the owner out of the
    vault.
    """
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    from src.ui.qt import gate_setup_dialog as gsd
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [])

    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    # First-time setup has no vault to unlock.
    d._pw1.setText("old"); d._pw2.setText("old")
    d._set_password()
    assert vault.is_provisioned() and "password" in vault.factors()
    v = vault.open_vault({"password": b"old"})
    assert v is not None
    v.set("note", "launch codes")

    # Re-keying the vault requires the current password.
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("old", True))
    d._pw1.setText("new"); d._pw2.setText("new")
    d._set_password()

    assert pk.verify_admin_password("new") is True
    assert pk.verify_admin_password("old") is False
    v_new = vault.open_vault({"password": b"new"})
    assert v_new is not None and v_new.get("note") == "launch codes"
    assert vault.open_vault({"password": b"old"}) is None


def test_gate_setup_dialog_wrong_current_password_no_desync(qapp, monkeypatch, tmp_path):
    """If the current password cannot open the vault, the gate verifier must stay unchanged."""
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

    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("WRONG", True))
    d._pw1.setText("new"); d._pw2.setText("new")
    d._set_password()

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
    """A key accepted by the gate cannot unlock a vault that has only a password slot."""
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
