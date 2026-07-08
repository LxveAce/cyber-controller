"""Changing the admin password must re-key the vault and update the gate together.
Committing the verifier first can strand the data key behind a password the gate no longer
accepts.
"""

from __future__ import annotations

import pytest

from src.security import access_gate
from src.security import physical_key as pk
from src.security import vault


@pytest.fixture
def gate_and_vault(tmp_path, monkeypatch):
    # Both modules read their paths from the environment on each call.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    return tmp_path


def _feed_getpass(monkeypatch, pairs):
    """Answer getpass by matching a substring of the prompt (order-independent, each consumed once)."""
    queue = list(pairs)

    def fake(prompt=""):
        for i, (sub, val) in enumerate(queue):
            if sub in prompt:
                return queue.pop(i)[1]
        raise AssertionError(f"unexpected getpass prompt: {prompt!r}")

    monkeypatch.setattr(access_gate.getpass, "getpass", fake)


def _provision(monkeypatch, password):
    _feed_getpass(monkeypatch, [("New admin password", password), ("Confirm", password)])
    assert access_gate.set_password_cli() == 0


def test_password_change_rekeys_vault_in_sync(gate_and_vault, monkeypatch):
    _provision(monkeypatch, "old")
    assert vault.open_vault({"password": b"old"}) is not None
    vault.open_vault({"password": b"old"}).set("note", "launch codes")

    _feed_getpass(monkeypatch, [("Current admin password", "old"),
                                ("New admin password", "new"), ("Confirm", "new")])
    assert access_gate.set_password_cli() == 0

    assert pk.verify_admin_password("new") is True
    assert pk.verify_admin_password("old") is False
    v_new = vault.open_vault({"password": b"new"})
    assert v_new is not None and v_new.get("note") == "launch codes"
    assert vault.open_vault({"password": b"old"}) is None


def test_password_change_falls_back_when_key_not_a_vault_slot(gate_and_vault, monkeypatch):
    """A USB key registered with the gate may have no vault slot. Even with the key
    inserted, changing the password then requires the current admin password.
    """
    _provision(monkeypatch, "old")
    vault.open_vault({"password": b"old"}).set("note", "keep")

    usb = gate_and_vault / "usb"
    usb.mkdir()
    pk.create_physical_key(usb)
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [usb])

    assert pk.has_physical_key() is True
    assert "key" not in vault.factors()
    assert pk.present_key_secret() is not None

    _feed_getpass(monkeypatch, [("Current admin password", "old"),
                                ("New admin password", "new"), ("Confirm", "new")])
    assert access_gate.set_password_cli() == 0

    assert pk.verify_admin_password("new") is True
    v_new = vault.open_vault({"password": b"new"})
    assert v_new is not None and v_new.get("note") == "keep"
    assert vault.open_vault({"password": b"old"}) is None


def test_wrong_current_password_aborts_without_desync(gate_and_vault, monkeypatch):
    _provision(monkeypatch, "old")
    vault.open_vault({"password": b"old"}).set("note", "keep")

    _feed_getpass(monkeypatch, [("Current admin password", "WRONG"),
                                ("New admin password", "new"), ("Confirm", "new")])
    assert access_gate.set_password_cli() == 2

    assert pk.verify_admin_password("old") is True
    assert pk.verify_admin_password("new") is False
    v_old = vault.open_vault({"password": b"old"})
    assert v_old is not None and v_old.get("note") == "keep"
