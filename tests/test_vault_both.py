"""The policy ``both`` in the encrypted vault: the password and the key together open it, and a
recovery code is the one other way in.

Every test runs on a scratch state folder, with a folder standing in for the stick. A copied
vault is a copy of the header, the data file and the key file in another folder, opened with no
gate in front of it: what someone who took the files would try.
"""
from __future__ import annotations

import shutil

import pytest

from src.security import vault
from tests.support.gate_home import GateHome

P = b"the password"
K = bytes(range(32))
R = b"r" * 32
STORED = {"node_keys": {"node-1": "00112233445566778899aabbccddeeff"},
          "secure_container_key": "ab" * 32}


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def reads_what_was_stored(secrets: dict) -> bool:
    opened = vault.open_vault(secrets)
    return opened is not None and all(opened.get(name) == value for name, value in STORED.items())


def copied_elsewhere(home, monkeypatch) -> None:
    copy = home.root / "copy"
    copy.mkdir()
    for name in ("vault.hdr.json", "vault.enc"):
        shutil.copy2(home.state / name, copy / name)
    monkeypatch.setenv("CC_VAULT_DIR", str(copy))


def a_joint_vault(home) -> None:
    vault.set_factor(vault.JOINT, vault.joint_secret(P, K))
    opened = vault.open_vault({"password": P, "key": K})
    for name, value in STORED.items():
        opened.set(name, value)
    opened.stage("recovery", R)
    opened.promote("recovery")
    assert sorted(vault.factors()) == ["both", "recovery"]


# -- decision 1: one joint slot -----------------------------------------------------------------

ROWS = {
    "the password and the key": ({"password": P, "key": K}, True),
    "the recovery code alone": ({"recovery": R}, True),
    "the key alone": ({"key": K}, False),
    "the password alone": ({"password": P}, False),
    "the password with another key": ({"password": P, "key": bytes(32)}, False),
    "another password with the key": ({"password": b"the passwore", "key": K}, False),
    "the two swapped": ({"password": K, "key": P}, False),
    "a byte moved from the key to the password": (
        {"password": P + K[:1], "key": K[1:] + b"\0"}, False),
    "the joint secret given as the key": ({"key": "joint"}, False),
    "the joint secret given as the password": ({"password": "joint"}, False),
}


@pytest.mark.parametrize("row", ROWS)
def test_a_copied_joint_vault_opens_only_with_the_password_and_the_key_together(
        home, monkeypatch, row):
    a_joint_vault(home)
    copied_elsewhere(home, monkeypatch)
    secrets, opens = ROWS[row]
    secrets = {name: vault.joint_secret(P, K) if secret == "joint" else secret
               for name, secret in secrets.items()}

    assert reads_what_was_stored(secrets) is opens


def test_the_joint_secret_is_made_by_one_pair_only():
    made = vault.joint_secret(P, K)

    assert made not in (P, K, P + K, K + P)
    assert vault.joint_secret(P + K[:1], K[1:] + b"\0") != made
    assert vault.joint_secret(K, K) != vault.joint_secret(K[:31], K)
    for password, key in ((P, K[:31]), (P, K + b"\0"), (b"", K), (P, "text")):
        with pytest.raises(ValueError):
            vault.joint_secret(password, key)


def test_with_one_factor_the_default_both_keeps_its_single_slot(home):
    home.with_password("p0")
    assert vault.factors() == ["password"]
    assert vault.open_vault({"password": b"p0"}) is not None


def test_with_only_a_key_the_default_both_keeps_its_single_slot(home):
    home.with_key()
    assert vault.factors() == ["key"]
    assert vault.open_vault({"key": home.key()}) is not None
