"""Reusing a key requires preserving nonce counters. A race during stale lock recovery must
never give two writers the same counters.
"""
from __future__ import annotations

import os

import pytest

from src.core import node_provision as NP

FAKE_KEY = bytes(range(32))


def _raw(vault, node_id):
    return vault.get(NP._VAULT_NS)[str(node_id)]


class _Vault:
    """Dict-backed vault: get() returns a deep copy (disk read), set() replaces (disk write)."""

    def __init__(self):
        import copy
        self._copy = copy.deepcopy
        self._d = {}

    def get(self, key, default=None):
        return self._copy(self._d.get(key, default))

    def set(self, key, value):
        self._d[key] = self._copy(value)


def test_overwrite_same_key_preserves_nonce_cursors():
    v = _Vault()
    NP.provision_node(v, 5, key=FAKE_KEY)
    tbl = v.get(NP._VAULT_NS)
    tbl["5"].update(tx_epoch=7, tx_counter=42, rx_epoch=3, rx_highest=99)
    v.set(NP._VAULT_NS, tbl)

    NP.provision_node(v, 5, key=FAKE_KEY, label="relabel", overwrite=True)

    rec = _raw(v, 5)
    assert rec["tx_epoch"] == 7
    assert rec["tx_counter"] == 42
    assert rec["rx_epoch"] == 3
    assert rec["rx_highest"] == 99
    assert rec["label"] == "relabel"


def test_overwrite_different_key_resets_cursors():
    """A different key starts a new nonce space."""
    v = _Vault()
    NP.provision_node(v, 5, key=FAKE_KEY)
    tbl = v.get(NP._VAULT_NS)
    tbl["5"].update(tx_epoch=7, tx_counter=42)
    v.set(NP._VAULT_NS, tbl)

    NP.provision_node(v, 5, key=bytes([9]) * 32, overwrite=True)

    rec = _raw(v, 5)
    assert rec["tx_epoch"] == 0
    assert rec["tx_counter"] == 0


def test_toctou_recreated_fresh_lock_is_not_stolen(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    lockpath = str(tmp_path / NP._LOCK_NAME)
    with open(lockpath, "wb"):
        pass
    os.utime(lockpath, (0, 0))  # far in the past -> _stat_if_stale pins it as stale

    real_rename = os.rename
    swapped = {"done": False}

    def racing_rename(src, dst):
        # Replace the stale file just before the rename, as a competing writer could.
        if (not swapped["done"] and os.path.normpath(src) == os.path.normpath(lockpath)
                and ".stale." in os.fspath(dst)):
            swapped["done"] = True
            os.unlink(lockpath)
            fd = os.open(lockpath, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)  # new inode+mtime
            os.close(fd)
        return real_rename(src, dst)

    monkeypatch.setattr(os, "rename", racing_rename)

    # The moved inode belongs to a live writer. Restore its lock and time out.
    with pytest.raises(NP.NodeProvisionError):
        NP._acquire_file_lock(timeout=0.3, stale=30.0)
    assert swapped["done"], "the steal/TOCTOU path was never exercised"
    assert os.path.exists(lockpath), "the fresh lock was not restored (it was stolen)"


def test_genuinely_stale_lock_still_stolen(tmp_path, monkeypatch):
    """A stale lock with unchanged identity can be reclaimed."""
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    lockpath = str(tmp_path / NP._LOCK_NAME)
    with open(lockpath, "wb"):
        pass
    os.utime(lockpath, (0, 0))

    handle = NP._acquire_file_lock(timeout=1.0, stale=30.0)
    try:
        assert handle is not None
        assert os.path.exists(lockpath)
        assert list(tmp_path.glob(NP._LOCK_NAME + ".stale.*")) == []
    finally:
        NP._release_file_lock(handle)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
