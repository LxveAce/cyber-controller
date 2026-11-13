"""The open vault as the gate hands it out: under the storage lock, and dropped when it must be."""
from __future__ import annotations

import threading

import pytest

from src.security import access_gate, macro_storage_owner
from src.security import physical_key as pk
from src.security.macro_storage_owner import StorageBusy, StorageUnavailable, require_storage_owner


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", None)
    return tmp_path


def test_a_session_yields_the_open_vault_while_holding_the_lock(gate, monkeypatch):
    opened = object()
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)

    with access_gate.vault_session() as vault:
        assert vault is opened
        require_storage_owner()

    with pytest.raises(StorageUnavailable):
        require_storage_owner()


def test_a_session_yields_none_while_the_gate_is_locked(gate):
    with access_gate.vault_session() as vault:
        assert vault is None


def test_a_session_that_does_not_wait_is_busy_while_the_lock_is_held(gate):
    holding, release = threading.Event(), threading.Event()

    def hold():
        with macro_storage_owner.storage_fence():
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(10)
        with pytest.raises(StorageBusy):
            with access_gate.vault_session(wait=False):
                pass
    finally:
        release.set()
        holder.join(10)


def test_revoking_forgets_the_open_vault(gate, monkeypatch):
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", object())
    access_gate.revoke_current_vault()
    assert access_gate.get_current_vault() is None


def test_enforce_drops_a_vault_left_open_before_it_decides(gate, monkeypatch):
    """A second pass through the gate must not keep the first pass's vault if it fails."""
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", object())
    (gate / "access_gate.json").write_text("}{ not json", encoding="utf-8")

    assert access_gate.enforce("console") is False
    assert access_gate.get_current_vault() is None


def test_the_duress_wipe_drops_the_open_vault(gate, monkeypatch):
    pk.set_admin_password("secret")
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", object())

    assert pk.trigger_duress_wipe() is True
    assert access_gate.get_current_vault() is None
    assert pk.config_state() == "wiped", "the mark of the wipe takes the gate file's place"


def test_the_duress_wipe_destroys_nothing_when_the_lock_cannot_be_taken(gate, monkeypatch):
    from contextlib import contextmanager

    pk.set_admin_password("secret")

    @contextmanager
    def unavailable(**_):
        raise StorageUnavailable("no lock")
        yield

    monkeypatch.setattr(macro_storage_owner, "storage_fence", unavailable)

    assert pk.trigger_duress_wipe() is False
    assert (gate / "access_gate.json").exists()
