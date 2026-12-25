"""A file the app could not make owner-only is written all the same, and the app keeps it in a
list a status read can show, with the reason. A caller cannot read the result as a plain yes."""
from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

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
def test_what_icacls_said_goes_to_the_log_and_a_fixed_reason_is_kept(tmp_path, monkeypatch,
                                                                    caplog):
    monkeypatch.setattr(win_acl, "_unprotected", {})
    target = tmp_path / "secret.json"
    target.write_text("{}", encoding="utf-8")
    said = f"{target}: Access is denied."
    monkeypatch.setattr(win_acl.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=5, stderr=said, stdout=""))

    made = win_acl.owner_only(target)

    assert made.failed and made.reason == "icacls refused to change the permissions"
    assert win_acl.unprotected() == {str(target): "icacls refused to change the permissions"}
    assert said in caplog.text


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
def test_icacls_that_cannot_start_is_a_listed_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_unprotected", {})
    target = tmp_path / "a file"
    target.write_text("x", encoding="utf-8")

    def cannot(*_a, **_k):
        raise subprocess.TimeoutExpired("icacls", 15)
    monkeypatch.setattr(win_acl.subprocess, "run", cannot)

    assert win_acl.owner_only(target).failed
    assert str(target) in win_acl.unprotected()
