"""The firmware vault folder is checked before it is saved, because a bad one stops the next start."""
from __future__ import annotations

from src.core.firmware_vault import vault_dir_problem


def test_a_folder_that_can_be_created_and_written_has_no_problem(tmp_path):
    target = tmp_path / "new" / "vault"
    assert vault_dir_problem(str(target)) is None
    assert target.is_dir()
    assert list(target.iterdir()) == []          # the write probe leaves nothing behind


def test_an_existing_folder_has_no_problem(tmp_path):
    assert vault_dir_problem(str(tmp_path)) is None


def test_a_path_under_a_regular_file_is_a_problem(tmp_path):
    blocker = tmp_path / "notes.txt"
    blocker.write_text("not a folder", encoding="utf-8")
    problem = vault_dir_problem(str(blocker / "vault"))
    assert problem and str(blocker / "vault") in problem
    assert blocker.read_text(encoding="utf-8") == "not a folder"


def test_a_regular_file_is_a_problem(tmp_path):
    blocker = tmp_path / "notes.txt"
    blocker.write_text("not a folder", encoding="utf-8")
    assert vault_dir_problem(str(blocker))


def test_a_blank_or_relative_path_is_a_problem():
    assert vault_dir_problem("")
    assert vault_dir_problem("   ")
    assert "full path" in vault_dir_problem("firmware/vault")
