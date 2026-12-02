"""A test that uses tests/support/gate_home.py never asks the system which drives it has.

GateHome stands in for every kind of drive discovery with the test's own folders. The system's
own lists are replaced by a stand-in that ends the test, whatever catches errors on the way, so
a gate test that would reach them fails here and everywhere else.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.security import access_gate, gate_admin
from src.security import physical_key as pk
from tests.support.gate_home import GateHome, ReachedTheMachine


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def test_every_list_of_drives_is_the_test_s_own(home):
    assert pk.key_folders() == home.drives
    assert pk.key_drives() == [pk.KeyDrive(home.stick, True)]
    assert pk.list_fixed_key_drives() == []
    for discovery in (pk._windows_drives, pk._mounted_media):
        with pytest.raises(ReachedTheMachine):
            discovery()


def test_the_cli_policy_change_uses_only_the_stand_in_key_folder(home, monkeypatch):
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    access_gate.revoke_current_vault()
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.unlock("p0")[1])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")

    access_gate.set_policy_cli("both")

    assert pk.present_key_drive() == pk.KeyDrive(home.stick, True)


def test_no_test_file_keeps_the_system_s_own_drive_discovery():
    # A reference taken when a test file is imported is the real function, from before the
    # suite's fixtures put a machine with no drives in its place. Called later, it reads the
    # drives of the computer the tests run on.
    import ast
    kept = []
    for path in sorted(Path(__file__).parent.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            kept += [f"{path.name}:{node.lineno}" for node in ast.walk(statement)
                     if isinstance(node, ast.Attribute)
                     and node.attr in ("_windows_drives", "_mounted_media")]
    assert kept == []


def test_the_answer_of_windows_to_which_drives_it_has_is_read_letter_by_letter():
    types = {"C:\\": 3, "E:\\": 2, "Z:\\": 4}

    found = pk._drives_from((1 << 2) | (1 << 4) | (1 << 25), lambda top: types.get(top, 0))

    assert found == [(Path("C:\\"), 3), (Path("E:\\"), 2), (Path("Z:\\"), 4)]
    assert pk._drives_from(0, lambda top: types.get(top, 0)) == []
