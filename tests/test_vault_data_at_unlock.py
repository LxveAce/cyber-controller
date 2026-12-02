"""Unlock reports when the header opens but the protected data does not."""

import pytest

from src.security import access_gate, gate_admin
from tests.support.gate_home import GateHome, passes_the_gate


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def test_unlock_rejects_a_handle_whose_data_cannot_be_read(home, monkeypatch, capsys):
    opened = home.with_password()
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    (home.state / "vault.enc").write_bytes(b"broken ciphertext")
    access_gate.revoke_current_vault()
    monkeypatch.setattr(access_gate, "_unlock_console", lambda: (True, "p0"))

    assert access_gate.enforce("console")
    said = capsys.readouterr().err
    assert access_gate.get_current_vault() is None
    assert "protected data cannot be read" in said
    with pytest.raises(gate_admin.NeedsOpenVault) as caught:
        gate_admin.remove_recovery_code(None)
    refusal = str(caught.value)
    assert "Use your own matching backup of the vault header and data if you have one." in refusal
    assert "remove it from the gate" in refusal
    assert passes_the_gate(code)


def test_gate_off_still_refuses_an_unreadable_data_file(home, capsys):
    opened = home.with_password()
    gate_admin.remove_gate(opened)
    (home.state / "vault.enc").write_bytes(b"broken ciphertext")
    access_gate.revoke_current_vault()

    assert access_gate.enforce("console") is False
    assert access_gate.get_current_vault() is None
    assert "protected data cannot be read" in capsys.readouterr().err
    assert "matching backup" in access_gate.why_refused()
