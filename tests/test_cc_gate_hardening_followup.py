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


@pytest.mark.skipif(sys.platform != "win32", reason="win_acl ctypes SID resolution is Windows-only")
def test_win_acl_ctypes_resolves_sid():
    from src.security.win_acl import _token_user_sid_ctypes
    sid = _token_user_sid_ctypes()
    # Without explicit ctypes signatures, truncated handles or pointers can prevent SID lookup
    # on 64-bit Windows.
    assert sid is not None and sid.startswith("S-1-"), f"expected a resolved SID, got {sid!r}"
