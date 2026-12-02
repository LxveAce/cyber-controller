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

    # clear: the dialog asks for the current password to open the vault, which is kept
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("s3cret!", True))
    d._clear()
    assert pk.is_configured() is False
    assert vault.factors() == ["open"]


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


def test_removing_the_gate_keeps_the_vault_and_says_what_protects_it_then(
        qapp, monkeypatch, tmp_path):
    gsd, asked, told = _quiet_dialog(monkeypatch, tmp_path)
    from src.security import physical_key as pk
    from src.security import vault

    d = gsd.GateSetupDialog()
    d._pw1.setText("s3cret!")
    d._pw2.setText("s3cret!")
    d._set_password()
    opened = vault.open_vault({"password": b"s3cret!"})
    opened.set("note", "launch codes")
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("s3cret!", True))

    d._clear()

    assert "nothing but the file permissions" in asked[-1], "the warning comes before the act"
    assert "without asking" in asked[-1] and "without asking" in told[-1]
    assert "file permissions" in told[-1] and "stays locked" not in asked[-1] + told[-1]
    assert pk.is_configured() is False
    kept = vault.open_vault({"open": pk.open_secret()})
    assert kept is not None and kept.get("note") == "launch codes"
    assert "file permissions" in d._status.text()


def test_a_test_that_reaches_a_real_input_dialog_fails_at_once(qapp):
    # tests/conftest.py. The real dialog waits for typing that never comes.
    from PyQt5.QtWidgets import QInputDialog

    with pytest.raises(AssertionError, match="real input dialog"):
        QInputDialog.getText(None, "Current admin password", "Enter it:")


def test_the_gate_is_not_removed_when_the_current_password_is_not_given(
        qapp, monkeypatch, tmp_path):
    gsd, _asked, told = _quiet_dialog(monkeypatch, tmp_path)
    from src.security import physical_key as pk

    d = gsd.GateSetupDialog()
    d._pw1.setText("s3cret!")
    d._pw2.setText("s3cret!")
    d._set_password()
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("", False))

    d._clear()

    assert "NOT removed" in told[-1] and pk.verify_admin_password("s3cret!")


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


def _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path):
    gsd, asked, told = _quiet_dialog(monkeypatch, tmp_path)
    d = gsd.GateSetupDialog()
    d._pw1.setText("p0")
    d._pw2.setText("p0")
    d._set_password()
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("p0", True))
    return gsd, d, asked, told


def test_a_recovery_code_is_shown_once_and_confirmed_when_it_is_written_down(
        qapp, monkeypatch, tmp_path):
    gsd, d, _asked, told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk
    from src.security import recovery_code, vault

    shown = []
    monkeypatch.setattr(d, "_written_down", lambda code: shown.append(code) or False)
    d._make_recovery_code()
    pending_match = pk.recovery_match(shown[0]) == (
        "recovery_next", recovery_code.secret(shown[0]))
    assert pending_match, "the shown code did not match the waiting verifier"
    assert "Not confirmed" in told[-1] and "works all the same" in told[-1]
    assert "recovery code: made, and waits to be confirmed" in d._status.text()

    monkeypatch.setattr(d, "_written_down", lambda code: shown.append(code) or True)
    d._make_recovery_code()

    confirmed_match = pk.recovery_match(shown[1]) == (
        "recovery", recovery_code.secret(shown[1]))
    assert confirmed_match, "the shown code did not match the confirmed verifier"
    assert pk.recovery_match(shown[0]) is None and not pk.recovery_pending()
    assert vault.open_vault({"recovery": recovery_code.secret(shown[1])}) is not None
    assert vault.open_vault({"recovery": recovery_code.secret(shown[0])}) is None
    assert "recovery code now" in told[-1]
    assert "recovery code: set" in d._status.text() and "waits" not in d._status.text()
    assert not any(code in said for code in shown for said in told)


def test_the_box_that_shows_the_code_tells_written_down_from_not_yet(
        qapp, monkeypatch, tmp_path):
    gsd, d, _asked, _told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    seen = []

    def press(label):
        def shown(box):
            seen.append(box.informativeText())
            next(b for b in box.buttons() if b.text() == label).click()
        return shown

    monkeypatch.setattr(gsd.QMessageBox, "exec_", press("I have written it down"))
    assert d._written_down("AAAA-BBBB") is True
    monkeypatch.setattr(gsd.QMessageBox, "exec_", press("Not yet"))
    assert d._written_down("AAAA-BBBB") is False
    assert seen == ["AAAA-BBBB", "AAAA-BBBB"]


def test_no_recovery_code_is_made_when_the_vault_cannot_be_opened(qapp, monkeypatch, tmp_path):
    gsd, d, _asked, told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk

    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("not the password", True))
    monkeypatch.setattr(d, "_written_down", lambda code: pytest.fail("a code was shown"))
    d._make_recovery_code()

    assert "No recovery code was made" in told[-1] and not pk.has_recovery()


def test_the_recovery_code_is_removed_after_asking_and_with_the_gate(
        qapp, monkeypatch, tmp_path):
    gsd, d, asked, told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk

    d._remove_recovery_code()
    assert "has no recovery code" in told[-1]

    shown = []
    monkeypatch.setattr(d, "_written_down", lambda code: shown.append(code) or True)
    d._make_recovery_code()
    d._remove_recovery_code()
    assert "no way back" in asked[-1]
    assert pk.recovery_match(shown[0]) is None and not pk.has_recovery()

    d._make_recovery_code()
    d._clear()
    assert pk.has_recovery() is False, "a cleared gate kept a recovery code"


