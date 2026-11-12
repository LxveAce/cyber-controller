from __future__ import annotations

import importlib

import pytest


@pytest.fixture()
def v(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    import src.security.vault as _v
    importlib.reload(_v)
    return _v


def test_first_factor_create_open_roundtrip(v):
    assert v.exists() is False
    v.set_factor("password", b"hunter2")
    assert v.is_provisioned() is True
    vault = v.open_vault({"password": b"hunter2"})
    assert vault is not None
    vault.set("secret_note", "launch codes: 1234")
    assert v.open_vault({"password": b"hunter2"}).get("secret_note") == "launch codes: 1234"


def test_wrong_factor_cannot_open(v):
    v.set_factor("password", b"hunter2")
    assert v.open_vault({"password": b"WRONG"}) is None
    assert v.open_vault({"key": b"whatever"}) is None
    assert v.open_vault({}) is None


def test_data_is_ciphertext_at_rest(v, tmp_path):
    v.set_factor("password", b"pw")
    vault = v.open_vault({"password": b"pw"})
    marker = "TOP-SECRET-PLAINTEXT-MARKER"
    vault.set("data", marker)
    raw = (tmp_path / "vault.enc").read_bytes()
    assert marker.encode() not in raw
    hdr = (tmp_path / "vault.hdr.json").read_text()
    assert "pw" not in hdr.replace('"p": 1', '')


def test_two_factors_either_unlocks(v):
    v.set_factor("password", b"pw")
    v.set_factor("key", b"key-secret-bytes", unlock_with={"password": b"pw"})
    vault = v.open_vault({"password": b"pw"})
    vault.set("x", 42)
    assert v.open_vault({"key": b"key-secret-bytes"}).get("x") == 42
    assert v.open_vault({"password": b"pw"}).get("x") == 42


def test_add_factor_without_existing_raises(v):
    v.set_factor("password", b"pw")
    with pytest.raises(v.NeedExistingFactor):
        v.set_factor("key", b"new-key")          # no existing factor supplied to unwrap the DEK


def test_rekey_slot_honors_old_secret_via_unlock_with(v):
    """Replacing a slot requires its current secret to unwrap the data key before the new secret
    can protect it.
    """
    v.set_factor("password", b"old")
    v.open_vault({"password": b"old"}).set("k", "v")
    v.set_factor("password", b"new", unlock_with={"password": b"old"})
    v_new = v.open_vault({"password": b"new"})
    assert v_new is not None and v_new.get("k") == "v"
    assert v.open_vault({"password": b"old"}) is None


def test_reset_same_secret_still_self_unlocks(v):
    """An unchanged secret can unlock its own slot when unlock_with omits that factor."""
    v.set_factor("password", b"pw")
    v.open_vault({"password": b"pw"}).set("k", "v")
    v.set_factor("password", b"pw")
    assert v.open_vault({"password": b"pw"}).get("k") == "v"


def test_remove_factor_keeps_data(v):
    v.set_factor("password", b"pw")
    v.set_factor("key", b"ks", unlock_with={"password": b"pw"})
    v.open_vault({"password": b"pw"}).set("k", "v")
    v.remove_factor("password")
    assert v.open_vault({"password": b"pw"}) is None
    assert v.open_vault({"key": b"ks"}).get("k") == "v"


def test_cannot_remove_last_factor(v):
    v.set_factor("password", b"pw")
    v.remove_factor("password")                  # refused (would orphan the data)
    assert v.open_vault({"password": b"pw"}) is not None


def test_vault_set_concurrent_writes_do_not_lose_updates(v, monkeypatch):
    """Node provisioning and secure storage use separate locks on a shared vault. Concurrent
    writes need a common lock across the whole update or one save can discard the other's key.
    """
    import threading
    import time

    v.set_factor("password", b"pw")
    vault = v.open_vault({"password": b"pw"})

    # Widen the gap between load and save to expose an unprotected update.
    orig_save = v.Vault.save

    def slow_save(self, data):
        time.sleep(0.3)
        return orig_save(self, data)

    monkeypatch.setattr(v.Vault, "save", slow_save)

    start = threading.Barrier(2)

    def writer(key, value):
        start.wait()
        vault.set(key, value)

    ta = threading.Thread(target=writer, args=("alpha", 1))
    tb = threading.Thread(target=writer, args=("beta", 2))
    ta.start()
    tb.start()
    ta.join()
    tb.join()

    final = v.open_vault({"password": b"pw"}).load()
    assert final.get("alpha") == 1
    assert final.get("beta") == 2


def test_vault_load_truncated_raises_clean_valueerror(tmp_path, monkeypatch):
    """A file too short for a nonce and tag must raise ValueError without returning plaintext."""
    import os

    import src.security.vault as vaultmod
    bad = tmp_path / "vault.enc"
    bad.write_bytes(b"\x00" * 8)  # < 12 (nonce) + 16 (tag)
    monkeypatch.setattr(vaultmod, "_data_path", lambda: bad)
    vd = vaultmod.Vault(os.urandom(32))
    with pytest.raises(ValueError, match="corrupt or tampered"):
        vd.load()


def test_vault_load_tampered_raises_clean_valueerror(tmp_path, monkeypatch):
    """Authentication failures should surface as the same ValueError as truncation."""
    import os

    import src.security.vault as vaultmod
    bad = tmp_path / "vault.enc"
    bad.write_bytes(os.urandom(12 + 32))  # nonce + bogus ct/tag → InvalidTag on decrypt
    monkeypatch.setattr(vaultmod, "_data_path", lambda: bad)
    vd = vaultmod.Vault(os.urandom(32))
    with pytest.raises(ValueError, match="corrupt or tampered"):
        vd.load()


def test_factors_on_truncated_header_fails_closed(v):
    """A truncated header can still look provisioned. The status command needs an empty factor
    list if the header can't be decoded.
    """
    v.set_factor("password", b"hunter2")
    v._hdr_path().write_text("", encoding="utf-8")
    assert v.is_provisioned() is True
    assert v.factors() == []


def test_factors_on_non_dict_header_fails_closed(v):
    v.set_factor("password", b"hunter2")
    v._hdr_path().write_text("null", encoding="utf-8")   # valid JSON, wrong type
    assert v.factors() == []


def test_set_factor_refuses_reprovision_on_unreadable_header(v):
    """A missing header and a temporarily unreadable one can both look empty. Replacing the data
    key would orphan the encrypted node and container keys. Leave the vault untouched until
    the header can be read.
    """
    v.set_factor("password", b"hunter2")
    v.open_vault({"password": b"hunter2"}).set("secret", "keep-me")
    good_hdr = v._hdr_path().read_bytes()
    enc_before = v._data_path().read_bytes()

    v._hdr_path().write_text("{ this is not valid json", encoding="utf-8")
    with pytest.raises(v.NeedExistingFactor):
        v.set_factor("password", b"new-password")

    assert v._data_path().read_bytes() == enc_before
    v._hdr_path().write_bytes(good_hdr)
    assert v.open_vault({"password": b"hunter2"}).get("secret") == "keep-me"


def test_set_factor_refuses_reprovision_when_only_data_present(v):
    """Existing ciphertext without a header still belongs to its original key. Never provision
    over it.
    """
    v.set_factor("password", b"pw")
    v.open_vault({"password": b"pw"}).set("x", 1)
    v._hdr_path().unlink()                                 # header gone, vault.enc remains
    assert v.exists() is True
    with pytest.raises(v.NeedExistingFactor):
        v.set_factor("password", b"pw")


def test_set_factor_still_provisions_on_true_clean_slate(v):
    assert v.exists() is False
    v.set_factor("password", b"first")
    assert v.open_vault({"password": b"first"}) is not None


def test_vault_save_is_atomic_a_failed_commit_keeps_old_data(v, monkeypatch):
    """A failed atomic replacement must preserve the last complete ciphertext. Truncating in
    place could lose every stored key.
    """
    import os

    v.set_factor("password", b"pw")
    v.open_vault({"password": b"pw"}).set("a", 1)

    def boom(*_a, **_k):
        raise OSError("simulated power loss at commit")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        v.open_vault({"password": b"pw"}).set("b", 2)

    # Reopening only reads, so os.replace can stay patched.
    reopened = v.open_vault({"password": b"pw"})
    assert reopened is not None
    data = reopened.load()
    assert data.get("a") == 1
    assert "b" not in data


def test_save_hdr_is_atomic_a_failed_commit_keeps_the_vault_openable(v, monkeypatch):
    """The header holds the only wrapped copy of the data key. A failed rekey must leave the old
    header and factor usable.
    """
    import os

    v.set_factor("password", b"old")
    v.open_vault({"password": b"old"}).set("k", "v")

    def boom(*_a, **_k):
        raise OSError("simulated power loss at commit")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        v.set_factor("password", b"new", unlock_with={"password": b"old"})

    # Neither read needs os.replace.
    assert v.factors() == ["password"]
    assert v.open_vault({"password": b"old"}).get("k") == "v"


def test_set_factor_on_header_missing_salt_raises_need_existing(v):
    """The password command handles NeedExistingFactor if the header lacks a salt."""
    import json as _json
    v.set_factor("password", b"hunter2")
    hdr = _json.loads(v._hdr_path().read_text(encoding="utf-8"))
    hdr.pop("salt", None)
    v._hdr_path().write_text(_json.dumps(hdr), encoding="utf-8")
    with pytest.raises(v.NeedExistingFactor):
        v.set_factor("password", b"newpass", unlock_with={"password": b"hunter2"})


def test_a_handle_goes_stale_when_the_vault_is_replaced_under_it(v):
    """Another process removes the vault and sets up a new one. A save through the old handle
    would write data the new header cannot open, so it is refused."""
    from src.security.macro_storage_owner import StorageUnavailable

    v.set_factor("password", b"one")
    handle = v.open_vault({"password": b"one"})
    handle.set("note", "first vault")
    assert handle.is_current() is True

    v._hdr_path().unlink()
    v._data_path().unlink()
    v.set_factor("password", b"two")

    assert handle.is_current() is False
    with pytest.raises(StorageUnavailable):
        handle.save({"note": "written through a stale handle"})
    with pytest.raises(StorageUnavailable):
        handle.set("note", "written through a stale handle")
    assert v.open_vault({"password": b"two"}).load() == {}


def test_a_handle_stays_current_through_a_password_change(v):
    v.set_factor("password", b"one")
    handle = v.open_vault({"password": b"one"})

    v.set_factor("password", b"two", unlock_with={"password": b"one"})

    assert handle.is_current() is True
    handle.set("note", "kept")
    assert v.open_vault({"password": b"two"}).get("note") == "kept"


def test_a_handle_is_stale_once_the_data_it_saw_is_gone(v):
    """Data that was there and is gone was removed on purpose, by a wipe or by hand. A later
    save must not put a file back in its place."""
    from src.security.macro_storage_owner import StorageUnavailable

    v.set_factor("password", b"one")
    handle = v.open_vault({"password": b"one"})
    handle.set("note", "kept")

    v._data_path().unlink()

    assert handle.is_current() is False
    with pytest.raises(StorageUnavailable):
        handle.set("note", "back again")
    assert not v._data_path().exists()


def test_a_handle_made_directly_from_a_key_is_always_current(v):
    """Tests and tools build ``Vault(dek)`` without opening a vault on disk."""
    assert v.Vault(b"k" * 32).is_current() is True


def test_get_bounded_reads_an_entry_without_creating_anything(v):
    v.set_factor("password", b"one")
    handle = v.open_vault({"password": b"one"})
    assert handle.get_bounded("missing", "fallback") == "fallback"
    assert not v._data_path().exists(), "a read created the data file"

    handle.set("container", "abc")
    assert handle.get_bounded("container") == "abc"
    assert handle.get_bounded("missing", "fallback") == "fallback"


def test_get_bounded_refuses_a_stale_handle(v):
    from src.security.macro_storage_owner import StorageUnavailable

    v.set_factor("password", b"one")
    handle = v.open_vault({"password": b"one"})
    v._hdr_path().unlink()
    v.set_factor("password", b"two")
    with pytest.raises(StorageUnavailable):
        handle.get_bounded("container")
