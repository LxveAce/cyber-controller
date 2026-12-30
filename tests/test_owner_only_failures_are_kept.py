"""A file the app could not make owner-only is written all the same, and the app keeps it in a
list a status read can show, with the reason. A caller cannot read the result as a plain yes."""
from __future__ import annotations

import ctypes
import sys

import pytest

from src.security import physical_key as pk
from src.security import win_acl

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="NTFS permissions")


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setattr(pk, "_N", 2 ** 4)
    monkeypatch.setattr(win_acl, "_unprotected", {})
    return tmp_path / "access_gate.json"


@windows_only
def test_a_gate_file_left_on_its_inherited_permissions_is_listed(gate, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: False)

    pk.set_admin_password("a password")

    assert gate.exists(), "the gate file must still be written"
    assert str(gate) in win_acl.unprotected()


@windows_only
def test_a_windows_refusal_is_logged_and_listed_until_the_next_repair(tmp_path, monkeypatch,
                                                                     caplog):
    monkeypatch.setattr(win_acl, "_unprotected", {})
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    load = ctypes.WinDLL
    advapi = load("advapi32", use_last_error=True)
    advapi.SetNamedSecurityInfoW = lambda *_args: 5
    with monkeypatch.context() as change:
        change.setattr(ctypes, "WinDLL", lambda name, **kw: (
            advapi if name == "advapi32" else load(name, **kw)))
        made = win_acl.secure_dir(folder)

    assert made.failed and not made.applied
    assert made.reason == "the explicit ACL could not be replaced"
    assert win_acl.unprotected() == {str(folder): made.reason}
    assert str(ctypes.WinError(5)) in caplog.text
    assert win_acl.secure_dir(folder).applied
    assert win_acl.unprotected() == {}


@windows_only
def test_a_path_that_is_not_there_is_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_unprotected", {})
    gone = tmp_path / "gone.json"

    made = win_acl.owner_only(gone)

    assert made.failed
    assert win_acl.unprotected() == {str(gone): "the file was not there to protect"}


@windows_only
def test_a_later_success_takes_the_file_off_the_list(gate, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: False)
    pk.set_admin_password("a password")
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)

    pk.set_admin_password("another password")

    assert str(gate) not in win_acl.unprotected()


def test_the_result_cannot_be_read_as_a_yes_or_no(tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    target = tmp_path / "a file"
    target.write_text("x", encoding="utf-8")

    made = win_acl.owner_only(target)

    with pytest.raises(TypeError):
        bool(made)


def test_off_windows_nothing_is_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_unprotected", {})
    monkeypatch.setattr(win_acl.sys, "platform", "linux")
    target = tmp_path / "a file"
    target.write_text("x", encoding="utf-8")

    made = win_acl.owner_only(target)

    assert not made.failed and not made.applied
    assert win_acl.unprotected() == {}


@windows_only
def test_a_failed_repair_does_not_guess_which_rights_remain(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(win_acl, "_unprotected", {})
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(win_acl, "_token_user_sid_ctypes", lambda: None)

    made = win_acl.secure_dir(folder)

    assert made.failed and str(folder) in win_acl.unprotected()
    assert made.reason in caplog.text
    assert "is left on its inherited ACL" not in caplog.text
