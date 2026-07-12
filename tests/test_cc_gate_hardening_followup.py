"""A gate config must be a JSON object. Other shapes must fail closed and leave recovery
available. The Windows ACL fallback needs the full token SID to restrict access to secrets.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

from src.security import physical_key as pk


@pytest.mark.parametrize("body", ["[]", "null", "123", '"a string"', "true"])
def test_valid_json_but_not_object_is_corrupt(body, tmp_path, monkeypatch):
    cfgfile = tmp_path / "access_gate.json"
    cfgfile.write_text(body, encoding="utf-8")
    monkeypatch.setattr(pk, "_config_path", lambda: pathlib.Path(cfgfile))
    cfg = pk.load_config()
    assert cfg.get("__corrupt__") is True
    assert pk.config_is_corrupt() is True
    assert pk.is_configured() is False


def test_record_failed_attempt_does_not_launder_a_corrupt_config(tmp_path, monkeypatch):
    """Failed attempts can reach the counter before authentication. Saving an unreadable
    config would strip the corruption marker and replace the gate with empty defaults,
    risking unauthorized access or loss of vault access. Leave the file untouched.
    """
    cfgfile = tmp_path / "access_gate.json"
    monkeypatch.setattr(pk, "_config_path", lambda: pathlib.Path(cfgfile))
    pk.set_admin_password("hunter2")
    assert pk.is_configured() is True
    cfgfile.write_text("{ this is not valid json", encoding="utf-8")
    assert pk.config_is_corrupt() is True

    pk.record_failed_attempt(allow_wipe=False)

    assert pk.config_is_corrupt() is True
    assert pk.is_configured() is False
    assert "__corrupt__" not in cfgfile.read_text(encoding="utf-8")


def test_owner_can_still_recover_a_corrupt_config_by_reconfiguring(tmp_path, monkeypatch):
    """Only counter updates must leave corrupt configs untouched. The owner still needs
    to recover by setting a new admin password.
    """
    cfgfile = tmp_path / "access_gate.json"
    monkeypatch.setattr(pk, "_config_path", lambda: pathlib.Path(cfgfile))
    cfgfile.write_text("{ corrupt", encoding="utf-8")
    assert pk.config_is_corrupt() is True

    pk.set_admin_password("recovered")

    assert pk.config_is_corrupt() is False
    assert pk.is_configured() is True
    assert pk.verify_admin_password("recovered") is True


@pytest.mark.skipif(sys.platform != "win32", reason="win_acl ctypes SID resolution is Windows-only")
def test_win_acl_ctypes_resolves_sid():
    from src.security.win_acl import _token_user_sid_ctypes
    sid = _token_user_sid_ctypes()
    # Without explicit ctypes signatures, truncated handles or pointers can prevent SID lookup
    # on 64-bit Windows.
    assert sid is not None and sid.startswith("S-1-"), f"expected a resolved SID, got {sid!r}"
