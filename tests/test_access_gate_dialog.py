"""The unlock dialog, offscreen: what it asks for, and that a recovery code goes through it."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QDialog  # noqa: E402

from src.security import gate_admin  # noqa: E402
from src.security import physical_key as pk  # noqa: E402
from src.ui.qtshell import access_gate_dialog as dialog  # noqa: E402
from tests.support.gate_home import GateHome  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def test_a_gate_without_a_recovery_code_shows_no_field_for_one(qapp, home):
    home.with_password("p0")

    shown = dialog._GateDialog()

    assert shown._pw_edit is not None and shown._code_edit is None


def test_a_gate_with_only_a_key_takes_the_code_when_the_key_is_lost(qapp, home):
    opened = home.with_key()
    code = gate_admin.make_recovery_code(opened)
    (home.stick / pk.KEY_FILENAME).unlink()
    shown = dialog._GateDialog()
    assert shown._pw_edit is None and shown._code_edit is not None

    shown._code_edit.setText("  " + code.lower() + " ")
    shown._attempt()

    assert shown.result() == QDialog.Accepted
    assert pk.recovery_match(shown._accepted_pw) is not None


def test_the_code_field_is_used_before_the_password_field(qapp, home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    shown = dialog._GateDialog()

    shown._pw_edit.setText("a password nobody remembers")
    shown._code_edit.setText(code)
    shown._attempt()

    assert shown.result() == QDialog.Accepted and shown._accepted_pw == code


def test_a_mistyped_code_is_named_and_stays_in_its_field_to_be_corrected(qapp, home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    slip = code[:-1] + ("0" if code[-1] != "0" else "1")
    shown = dialog._GateDialog()

    shown._code_edit.setText(slip)
    shown._attempt()

    assert shown.result() != QDialog.Accepted
    assert "a character mistyped" in shown._status.text()
    assert shown._code_edit.text() == slip


def test_the_dialog_closes_when_an_attempt_sets_the_wipe_off(qapp, home, monkeypatch):
    from src.security import secure_store

    monkeypatch.setattr(secure_store, "_DIR", home.state / "secure")
    home.with_password("p0")
    gate_admin.set_duress_wipe(3)
    shown = dialog._GateDialog()
    closed = []
    shown.rejected.connect(lambda: closed.append(True))

    for _ in range(3):
        assert closed == [], "the dialog closed before the wipe ran"
        shown._pw_edit.setText("not the password")
        shown._attempt()

    assert pk.config_state() == "wiped"
    assert closed == [True], "the dialog went on asking after the wipe"
    assert shown.result() == QDialog.Rejected and shown._accepted_pw is None