def test_the_dialog_names_the_closed_vault_and_offers_gate_only_removal(
        qapp, monkeypatch, tmp_path):
    gsd, d, _asked, told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk
    from src.security import vault

    monkeypatch.setattr(d, "_written_down", lambda _code: True)
    d._make_recovery_code()
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *a, **k: ("wrong", True))
    offered = []

    def refuse(_parent, _title, message, *_args):
        offered.append(message)
        return gsd.QMessageBox.Cancel

    monkeypatch.setattr(gsd, "warn", refuse)
    d._remove_recovery_code()
    assert pk.has_recovery() and "recovery" in vault.factors()
    assert "Open the vault" in offered[-1]

    monkeypatch.setattr(gsd, "warn", lambda *args: offered.append(args[2]) or gsd.QMessageBox.Yes)
    d._remove_recovery_code()
    assert not pk.has_recovery() and "recovery" in vault.factors()
    assert "may still open the vault's file" in offered[-1]
    assert not told or all("wrong" not in message for message in told)


def test_the_dialog_opens_the_vault_before_removing_the_code(qapp, monkeypatch, tmp_path):
    gsd, d, _asked, _told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk
    from src.security import vault

    monkeypatch.setattr(d, "_written_down", lambda _code: True)
    d._make_recovery_code()
    monkeypatch.setattr(gsd, "warn", lambda *args: pytest.fail("no price question expected"))
    d._remove_recovery_code()

    assert not pk.has_recovery() and "recovery" not in vault.factors()


def test_settings_tab_has_gate_button(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    from src.ui.qt.settings_tab import SettingsTab
    t = SettingsTab()
    assert t._gate_setup_btn is not None
    assert "Status:" in t._gate_status_lbl.text()


def test_the_wipe_is_turned_on_after_a_question_that_names_what_goes_and_what_stays(
        qapp, monkeypatch, tmp_path):
    gsd, d, _asked, told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import duress_wipe
    from src.security import physical_key as pk

    questions = []
    monkeypatch.setattr(gsd.QMessageBox, "warning",
                        lambda *a, **k: questions.append(a[2]) or gsd.QMessageBox.Yes)
    d._wipe_spin.setValue(5)
    d._apply_wipe()

    assert pk.wipe_threshold() == 5 and "after 5 wrong secrets in a row" in told[-1]
    assert len(questions) == 1 and "This cannot be undone" in questions[0]
    for item in (*duress_wipe.WIPED, *duress_wipe.KEPT):
        assert item.words in questions[0]

    d._wipe_spin.setValue(0)
    d._apply_wipe()
    assert pk.wipe_threshold() == 0 and told[-1].startswith("The duress wipe is off.")
    assert len(questions) == 1, "turning it off asks nothing"


def test_a_no_to_the_question_arms_nothing(qapp, monkeypatch, tmp_path):
    gsd, d, _asked, _told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk

    monkeypatch.setattr(gsd.QMessageBox, "warning", lambda *a, **k: gsd.QMessageBox.Cancel)
    d._wipe_spin.setValue(5)
    d._apply_wipe()

    assert pk.wipe_threshold() == 0 and d._wipe_spin.value() == 0


@pytest.mark.parametrize("threshold", [1, 2])
def test_one_slip_or_two_cannot_be_made_the_threshold(qapp, monkeypatch, tmp_path, threshold):
    gsd, d, _asked, told = _dialog_on_a_gate_with_a_password(monkeypatch, tmp_path)
    from src.security import physical_key as pk

    d._wipe_spin.setValue(threshold)
    d._apply_wipe()

    assert pk.wipe_threshold() == 0
    assert "3 or more" in told[-1] and "Nothing was changed" in told[-1]
    assert d._wipe_spin.value() == 0, "the number that was refused is still shown"


def test_a_wipe_that_the_gate_refuses_is_said_in_the_dialog(qapp, monkeypatch, tmp_path):
    gsd, _asked, told = _quiet_dialog(monkeypatch, tmp_path)
    from src.security import physical_key as pk

    d = gsd.GateSetupDialog()
    monkeypatch.setattr(gsd.QMessageBox, "warning",
                        lambda *a, **k: told.append(a[2]) or gsd.QMessageBox.Yes)
    d._wipe_spin.setValue(5)
    d._apply_wipe()

    assert "Set a password or make a key first" in told[-1]
    assert pk.wipe_threshold() == 0 and d._wipe_spin.value() == 0


def test_the_drive_list_marks_a_drive_that_reports_as_built_in(qapp, monkeypatch, tmp_path):
    gsd, _asked, _told = _quiet_dialog(monkeypatch, tmp_path)
    stick, ssd = tmp_path / "stick", tmp_path / "ssd"
    monkeypatch.setattr(gsd.pk, "list_removable_drives", lambda: [stick])
    monkeypatch.setattr(gsd.pk, "list_fixed_key_drives", lambda: [ssd])

    d = gsd.GateSetupDialog()

    assert [(d._drive.itemText(i), d._drive.itemData(i)) for i in range(d._drive.count())] == [
        (str(stick), str(stick)), (f"{ssd}  (reports as built in)", str(ssd))]


def test_with_no_drive_for_a_key_the_list_says_so(qapp, monkeypatch, tmp_path):
    gsd, _asked, _told = _quiet_dialog(monkeypatch, tmp_path)

    d = gsd.GateSetupDialog()

    assert d._drive.count() == 1 and d._drive.itemData(0) is None
    assert d._drive.itemText(0) == "(no drive that can hold a key was found)"
