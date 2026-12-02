"""A removed recovery code cannot still open the current vault."""

import pytest

from src.security import access_gate, gate_admin, vault
from src.security.macro_storage_owner import StorageUnavailable
from tests.support.gate_home import GateHome, opens_the_vault, passes_the_gate


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def code_for(opened):
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    return code


def test_removal_with_a_closed_vault_keeps_both_files_until_it_can_open(home):
    opened = home.with_password()
    code = code_for(opened)
    before = home.everything()

    with pytest.raises(gate_admin.Refused, match="open the vault"):
        gate_admin.remove_recovery_code(None)

    assert home.everything() == before
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert gate_works and vault_opens
    try:
        removed = gate_admin.remove_recovery_code(vault.open_vault({"password": b"p0"}))
    except gate_admin.Unfinished:
        removed = False
    assert removed
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and not vault_opens


def test_an_absent_code_needs_no_vault_handle_to_report_that_it_is_absent(home):
    home.with_password()
    try:
        removed = gate_admin.remove_recovery_code(None)
    except gate_admin.Refused:
        removed = None
    assert removed is False


@pytest.mark.parametrize("unavailable", ["stale", "unreadable"])
def test_a_handle_must_still_open_and_read_the_current_vault_before_removal(
        home, monkeypatch, unavailable):
    opened = home.with_password()
    code = code_for(opened)
    before = home.everything()
    if unavailable == "stale":
        monkeypatch.setattr(opened, "is_current", lambda: False)
    else:
        def unreadable():
            raise ValueError("vault data unavailable")

        monkeypatch.setattr(opened, "load", unreadable)

    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.remove_recovery_code(opened)

    assert home.everything() == before
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert gate_works and vault_opens


def test_gate_only_removal_requires_an_explicit_choice_and_says_what_remains(home):
    opened = home.with_password()
    code = code_for(opened)
    access_gate.revoke_current_vault()

    try:
        removed = gate_admin.remove_recovery_code(None, gate_only=True)
    except gate_admin.Refused:
        removed = False
    assert removed
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and vault_opens
    assert home.recorded()[-1] == ("access_gate_recovery_code_removed",
                                   {"vault_slot_kept": True})
    assert home.unlock("p0")[1] is not None
    vault_opens = opens_the_vault(code)
    assert not vault_opens


def test_a_failed_vault_drop_reports_unfinished_and_the_next_unlock_settles_it(
        home, monkeypatch):
    opened = home.with_password()
    code = code_for(opened)

    def stopped(_self, _name):
        raise StorageUnavailable("gate vault generation changed")

    with monkeypatch.context() as patch:
        patch.setattr(vault.Vault, "drop", stopped)
        with pytest.raises(gate_admin.Unfinished, match="did not finish"):
            gate_admin.remove_recovery_code(opened)

    assert all(action != "access_gate_recovery_code_removed" for action, _ in home.recorded())
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and vault_opens
    assert home.unlock("p0")[1] is not None
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and not vault_opens


def test_a_slot_that_remains_after_a_drop_is_not_called_removed(home, monkeypatch):
    opened = home.with_password()
    code = code_for(opened)
    monkeypatch.setattr(opened, "drop", lambda _name: False)

    with pytest.raises(gate_admin.Unfinished, match="did not finish"):
        gate_admin.remove_recovery_code(opened)

    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and vault_opens


def test_supported_gate_changes_keep_a_way_to_open_the_vault(home):
    gate_admin.change_password("p0", None)
    granted, opened = home.unlock("p0")
    assert granted and opened is not None
    opened.set("note", "the node keys")
    code = code_for(opened)

    gate_admin.change_password("p1", opened)
    granted, opened = home.unlock("p1")
    assert granted and opened is not None
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    granted, opened = home.unlock("p1")
    assert granted and opened is not None
    gate_admin.set_policy("either", opened, password="p1", drives=home.drives)
    granted, opened = home.unlock("p1")
    assert granted and opened is not None
    gate_admin.set_policy("both", opened, password="p1", drives=home.drives)
    granted, opened = home.unlock("p1")
    assert granted and opened is not None
    assert gate_admin.remove_recovery_code(opened, without_code=True)
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and not vault_opens


def test_the_command_offers_gate_only_removal_after_the_vault_refusal(
        home, monkeypatch, capsys):
    opened = home.with_password()
    code = code_for(opened)
    access_gate.revoke_current_vault()
    monkeypatch.setattr("builtins.input", lambda _prompt: "YES")

    assert access_gate.remove_recovery_code_cli() == 0
    said = capsys.readouterr().out
    assert "Open the vault" in said
    assert said.strip().splitlines()[-1].startswith("The code may still open the vault's file")
    gate_works, vault_opens = passes_the_gate(code), opens_the_vault(code)
    assert not gate_works and vault_opens
