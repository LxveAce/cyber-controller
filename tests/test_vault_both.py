"""Under the both policy, opening the vault requires the password and key together or a recovery
code. Copy the header, data and key file to test the vault independently of the gate. A
temporary folder stands in for the USB key.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.security import access_gate, gate_admin, recovery_code, vault
from src.security import physical_key as pk
from tests.support.gate_home import Died, GateHome, assert_secret_absent, assert_vault_proof_hides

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
    assert opened is not None, "the pair does not open the joint slot"
    for name, value in STORED.items():
        opened.set(name, value)
    opened.stage("recovery", R)
    opened.promote("recovery")
    assert sorted(vault.factors()) == ["both", "recovery"]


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


def a_gate_with_both(home, *, code: bool = True):
    """Start with separate slots for the password and key under the default policy. End the
    session and return the confirmed recovery code if present.
    """
    opened = home.with_password("p0")
    for name, value in STORED.items():
        opened.set(name, value)
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    made = None
    if code:
        made = gate_admin.make_recovery_code(opened)
        gate_admin.confirm_recovery_code(made, opened)
    access_gate.revoke_current_vault()
    assert {"password", "key"} <= set(vault.factors())
    return made


def candidates(home) -> list[str]:
    return [path.name for path in home.state.iterdir() if path.name.endswith(".candidate")]


def needs_both(home, code) -> None:
    """The header holds the joint slot and the code's, and every row of the copied vault holds."""
    assert sorted(vault.factors()) == ["both", "recovery"] and vault.staged() == []
    assert reads_what_was_stored({"password": b"p0", "key": home.key()})
    assert not reads_what_was_stored({"password": b"p0"})
    assert not reads_what_was_stored({"key": home.key()})
    if code is not None:
        assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    assert candidates(home) == []


def still_old(home) -> None:
    assert {"password", "key"} <= set(vault.factors())
    assert reads_what_was_stored({"password": b"p0"})
    assert reads_what_was_stored({"key": home.key()})


def test_a_full_unlock_with_a_confirmed_code_changes_the_vault_over_to_need_both(home):
    code = a_gate_with_both(home)
    before = json.loads(home.header.read_text("utf-8"))

    granted, opened = home.unlock("p0")

    assert granted and opened is not None and opened.get("node_keys") == STORED["node_keys"]
    needs_both(home, code)
    after = json.loads(home.header.read_text("utf-8"))
    assert (after["salt"], after["check"]) == (before["salt"], before["check"])
    assert gate_admin.vault_both() == "done"
    assert opened.is_current(), "the session's vault is still the vault on disk"


@pytest.mark.parametrize("row", ROWS)
def test_a_copy_of_a_vault_that_was_changed_over_holds_every_row(home, monkeypatch, row):
    code = a_gate_with_both(home)
    home.unlock("p0")
    key = home.key()
    copied_elsewhere(home, monkeypatch)
    stick = home.root / "copied-stick"
    stick.mkdir()
    shutil.copy2(home.stick / pk.KEY_FILENAME, stick / pk.KEY_FILENAME)
    copied_key = pk._read_key_secret(stick / pk.KEY_FILENAME)
    assert copied_key == key
    secrets, opens = ROWS[row]
    stand_ins = {P: b"p0", K: copied_key, R: recovery_code.secret(code)}
    secrets = {name: vault.joint_secret(b"p0", copied_key) if secret == "joint" else
               stand_ins.get(secret, secret) for name, secret in secrets.items()}

    assert reads_what_was_stored(secrets) is opens


def test_without_a_confirmed_code_the_unlock_changes_nothing_and_says_it_waits(home):
    a_gate_with_both(home, code=False)
    before = home.header.read_bytes()

    granted, opened = home.unlock("p0")

    assert granted and opened is not None
    assert home.header.read_bytes() == before
    still_old(home)
    assert gate_admin.vault_both() == "waiting"


def test_a_code_that_only_waits_to_be_confirmed_is_no_way_out(home):
    a_gate_with_both(home, code=False)
    opened = home.unlock("p0")[1]
    gate_admin.make_recovery_code(opened)
    before = home.header.read_bytes()

    home.unlock("p0")

    assert home.header.read_bytes() == before and gate_admin.vault_both() == "waiting"


def test_a_code_that_waits_beside_a_confirmed_one_is_kept_by_the_change_over(home):
    first = a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})
    second = gate_admin.make_recovery_code(opened)

    home.unlock("p0")

    assert sorted(vault.factors()) == ["both", "recovery"]
    assert vault.staged() == ["recovery"]
    assert reads_what_was_stored({"recovery": recovery_code.secret(first)})
    assert reads_what_was_stored({"recovery": recovery_code.secret(second)})
    assert pk.recovery_pending()


@pytest.mark.parametrize("how", ["the recovery code", "the password alone, under either"])
def test_a_start_that_presents_less_than_both_changes_nothing(home, monkeypatch, how):
    code = a_gate_with_both(home)
    before = home.header.read_bytes()
    if how == "the recovery code":
        assert home.unlock(code)[1] is not None
    else:
        pk.set_policy("either")
        assert gate_admin.settle("p0", []) is not None

    assert home.header.read_bytes() == before


def test_a_password_change_cut_short_is_finished_before_the_change_over(home):
    code = a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})
    opened.stage("password", b"p1")
    pk.set_admin_password("p1")          # the process ended before the vault's promotion

    granted, _opened = home.unlock("p1")

    assert granted
    assert sorted(vault.factors()) == ["both", "recovery"] and vault.staged() == []
    assert reads_what_was_stored({"password": b"p1", "key": home.key()})
    assert not reads_what_was_stored({"password": b"p0", "key": home.key()})
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})


def test_a_key_change_cut_short_is_finished_before_the_change_over(home):
    a_gate_with_both(home)
    old = home.key()
    opened = vault.open_vault({"password": b"p0"})
    kid, new = pk.new_key()
    pk.stage_key_file(home.stick, kid, new)
    opened.stage("key", new)
    pk.stage_key_verifier(kid, new)      # the process ended before the rename

    granted, _opened = home.unlock("p0")

    assert granted and home.key() == new
    assert sorted(vault.factors()) == ["both", "recovery"] and vault.staged() == []
    assert reads_what_was_stored({"password": b"p0", "key": new})
    assert not reads_what_was_stored({"password": b"p0", "key": old})
    assert not (home.stick / pk.STAGED_KEY_FILENAME).exists()


def test_a_slot_this_version_does_not_know_stops_the_change_over_and_is_kept(home):
    a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})
    opened._edit_slots(lambda slots, wrap: slots.__setitem__("future", wrap(b"f" * 32)))
    before = home.header.read_bytes()

    granted, reopened = home.unlock("p0")

    assert granted and reopened is not None
    assert home.header.read_bytes() == before
    assert gate_admin.vault_both() == "failed"
    assert candidates(home) == []


class Half:
    """A file that takes half of what is written to it, and then fails."""

    def __init__(self, fd, error):
        self.file, self.error = open(fd, "wb"), error

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.file.close()

    def write(self, data):
        self.file.write(data[:len(data) // 2])
        self.file.flush()
        raise self.error("the disk is full")


def raising(error):
    def fail(*_args, **_kwargs):
        raise error("this step failed")
    return fail


def after_the_real(real, error):
    def then_fail(*args, **kwargs):
        real(*args, **kwargs)
        raise error("this step returned and then failed")
    return then_fail


def failing_beside_a_candidate(real):
    """A parse that fails while a candidate is on disk: the candidate's own read back."""
    def parse(raw):
        if any(vault._dir().glob("*.candidate")):
            raise ValueError("this step failed")
        return real(raw)
    return parse


FAULTS = {
    "allocation": lambda patch, error: patch.setattr(vault, "_wrap", raising(MemoryError)),
    "scrypt": lambda patch, error: patch.setattr(vault, "_scrypt", raising(MemoryError)),
    "candidate creation": lambda patch, error: patch.setattr(
        vault.tempfile, "mkstemp", raising(error)),
    "write": lambda patch, error: patch.setattr(
        vault.os, "fdopen", lambda fd, *_a, **_k: Half(fd, error)),
    "flush": lambda patch, error: patch.setattr(vault.os, "fsync", raising(error)),
    "parse": lambda patch, error: patch.setattr(
        vault, "parse_bounded_json", failing_beside_a_candidate(vault.parse_bounded_json)),
    "unwrap": lambda patch, error: patch.setattr(vault, "_unwrap", lambda *_a: None),
    "data read": lambda patch, error: patch.setattr(vault, "_read_data_with", raising(ValueError)),
    "replace": lambda patch, error: patch.setattr(vault.os, "replace", raising(error)),
}


@contextlib.contextmanager
def fault_in_the_change_over(monkeypatch, fault, *, clean_up_runs=True):
    """Inject a named fault or patch only during migration so the rest of the unlock can proceed
    normally.
    """
    real_join = vault.Vault.join

    def join(self, joint):
        with monkeypatch.context() as patch:
            if callable(fault):
                fault(patch)
            else:
                FAULTS[fault](patch, OSError)
            if not clean_up_runs:
                patch.setattr(vault, "_drop_candidate", lambda path: None)
            return real_join(self, joint)

    with monkeypatch.context() as patch:
        patch.setattr(vault.Vault, "join", join)
        yield


@pytest.mark.parametrize("fault", FAULTS)
def test_a_step_of_the_change_over_that_fails_leaves_the_old_header_byte_for_byte(
        home, monkeypatch, fault):
    code = a_gate_with_both(home)
    before = home.header.read_bytes()

    with fault_in_the_change_over(monkeypatch, fault):
        granted, opened = home.unlock("p0")

    assert granted and opened is not None and opened.get("node_keys") == STORED["node_keys"]
    assert home.header.read_bytes() == before
    assert candidates(home) == []
    still_old(home)
    assert gate_admin.vault_both() == "failed", "a failed change-over is not called done"

    access_gate.revoke_current_vault()
    home.unlock("p0")
    needs_both(home, code)
    assert gate_admin.vault_both() == "done"


def test_a_replace_that_fails_after_it_put_the_new_header_in_place_is_a_change_over(
        home, monkeypatch):
    code = a_gate_with_both(home)

    with fault_in_the_change_over(
            monkeypatch, lambda patch: patch.setattr(
                vault.os, "replace", after_the_real(os.replace, OSError))):
        granted, opened = home.unlock("p0")

    assert granted and opened is not None
    needs_both(home, code)
    assert gate_admin.vault_both() == "done"


ENDS = {
    "before the candidate is made": (
        lambda patch: patch.setattr(vault.tempfile, "mkstemp", raising(Died)), "old", False),
    "with the candidate half written": (
        lambda patch: patch.setattr(vault.os, "fdopen", lambda fd, *_a, **_k: Half(fd, Died)),
        "old", True),
    "with the candidate written and flushed, before it is read back": (
        lambda patch: patch.setattr(vault, "_verify_candidate", raising(Died)), "old", True),
    "with the candidate read back, before the replace": (
        lambda patch: patch.setattr(vault.os, "replace", raising(Died)), "old", True),
    "after the replace, before success is shown": (
        lambda patch: patch.setattr(vault.os, "replace", after_the_real(os.replace, Died)),
        "joint", False),
}


@pytest.mark.parametrize("step", ENDS)
def test_the_app_ended_at_each_step_of_the_change_over_leaves_a_vault_that_opens(
        home, monkeypatch, step):
    code = a_gate_with_both(home)
    end, form, left = ENDS[step]

    with fault_in_the_change_over(monkeypatch, end, clean_up_runs=False), pytest.raises(Died):
        home.unlock("p0")

    # A new process, with the files as the end left them.
    access_gate.revoke_current_vault()
    assert bool(candidates(home)) is left
    assert vault.header_state() == "ok"
    assert reads_what_was_stored({"password": b"p0", "key": home.key()})
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    if form == "old":
        still_old(home)
        assert gate_admin.vault_both() == "waiting"
    else:
        needs_both(home, code)
        assert gate_admin.vault_both() == "done", "a lost success message is no failure"

    granted, opened = home.unlock("p0")
    assert granted and opened is not None and opened.get("node_keys") == STORED["node_keys"]
    needs_both(home, code)


def test_a_vault_written_by_2_0_1_is_changed_over_with_everything_it_held(tmp_path, monkeypatch):
    from src.security import audit_trail, win_acl
    from src.security import secure_store as ss
    from tests.test_storage_from_2_0_1 import GOLDEN, NODE_KEYS, PASSWORD
    data, usb = tmp_path / "data", tmp_path / "usb"
    shutil.copytree(GOLDEN / "data", data)
    shutil.copytree(GOLDEN / "usb", usb)
    monkeypatch.setenv("CC_GATE_CONFIG", str(data / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(data))
    monkeypatch.setattr(ss, "_DIR", data / "secure")
    monkeypatch.setattr(ss, "_MACRO_DIR", data / "secure" / "macros")
    monkeypatch.setattr(ss, "enabled", lambda: True)
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [usb])
    monkeypatch.setattr(audit_trail, "default_path", lambda: tmp_path / "audit-trail.jsonl")
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    access_gate.revoke_current_vault()
    pk.set_policy("both")
    key = pk.present_key_secret([usb])
    typed = PASSWORD.encode("utf-8")
    opened = vault.open_vault({"password": typed})
    container_key = opened.get(ss._KEY_ENTRY)
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)

    assert pk.check_access(password=PASSWORD, drives=[usb])[0] is True
    reopened = gate_admin.settle(PASSWORD, [usb])

    assert reopened is not None and reopened.get("node_keys") == NODE_KEYS
    assert sorted(vault.factors()) == ["both", "recovery"]
    assert vault.open_vault({"key": key}) is None
    assert vault.open_vault({"password": typed}) is None
    joint = vault.open_vault({"password": typed, "key": key})
    assert joint.get("node_keys") == NODE_KEYS and joint.get(ss._KEY_ENTRY) == container_key
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", reopened)
    assert ss.load("macros", "recon_sweep")["name"] == "Recon Sweep"
    assert not list(Path(data).glob("*.candidate"))


def a_joint_gate(home):
    """A gate with a password, a key and a confirmed code, whose vault was changed over. Returns
    the code and the open vault."""
    code = a_gate_with_both(home)
    granted, opened = home.unlock("p0")
    assert granted and gate_admin.vault_both() == "done"
    return code, opened


def slots() -> set[str]:
    return set(vault._load_hdr()["slots"])


def no_header_is_written(monkeypatch) -> None:
    def written(*_args, **_kwargs):
        raise AssertionError("the header was written")
    monkeypatch.setattr(vault, "_save_hdr", written)
    monkeypatch.setattr(vault, "_replace_header", written)


def test_a_second_start_with_both_writes_no_header(home, monkeypatch):
    a_joint_gate(home)
    before = home.header.read_bytes()
    no_header_is_written(monkeypatch)

    access_gate.revoke_current_vault()
    granted, opened = home.unlock("p0")
    assert granted and opened is not None and opened.get("node_keys") == STORED["node_keys"]
    assert gate_admin.settle("p0", home.drives) is not None

    assert home.header.read_bytes() == before


def test_a_start_with_the_code_and_the_key_in_writes_no_header(home, monkeypatch):
    code, _opened = a_joint_gate(home)
    before = home.header.read_bytes()
    no_header_is_written(monkeypatch)

    granted, opened = home.unlock(code)

    assert granted and opened is not None
    assert home.header.read_bytes() == before


def test_the_code_is_made_confirmed_and_dropped_beside_the_joint_slot_alone(home):
    _code, opened = a_joint_gate(home)

    new = gate_admin.make_recovery_code(opened)
    assert slots() == {"both", "recovery", "recovery-next"}
    gate_admin.confirm_recovery_code(new, opened)
    assert slots() == {"both", "recovery"}
    gate_admin.make_recovery_code(opened)
    assert gate_admin.drop_unconfirmed_recovery_code(opened) is True
    assert slots() == {"both", "recovery"}
    access_gate.revoke_current_vault()
    granted, reopened = home.unlock("p0")

    assert granted and reopened is not None and slots() == {"both", "recovery"}
    assert reads_what_was_stored({"password": b"p0", "key": home.key()})
    assert not reads_what_was_stored({"password": b"p0"})
    assert not reads_what_was_stored({"key": home.key()})


WRITERS = {
    "set_factor for the password": lambda opened, key: vault.set_factor(
        "password", b"p0", unlock_with={"password": b"p0", "key": key}),
    "set_factor for the key": lambda opened, key: vault.set_factor(
        "key", key, unlock_with={"password": b"p0", "key": key}),
    "stage for the password": lambda opened, key: opened.stage("password", b"p9"),
    "stage for the key": lambda opened, key: opened.stage("key", bytes(32)),
    "ensure for the password": lambda opened, key: opened.ensure("password", b"p0"),
    "ensure for the key": lambda opened, key: opened.ensure("key", key),
}


@pytest.mark.parametrize("writer", WRITERS)
def test_no_writer_puts_a_one_factor_slot_beside_the_joint_slot(home, writer):
    _code, opened = a_joint_gate(home)
    before = home.header.read_bytes()

    with pytest.raises(ValueError, match="both"):
        WRITERS[writer](opened, home.key())

    assert home.header.read_bytes() == before


def test_following_the_gate_leaves_the_joint_header_byte_for_byte(home):
    _code, opened = a_joint_gate(home)
    before = home.header.read_bytes()

    gate_admin._follow_the_gate(opened)

    assert home.header.read_bytes() == before


def test_a_slot_beside_the_joint_one_is_written_only_by_the_change_of_policy(home):
    _code, opened = a_joint_gate(home)

    assert opened.beside_joint("password", b"p0") is True

    assert slots() == {"both", "recovery", "password"}
    assert reads_what_was_stored({"password": b"p0"})


def joint_and_code_only(home, password: bytes, code) -> None:
    """The joint slot requires both factors together. Recovery still has its own slot."""
    assert slots() == {"both", "recovery"} and vault.staged() == []
    assert reads_what_was_stored({"password": password, "key": home.key()})
    assert not reads_what_was_stored({"password": password})
    assert not reads_what_was_stored({"key": home.key()})
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    assert "key_next" not in pk.load_config()
    assert not (home.stick / pk.STAGED_KEY_FILENAME).exists()


def test_the_password_is_changed_with_the_key_in(home):
    code, opened = a_joint_gate(home)

    gate_admin.change_password("p1", opened, drives=home.drives)

    assert pk.verify_admin_password("p1") and not pk.verify_admin_password("p0")
    joint_and_code_only(home, b"p1", code)
    assert not reads_what_was_stored({"password": b"p0", "key": home.key()})


def test_the_key_is_replaced_with_the_password_typed(home):
    code, opened = a_joint_gate(home)
    old = home.key()

    gate_admin.enroll_key(home.stick, opened, drives=home.drives, password="p0")

    assert home.key() != old
    joint_and_code_only(home, b"p0", code)
    assert not reads_what_was_stored({"password": b"p0", "key": old})


def test_a_new_password_without_the_key_in_is_refused_before_anything_is_written(home):
    _code, opened = a_joint_gate(home)
    before = home.everything()

    with pytest.raises(gate_admin.Refused, match="key") as refused:
        gate_admin.change_password("p1", opened, drives=[])

    assert "Nothing was changed" in str(refused.value)
    assert home.everything() == before


@pytest.mark.parametrize("typed", [None, "", "not the password"])
def test_a_new_key_without_the_password_is_refused_before_anything_is_written(home, typed):
    _code, opened = a_joint_gate(home)
    before = home.everything()

    with pytest.raises(gate_admin.Refused, match="password") as refused:
        gate_admin.enroll_key(home.stick, opened, drives=home.drives, password=typed)

    assert "Nothing was changed" in str(refused.value)
    assert home.everything() == before


JOINT_KEY_STEPS = [
    ("gate", "stage_key_file"), ("vault", "stage"), ("gate", "stage_key_verifier"),
    ("gate", "commit_key_file"), ("gate", "promote_key_verifier"), ("vault", "promote")]
JOINT_PASSWORD_STEPS = [("vault", "stage"), ("gate", "set_admin_password"), ("vault", "promote")]
CLEAN_UP = [("gate", "discard_key_verifier"), ("gate", "discard_key_file"), ("vault", "discard")]


@contextlib.contextmanager
def dies_before(step, monkeypatch, *, clean_up_runs=False, error=Died):
    side, name = step

    def die(*_args, **_kwargs):
        raise error("the step did not run")

    holder = {"vault": vault.Vault, "gate": pk}
    with monkeypatch.context() as patch:
        patch.setattr(holder[side], name, die)
        if not clean_up_runs:
            for undo_side, undo in CLEAN_UP:
                patch.setattr(holder[undo_side], undo, lambda *a, **k: False)
        yield


@pytest.mark.parametrize("step", JOINT_KEY_STEPS, ids=lambda step: step[1])
def test_the_app_ended_before_each_step_of_a_key_change_leaves_a_pair_that_opens_everything(
        home, monkeypatch, step):
    code, opened = a_joint_gate(home)

    with dies_before(step, monkeypatch), pytest.raises(Died):
        gate_admin.enroll_key(home.stick, opened, drives=home.drives, password="p0")

    access_gate.revoke_current_vault()
    granted, reopened = home.unlock("p0")
    assert granted, "no key on the stick is accepted by the gate"
    assert reopened is not None and reopened.get("node_keys") == STORED["node_keys"]
    joint_and_code_only(home, b"p0", code)
    assert pk.check_access(password="p0", drives=home.drives)[0]
    granted, again = home.unlock("p0")
    assert granted and again is not None and slots() == {"both", "recovery"}


@pytest.mark.parametrize("step", JOINT_PASSWORD_STEPS, ids=lambda step: step[1])
def test_the_app_ended_before_each_step_of_a_password_change_leaves_one_that_opens_everything(
        home, monkeypatch, step):
    code, opened = a_joint_gate(home)

    with dies_before(step, monkeypatch), pytest.raises(Died):
        gate_admin.change_password("p1", opened, drives=home.drives)

    access_gate.revoke_current_vault()
    working = [typed for typed in ("p0", "p1") if home.unlock(typed)[0]]
    assert len(working) == 1, f"the gate accepts {working}"
    granted, reopened = home.unlock(working[0])
    assert reopened is not None and reopened.get("node_keys") == STORED["node_keys"]
    joint_and_code_only(home, working[0].encode(), code)
    other = b"p1" if working[0] == "p0" else b"p0"
    assert not reads_what_was_stored({"password": other, "key": home.key()})


@pytest.mark.parametrize("step", JOINT_KEY_STEPS[:4], ids=lambda step: step[1])
def test_a_key_change_step_that_fails_before_it_takes_effect_is_undone(home, monkeypatch, step):
    code, opened = a_joint_gate(home)
    old = home.key()
    before = home.header.read_bytes()

    with dies_before(step, monkeypatch, clean_up_runs=True, error=OSError), \
            pytest.raises(OSError):
        gate_admin.enroll_key(home.stick, opened, drives=home.drives, password="p0")

    assert home.key() == old and home.header.read_bytes() == before
    joint_and_code_only(home, b"p0", code)


def test_a_password_change_step_that_fails_before_it_takes_effect_is_undone(home, monkeypatch):
    code, opened = a_joint_gate(home)
    before = home.header.read_bytes()

    with dies_before(JOINT_PASSWORD_STEPS[1], monkeypatch, clean_up_runs=True, error=OSError), \
            pytest.raises(OSError):
        gate_admin.change_password("p1", opened, drives=home.drives)

    assert pk.verify_admin_password("p0") and home.header.read_bytes() == before
    joint_and_code_only(home, b"p0", code)


def test_the_code_opens_a_joint_vault_whose_password_and_key_were_both_changed(home):
    code, opened = a_joint_gate(home)

    gate_admin.change_password("p1", opened, drives=home.drives)
    gate_admin.enroll_key(home.stick, opened, drives=home.drives, password="p1")
    access_gate.revoke_current_vault()

    assert pk.check_access(password=code, drives=[])[0] is True
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    joint_and_code_only(home, b"p1", code)


#: What the vault holds beside the code's slot under each policy, with a password and a key.
UNDER = {"both": {"both"}, "either": {"password", "key"}, "password": {"password"},
         "key": {"key"}}


def an_either_gate(home, *, code: bool = True):
    made = a_gate_with_both(home, code=code)
    pk.set_policy("either")
    granted, opened = home.unlock("p0")
    assert granted and slots() == {"password", "key"} | ({"recovery"} if code else set())
    return made, opened


def opens_as(policy: str, home, code) -> None:
    """The vault holds what *policy* promises and nothing more, each factor it names opens it on
    its own, and the code opens it too."""
    assert slots() - {"recovery"} == UNDER[policy] and vault.staged() == []
    pair = {"password": b"p0", "key": home.key()}
    assert reads_what_was_stored(pair)
    for name in ("password", "key"):
        alone = policy in (name, "either")
        assert reads_what_was_stored({name: pair[name]}) is alone, name
    if code is not None:
        assert reads_what_was_stored({"recovery": recovery_code.secret(code)})


def test_either_becomes_both_when_a_confirmed_code_is_the_way_out(home):
    code, opened = an_either_gate(home)

    gate_admin.set_policy("both", opened, password="p0", drives=home.drives)

    assert pk.get_policy() == "both" and gate_admin.vault_both() == "done"
    opens_as("both", home, code)


def test_both_without_a_code_is_asked_about_first_and_nothing_changes(home):
    _code, opened = an_either_gate(home, code=False)
    before = home.everything()

    with pytest.raises(gate_admin.Refused) as asked:
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives)

    assert type(asked.value) is gate_admin.Refused
    assert str(asked.value) == gate_admin.BOTH_WITHOUT_CODE
    assert home.everything() == before and pk.get_policy() == "either"


def test_both_without_a_code_is_refused_also_on_yes(home):
    _code, opened = an_either_gate(home, code=False)
    before = home.everything()

    with pytest.raises(gate_admin.Refused):
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives,
                              without_code=True)

    assert home.everything() == before and pk.get_policy() == "either"


def test_a_vault_that_waits_is_changed_over_by_choosing_both_again(home):
    a_gate_with_both(home, code=False)
    opened = home.unlock("p0")[1]
    assert gate_admin.vault_both() == "waiting"
    for answer in (False, True):
        with pytest.raises(gate_admin.Refused) as refused:
            gate_admin.set_policy("both", opened, password="p0", drives=home.drives,
                                  without_code=answer)
        assert type(refused.value) is gate_admin.Refused
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)

    gate_admin.set_policy("both", opened, password="p0", drives=home.drives)

    assert gate_admin.vault_both() == "done" and slots() == {"both", "recovery"}


@pytest.mark.parametrize("missing", ["the password", "a wrong password", "the key"])
def test_entering_both_without_a_secret_it_needs_changes_nothing(home, missing):
    _code, opened = an_either_gate(home)
    before = home.everything()
    password = {"the password": None, "a wrong password": "p9"}.get(missing, "p0")
    drives = [] if missing == "the key" else home.drives

    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.set_policy("both", opened, password=password, drives=drives)

    assert home.everything() == before


@pytest.mark.parametrize("policy", ["either", "password", "key"])
def test_leaving_both_ends_with_the_slots_of_the_new_policy(home, policy):
    code, opened = a_joint_gate(home)

    gate_admin.set_policy(policy, opened, password="p0", drives=home.drives)

    assert pk.get_policy() == policy and gate_admin.vault_both() is None
    opens_as(policy, home, code)


@pytest.mark.parametrize("policy, missing", [("either", "the key"), ("either", "the password"),
                                             ("password", "the password"), ("key", "the key")])
def test_leaving_both_without_a_secret_it_needs_changes_nothing(home, policy, missing):
    _code, opened = a_joint_gate(home)
    before = home.everything()

    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.set_policy(policy, opened, password=None if missing == "the password" else "p0",
                              drives=[] if missing == "the key" else home.drives)

    assert home.everything() == before


def test_a_policy_with_one_factor_set_changes_no_slot(home):
    opened = home.with_password("p0")
    before = home.header.read_bytes()

    gate_admin.set_policy("password")
    gate_admin.set_policy("both", opened)

    assert home.header.read_bytes() == before and vault.factors() == ["password"]


@contextlib.contextmanager
def dies_at_write_of_either_file(number: int, monkeypatch):
    """Stop just before the numbered gate or header write, counting atomic replacements from one."""
    made = [0]

    def counted(real):
        def write(*args, **kwargs):
            if made[0] >= number - 1:
                raise Died(f"before write {number}")
            made[0] += 1
            return real(*args, **kwargs)
        return write

    with monkeypatch.context() as patch:
        for holder, name in ((pk, "save_config"), (vault, "_save_hdr"),
                             (vault, "_replace_header")):
            patch.setattr(holder, name, counted(getattr(holder, name)))
        yield made


def pending_joint_slot(home, monkeypatch):
    code, opened = an_either_gate(home)
    with dies_at_write_of_either_file(2, monkeypatch), pytest.raises(Died):
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives)
    assert pk.get_policy() == "either"
    assert slots() == {"password", "key", "both", "recovery"}
    return code, opened


def check_either_password(home, code, data, *, changed):
    assert pk.get_policy() == "either"
    assert pk.verify_admin_password("p1") is changed
    assert pk.verify_admin_password("p0") is not changed
    result = subprocess.run([sys.executable, "-c", """
import json
import sys
from src.security import vault

vault._N = int(sys.argv[1])
opened = [vault.open_vault({"password": p}) for p in (b"p0", b"p1")]
print(json.dumps([v.load() if v is not None else None for v in opened]))
""", str(vault._N)], check=True, capture_output=True, text=True, timeout=30)
    assert json.loads(result.stdout) == ([None, data] if changed else [data, None])
    assert not vault.staged()
    if changed:
        assert slots() == {"password", "key", "recovery"}
    assert reads_what_was_stored({"key": home.key()})
    recovery = vault.open_vault({"recovery": recovery_code.secret(code)})
    assert recovery is not None and recovery.load() == data
    assert gate_admin.way_out(recovery)


@pytest.mark.parametrize("key_present", [True, False])
def test_password_change_with_pending_joint_slot(home, monkeypatch, key_present):
    code, opened = pending_joint_slot(home, monkeypatch)
    data = opened.load()

    gate_admin.change_password("p1", opened, drives=home.drives if key_present else [])

    check_either_password(home, code, data, changed=True)


def test_password_change_retires_a_staged_pair_too(home, monkeypatch):
    code, opened = pending_joint_slot(home, monkeypatch)
    opened.stage(vault.JOINT, vault.joint_secret(b"p0", home.key()))
    data = opened.load()

    gate_admin.change_password("p1", opened, drives=[])

    check_either_password(home, code, data, changed=True)


@pytest.mark.parametrize("saved", [False, True])
def test_password_save_failure_with_pending_joint_slot(home, monkeypatch, saved):
    code, opened = pending_joint_slot(home, monkeypatch)
    data = opened.load()
    with monkeypatch.context() as patch:
        fault = after_the_real(pk.save_config, OSError) if saved else raising(OSError)
        patch.setattr(pk, "save_config", fault)
        with contextlib.nullcontext() if saved else pytest.raises(OSError):
            gate_admin.change_password("p1", opened, drives=home.drives)

    check_either_password(home, code, data, changed=saved)


@pytest.mark.parametrize("saved", [False, True])
def test_unreadable_gate_after_password_save_keeps_a_way_in(home, monkeypatch, saved):
    code, opened = pending_joint_slot(home, monkeypatch)
    data = opened.load()
    save = pk.save_config

    with monkeypatch.context() as patch:
        def fail(cfg):
            if saved:
                save(cfg)
            patch.setattr(pk, "_read_config", lambda: ("corrupt", {}))
            raise OSError("cannot verify the gate write")

        patch.setattr(pk, "save_config", fail)
        with pytest.raises(gate_admin.Unfinished):
            gate_admin.change_password("p1", opened, drives=[])

    assert gate_admin.settle("p1" if saved else "p0", drives=[]).load() == data
    check_either_password(home, code, data, changed=saved)


@pytest.mark.parametrize("step", ["stage", "promote"])
@pytest.mark.parametrize("saved", [False, True])
def test_header_failure_with_pending_joint_slot(home, monkeypatch, step, saved):
    code, opened = pending_joint_slot(home, monkeypatch)
    data = opened.load()
    save = vault._save_hdr

    def fail_at_step(header):
        if ("password-next" in header["slots"]) != (step == "stage"):
            return save(header)
        if saved:
            save(header)
        raise OSError("header write failed")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_save_hdr", fail_at_step)
        if saved:
            gate_admin.change_password("p1", opened, drives=[])
        elif step == "stage":
            with pytest.raises(OSError):
                gate_admin.change_password("p1", opened, drives=[])
        else:
            with pytest.raises(gate_admin.Unfinished):
                gate_admin.change_password("p1", opened, drives=[])
            assert reads_what_was_stored({"password": b"p1"})

    if not saved and step == "promote":
        assert gate_admin.settle("p1", drives=[]).load() == data
    check_either_password(home, code, data, changed=saved or step == "promote")


def test_password_change_after_gate_adopted_both_before_header_conversion(home, monkeypatch):
    code, opened = an_either_gate(home)
    with dies_at_write_of_either_file(3, monkeypatch), pytest.raises(Died):
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives)

    gate_admin.change_password("p1", opened, drives=home.drives)

    assert pk.get_policy() == "both"
    joint_and_code_only(home, b"p1", code)
    assert vault.open_vault({"password": b"p0", "key": home.key()}) is None


TRANSITIONS = {
    "either to both": ("either", "both"),
    "both to either": ("both", "either"),
    "both to password": ("both", "password"),
    "both to key": ("both", "key"),
}
MOST_TRANSITION_WRITES = 4


def from_policy(home, policy):
    return an_either_gate(home) if policy == "either" else a_joint_gate(home)


@pytest.mark.parametrize("write", range(1, MOST_TRANSITION_WRITES + 2))
@pytest.mark.parametrize("transition", TRANSITIONS)
def test_the_app_ended_at_each_write_of_a_change_of_policy_starts_and_settles(
        home, monkeypatch, transition, write):
    old, new = TRANSITIONS[transition]
    code, opened = from_policy(home, old)

    try:
        with dies_at_write_of_either_file(write, monkeypatch):
            gate_admin.set_policy(new, opened, password="p0", drives=home.drives)
    except Died:
        pass

    access_gate.revoke_current_vault()
    now = pk.get_policy()
    assert now in (old, new)
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    for _launch in range(2):
        granted, reopened = home.unlock("p0")
        assert granted and reopened is not None
        assert reopened.get("node_keys") == STORED["node_keys"]
    opens_as(now, home, code)


@pytest.mark.parametrize("transition", TRANSITIONS)
def test_the_ends_above_reach_past_the_last_write_of_every_change_of_policy(
        home, monkeypatch, transition):
    old, new = TRANSITIONS[transition]
    _code, opened = from_policy(home, old)

    with dies_at_write_of_either_file(99, monkeypatch) as made:
        gate_admin.set_policy(new, opened, password="p0", drives=home.drives)

    assert 1 <= made[0] <= MOST_TRANSITION_WRITES


def test_removing_the_gate_of_a_joint_vault_keeps_it_open_by_the_app_alone(home, monkeypatch):
    code, opened = a_joint_gate(home)
    key = home.key()

    assert gate_admin.remove_gate(opened) is True

    assert slots() == {"open"}
    assert reads_what_was_stored({"open": pk.open_secret()})
    copied_elsewhere(home, monkeypatch)
    assert reads_what_was_stored({"open": pk.open_secret()})
    assert not reads_what_was_stored({"password": b"p0", "key": key})
    assert not reads_what_was_stored({"recovery": recovery_code.secret(code)})


MOST_REMOVAL_WRITES = 4


@pytest.mark.parametrize("write", range(1, MOST_REMOVAL_WRITES + 2))
def test_the_app_ended_at_each_write_of_removing_a_joint_gate_starts_and_opens(
        home, monkeypatch, write):
    code, opened = a_joint_gate(home)

    try:
        with dies_at_write_of_either_file(write, monkeypatch):
            gate_admin.remove_gate(opened)
    except Died:
        pass

    access_gate.revoke_current_vault()
    for _launch in range(2):
        if pk.is_configured():
            granted, reopened = home.unlock("p0")
            assert granted
        else:
            reopened = gate_admin.settle()
        assert reopened is not None and reopened.get("node_keys") == STORED["node_keys"]
    if pk.is_configured():
        assert slots() == {"both", "recovery"}
    else:
        assert slots() == {"open"}


def test_the_ends_above_reach_past_the_last_write_of_removing_a_joint_gate(home, monkeypatch):
    _code, opened = a_joint_gate(home)

    with dies_at_write_of_either_file(99, monkeypatch) as made:
        gate_admin.remove_gate(opened)

    assert 1 <= made[0] <= MOST_REMOVAL_WRITES


def test_removing_the_code_of_a_joint_vault_is_asked_about_first(home):
    code, opened = a_joint_gate(home)
    before = home.everything()

    with pytest.raises(gate_admin.NeedsAnswer) as asked:
        gate_admin.remove_recovery_code(opened)

    assert str(asked.value) == gate_admin.LAST_WAY_OUT
    assert home.everything() == before and pk.has_recovery()
    assert gate_admin.remove_recovery_code(opened, without_code=True) is True
    assert slots() == {"both"} and not pk.has_recovery()
    assert not reads_what_was_stored({"recovery": recovery_code.secret(code)})


def a_session_opened_by_the_code(home):
    code, _opened = a_joint_gate(home)
    (home.stick / pk.KEY_FILENAME).unlink()      # the key is lost, and the password forgotten
    access_gate.revoke_current_vault()
    granted, opened = home.unlock(code)
    assert granted and opened is not None
    return code, opened


def test_a_session_opened_by_the_code_sets_a_password_that_alone_opens_everything(home):
    code, opened = a_session_opened_by_the_code(home)

    gate_admin.change_password("p-new", opened, alone=True)

    assert pk.get_policy() == "password" and pk.verify_admin_password("p-new")
    assert slots() == {"password", "recovery"} and vault.staged() == []
    assert reads_what_was_stored({"password": b"p-new"})
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    access_gate.revoke_current_vault()
    granted, reopened = home.unlock("p-new")
    assert granted and reopened.get("node_keys") == STORED["node_keys"]


ALONE_STEPS = [("vault", "beside_joint"), ("gate", "set_admin_password"), ("vault", "promote")]


@pytest.mark.parametrize("step", ALONE_STEPS, ids=lambda step: step[1])
def test_the_app_ended_before_each_step_of_that_change_leaves_a_way_in(
        home, monkeypatch, step):
    code, opened = a_session_opened_by_the_code(home)

    with dies_before(step, monkeypatch), pytest.raises(Died):
        gate_admin.change_password("p-new", opened, alone=True)

    access_gate.revoke_current_vault()
    if pk.verify_admin_password("p-new"):
        granted, reopened = home.unlock("p-new")
        assert granted and reopened.get("node_keys") == STORED["node_keys"]
        assert slots() == {"password", "recovery"}
    else:
        granted, reopened = home.unlock(code)
        assert granted and reopened.get("node_keys") == STORED["node_keys"]
        assert slots() == {"both", "recovery"} and vault.staged() == []
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})


def typing(monkeypatch, *typed) -> None:
    answers = iter(typed)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(answers))


def the_gate_file_is(home, how: str) -> None:
    access_gate.revoke_current_vault()
    if how == "damaged":
        home.gate_file.write_text("{ this is not a gate file", encoding="utf-8")
        assert pk.config_state() == "corrupt"
    else:
        home.gate_file.unlink()
        assert pk.config_state() == "absent"


@pytest.mark.parametrize("how", ["damaged", "absent"])
def test_a_lost_gate_file_is_rebuilt_from_the_password_and_the_key_together(
        home, monkeypatch, capsys, how):
    _code, _opened = a_joint_gate(home)
    kid = pk.load_config()["key"]["key_id"]
    the_gate_file_is(home, how)
    typing(monkeypatch, "p0")

    assert access_gate.recover_cli() == 0

    cfg = pk.load_config()
    assert cfg["key"]["key_id"] == kid and pk.verify_admin_password("p0")
    assert pk.get_policy() == "both"
    granted, opened = home.unlock("p0")
    assert granted and opened.get("node_keys") == STORED["node_keys"]
    assert slots() == {"both"}, "the code was not presented, so it is not kept"
    assert not reads_what_was_stored({"key": home.key()})
    capsys.readouterr()


@pytest.mark.parametrize("how", ["damaged", "absent"])
@pytest.mark.parametrize("left", ["the password alone", "the key alone",
                                  "the key and a wrong password"])
def test_one_factor_of_a_joint_vault_rebuilds_nothing_and_says_why(
        home, monkeypatch, capsys, how, left):
    _code, _opened = a_joint_gate(home)
    the_gate_file_is(home, how)
    if left == "the password alone":
        (home.stick / pk.KEY_FILENAME).unlink()
    typing(monkeypatch, {"the password alone": "p0", "the key alone": "",
                         "the key and a wrong password": "p9"}[left])
    before = home.everything()

    assert access_gate.recover_cli() == 2

    said = capsys.readouterr().err
    assert "only with the admin password and the key together" in said
    assert "Nothing was changed" in said
    assert home.everything() == before


@pytest.mark.parametrize("how", ["damaged", "absent"])
def test_the_code_alone_rebuilds_a_lost_gate_with_a_new_password(
        home, monkeypatch, capsys, how):
    code, _opened = a_joint_gate(home)
    (home.stick / pk.KEY_FILENAME).unlink()
    the_gate_file_is(home, how)
    typing(monkeypatch, code, "p-new", "p-new")

    assert access_gate.recover_cli() == 0

    cfg = pk.load_config()
    assert pk.verify_admin_password("p-new") and cfg.get("key") is None
    granted, opened = home.unlock("p-new")
    assert granted and opened.get("node_keys") == STORED["node_keys"]
    assert slots() == {"password", "recovery"}
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    capsys.readouterr()


def test_a_change_opens_a_joint_vault_only_with_the_password_and_the_key_together(home):
    a_joint_gate(home)
    access_gate.revoke_current_vault()

    assert access_gate.open_vault_for_change(None) is None
    assert access_gate.open_vault_for_change(lambda: "p9") is None
    opened = access_gate.open_vault_for_change(lambda: "p0")
    assert opened is not None and opened.get("node_keys") == STORED["node_keys"]
    (home.stick / pk.KEY_FILENAME).rename(home.root / "pocket")
    assert access_gate.open_vault_for_change(lambda: "p0") is None


STATE_ROWS = {
    "one factor": (lambda home: home.with_password("p0"), None, False),
    "waiting, with no way out": (lambda home: (a_gate_with_both(home, code=False),
                                               home.unlock("p0")), "waiting", True),
    "waiting, with a confirmed code and no vault open to prove it": (
        lambda home: a_gate_with_both(home), "waiting", True),
    "done": (lambda home: a_joint_gate(home), "done", False),
}


@pytest.mark.parametrize("row", STATE_ROWS)
def test_the_state_says_whether_the_vault_needs_both_and_holds_no_secret(home, row):
    make, both, needs_answer = STATE_ROWS[row]
    made = make(home)

    state = access_gate.gate_state()

    assert state["vault_both"] == both and state["both_needs_answer"] is needs_answer
    said = json.dumps(state)
    assert "p0" not in said
    if home.key() is not None:
        assert_secret_absent(home.key().hex(), said, "gate state")
    if isinstance(made, tuple) and isinstance(made[0], str):
        assert_secret_absent(made[0], said, "gate state")


def test_the_state_says_when_the_last_change_over_failed(home, monkeypatch):
    a_gate_with_both(home)
    with fault_in_the_change_over(monkeypatch, "replace"):
        home.unlock("p0")

    assert access_gate.gate_state()["vault_both"] == "failed"


WAITING_LINES = [
    "  both       : NOT YET. The encrypted vault still opens with the password alone or the "
    "key alone, until it is changed over to need both",
    "               a copy of its files made before then opens that way too, and nothing can "
    "make that copy secret again",
]


def test_the_status_of_a_vault_that_waits_says_one_factor_still_opens_it(home, capsys):
    a_gate_with_both(home, code=False)
    home.unlock("p0")

    access_gate.status_cli()

    out = capsys.readouterr().out
    for line in WAITING_LINES:
        assert line + "\n" in out
    assert ("               choose 'both' again (--gate-policy both) to change it over, after "
            "a recovery code is confirmed\n") in out
    assert "together open" not in out
    assert "vault needs both: not yet" in access_gate.state_line()


def test_the_status_of_a_failed_change_over_says_so_and_claims_nothing(home, monkeypatch,
                                                                       capsys):
    a_gate_with_both(home)
    with fault_in_the_change_over(monkeypatch, "replace"):
        home.unlock("p0")

    access_gate.status_cli()

    out = capsys.readouterr().out
    assert ("  both       : NOT YET. The last change-over did not finish. The encrypted vault "
            "still opens with the password alone or the key alone\n") in out
    assert ("               it is tried again at the next unlock with the password and the "
            "key\n") in out
    assert WAITING_LINES[1] + "\n" in out
    assert "together open" not in out


def test_the_status_of_a_joint_vault_says_what_opens_it(home, capsys):
    a_joint_gate(home)

    access_gate.status_cli()

    out = capsys.readouterr().out
    assert ("  both       : the password and the key together open the encrypted vault, and "
            "so does the recovery code\n") in out
    assert "  encrypted vault: provisioned (the password and the key together, recovery)\n" in out
    assert "NOT YET" not in out
    assert "vault needs both: yes" in access_gate.state_line()


def test_the_policy_hint_says_what_both_means(capsys):
    access_gate._print_policy_hint()

    out = capsys.readouterr().out
    assert ("'both': the admin password and the key together open the app and the encrypted "
            "vault. A recovery code, if one is set, is the one other way in.\n") in out


def test_an_unlock_with_nobody_at_the_console_says_the_vault_waits(home, monkeypatch, capsys):
    a_gate_with_both(home, code=False)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    monkeypatch.setattr(access_gate, "_has_console", lambda: False)
    before = home.header.read_bytes()

    assert access_gate.enforce("console") is True

    said = capsys.readouterr().err
    assert ("The encrypted vault still opens with the password alone or the key alone, until "
            "it is changed over to need both.\nA recovery code has to be confirmed first. In "
            "Settings, Access Gate, make a recovery code, type its last four characters back to "
            "confirm it and choose 'both' again, or run cyber-controller --gate-policy both and "
            "type CODE.\n") in said
    assert "to finish it" not in said and home.header.read_bytes() == before


@pytest.mark.parametrize("policy, kept", [("password", "key"), ("key", "password")])
def test_an_unlock_with_nobody_at_the_console_says_a_kept_slot_is_taken_by_choosing_again(
        home, monkeypatch, capsys, policy, kept):
    a_gate_with_both(home, code=False)
    pk.set_policy(policy)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    monkeypatch.setattr(access_gate, "_has_console", lambda: False)

    assert access_gate.enforce("console") is True

    assert (f"The encrypted vault still opens with the {kept} alone too, though a start asks only "
            f"for the {policy}.\nChoose '{policy}' again (cyber-controller --gate-policy {policy}, "
            "or Settings) to finish it.\n") in capsys.readouterr().err
    assert reads_what_was_stored({kept: {"password": b"p0", "key": home.key()}[kept]})


def answering(monkeypatch, *answers) -> list:
    asked = []
    waiting = iter(answers)

    def answer(prompt=""):
        asked.append(prompt)
        return next(waiting)
    monkeypatch.setattr("builtins.input", answer)
    return asked


def test_the_command_tells_the_price_and_offers_no_yes_for_both(home, monkeypatch, capsys):
    a_gate_with_both(home, code=False)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.unlock("p0")[1])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    answering(monkeypatch, "no")

    assert access_gate.set_policy_cli("both") == 2

    said = capsys.readouterr()
    assert gate_admin.BOTH_WITHOUT_CODE in said.out
    assert "Nothing was changed" in said.err and gate_admin.vault_both() == "waiting"

    asked = answering(monkeypatch, "YES")
    assert access_gate.set_policy_cli("both") == 2
    assert asked == ["  Type CODE to make one first, or anything else to stop: "]
    assert gate_admin.vault_both() == "waiting"
    assert ("The policy is NOT changed. Nothing was changed.\n"
            == capsys.readouterr().err)


def test_the_command_still_goes_on_with_yes_for_a_kept_slot(home, monkeypatch, capsys):
    an_old_password_policy_gate(home)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.unlock("p0")[1])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    asked = answering(monkeypatch, "YES")

    assert access_gate.set_policy_cli("password") == 0

    assert asked == ["  Type YES to go on without a recovery code, CODE to make one first, or "
                     "anything else to stop: "]
    assert gate_admin.price("password") in capsys.readouterr().out
    assert vault.factors() == ["password"] and not reads_what_was_stored({"key": home.key()})


def test_the_command_makes_a_code_first_when_asked(home, monkeypatch, capsys):
    a_gate_with_both(home, code=False)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.unlock("p0")[1])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    first = iter(["CODE"])
    codes = []

    def typed(_prompt=""):
        for answer in first:
            return answer
        found = re.search(r"\b(?:[0-9A-Z]{4}-){6}[0-9A-Z]{4}\b", capsys.readouterr().out)
        codes.append(found.group(0))
        return codes[0][-4:]
    monkeypatch.setattr("builtins.input", typed)

    assert access_gate.set_policy_cli("both") == 0

    assert gate_admin.vault_both() == "done" and slots() == {"both", "recovery"}
    assert reads_what_was_stored({"recovery": recovery_code.secret(codes[0])})


def test_removing_the_code_of_a_joint_vault_at_the_command_asks_first(home, monkeypatch, capsys):
    _code, opened = a_joint_gate(home)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)
    answering(monkeypatch, "")

    assert access_gate.remove_recovery_code_cli() == 2
    assert gate_admin.LAST_WAY_OUT in capsys.readouterr().out and pk.has_recovery()

    answering(monkeypatch, "YES")
    assert access_gate.remove_recovery_code_cli() == 0
    assert not pk.has_recovery() and slots() == {"both"}


def test_a_new_key_at_the_command_asks_for_the_password_of_a_joint_vault(home, monkeypatch,
                                                                         capsys):
    _code, opened = a_joint_gate(home)
    old = home.key()
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")

    assert access_gate.create_key_cli(str(home.stick)) == 0

    assert home.key() != old and slots() == {"both", "recovery"}
    assert reads_what_was_stored({"password": b"p0", "key": home.key()})
    capsys.readouterr()


def test_a_session_opened_by_the_code_sets_a_password_alone_at_the_command(
        home, monkeypatch, capsys):
    code, opened = a_session_opened_by_the_code(home)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)
    passwords = iter(["p-new", "p-new"])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(passwords))
    answering(monkeypatch, "ALONE")

    assert access_gate.set_password_cli() == 0

    assert pk.get_policy() == "password" and slots() == {"password", "recovery"}
    assert reads_what_was_stored({"password": b"p-new"})
    capsys.readouterr()


def test_the_prompt_names_the_code_as_the_other_way_in(home):
    from src.security.gate_prompt import Unlock
    code = a_gate_with_both(home)
    assert code is not None

    assert Unlock().asks.policy.startswith(
        "Enter the admin password AND insert the physical key, or type the recovery code. ")


def test_a_change_of_policy_whose_replace_failed_after_it_was_made_is_not_called_unfinished(
        home, monkeypatch):
    code, opened = an_either_gate(home)

    with fault_in_the_change_over(
            monkeypatch, lambda patch: patch.setattr(
                vault.os, "replace", after_the_real(os.replace, OSError))):
        try:
            gate_admin.set_policy("both", opened, password="p0", drives=home.drives)
        except gate_admin.Unfinished:
            pytest.fail("a change-over that was made is reported unfinished")

    assert pk.get_policy() == "both" and gate_admin.vault_both() == "done"
    opens_as("both", home, code)


def test_a_joint_slot_beside_the_slots_of_one_factor_is_not_called_done(home, monkeypatch):
    _code, opened = an_either_gate(home)

    with dies_at_write_of_either_file(3, monkeypatch), pytest.raises(Died):
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives)

    assert pk.get_policy() == "both" and slots() == {"both", "password", "key", "recovery"}
    assert gate_admin.vault_both() == "waiting"
    assert access_gate.gate_state()["both_needs_answer"] is False


def test_a_replace_that_failed_and_left_no_header_to_read_is_said_to_be_in_doubt(
        home, monkeypatch):
    a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0", "key": home.key()})

    def failed_and_damaged(_source, target):
        Path(target).write_bytes(b"{")
        raise OSError("the disk went away")

    with monkeypatch.context() as patch:
        patch.setattr(vault.os, "replace", failed_and_damaged)
        with pytest.raises(Exception) as raised:
            opened.join(vault.joint_secret(b"p0", home.key()))

    assert type(raised.value) is vault.JoinInDoubt, "an unreadable header is not the old one"
    assert candidates(home) == []
    assert vault.header_state() == "corrupt" and gate_admin.vault_both() is None
    assert access_gate.gate_state()["vault"] == "corrupt"


def the_code_slot_wraps_another_key(home, code) -> None:
    header = json.loads(home.header.read_text("utf-8"))
    header["slots"]["recovery"] = vault._wrap(
        bytes(32), vault._scrypt(recovery_code.secret(code), bytes.fromhex(header["salt"])))
    home.header.write_text(json.dumps(header), encoding="utf-8")


def test_a_confirmed_code_that_cannot_open_the_vault_is_no_way_out(home):
    code = a_gate_with_both(home)
    the_code_slot_wraps_another_key(home, code)
    assert pk.recovery_match(code) is not None
    assert not reads_what_was_stored({"recovery": recovery_code.secret(code)})

    home.unlock("p0")

    assert gate_admin.vault_both() == "waiting"
    assert reads_what_was_stored({"key": home.key()})
    assert access_gate.gate_state()["both_needs_answer"] is True


def test_a_code_confirmed_with_the_vault_closed_is_no_way_out_until_it_opens_the_vault(home):
    a_gate_with_both(home, code=False)
    opened = vault.open_vault({"password": b"p0"})
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, None)
    access_gate.revoke_current_vault()

    home.unlock("p0")
    assert gate_admin.vault_both() == "waiting", "a confirmed code that nothing proved"

    assert home.unlock(code)[1] is not None
    home.unlock("p0")
    assert gate_admin.vault_both() == "done"


def test_a_proof_that_was_edited_or_copied_from_another_vault_proves_nothing(home):
    code = a_gate_with_both(home)
    proof = json.loads(home.header.read_text("utf-8"))["recovery_proof"]
    header = json.loads(home.header.read_text("utf-8"))
    header["recovery_proof"] = ("0" if proof[0] != "0" else "1") + proof[1:]
    home.header.write_text(json.dumps(header), encoding="utf-8")

    home.unlock("p0")

    assert gate_admin.vault_both() == "waiting"
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})


def test_the_proof_holds_nothing_of_the_code(home):
    code = a_gate_with_both(home)

    said = home.header.read_text("utf-8")

    secret = recovery_code.secret(code)
    assert_vault_proof_hides(code, secret, said)
    assert set(json.loads(said)) == {"version", "salt", "slots", "check", "recovery_proof"}


def an_old_password_policy_gate(home, *, code=False):
    """A password-only gate with separate password and key slots still present in the vault."""
    made = a_gate_with_both(home, code=code)
    pk.set_policy("password")
    return made


def test_an_old_other_factor_slot_is_not_silently_removed_at_unlock(home):
    an_old_password_policy_gate(home)
    before = home.header.read_bytes()

    granted, opened = home.unlock("p0")

    assert granted and opened is not None
    assert reads_what_was_stored({"key": home.key()})
    assert home.header.read_bytes() == before


def test_the_state_says_the_vault_still_opens_with_the_other_factor_too(home):
    an_old_password_policy_gate(home)
    home.unlock("p0")

    assert access_gate.gate_state()["vault_opens_alone"] == ["key"]


def test_a_one_factor_policy_asks_before_removing_the_other_slot(home):
    a_gate_with_both(home, code=False)
    opened = vault.open_vault({"password": b"p0"})
    before = home.everything()

    with pytest.raises(gate_admin.Refused) as asked:
        gate_admin.set_policy("password", opened)

    assert type(asked.value) is gate_admin.NeedsAnswer, "the price is asked before anything else"
    assert str(asked.value) == gate_admin.price("password")
    assert home.everything() == before


def test_the_question_is_one_for_every_policy_that_takes_a_way_in(home):
    assert gate_admin.BOTH_WITHOUT_CODE == gate_admin.price("both")
    assert gate_admin.price("password") == (
        "With 'password' only the admin password opens the encrypted vault, and the key no "
        "longer does. There is no recovery code that was seen to open this vault, so if the "
        "password is ever lost, everything in the vault is lost for good. Make a recovery code "
        "first, or answer yes to go on without one. Nothing was changed.")
    assert "only the key opens the encrypted vault, and the admin password no longer does" in \
        gate_admin.price("key")


@pytest.mark.parametrize("policy, gone", [("password", "key"), ("key", "password")])
def test_on_yes_the_other_factor_no_longer_opens_the_vault(home, policy, gone):
    a_gate_with_both(home, code=False)
    opened = vault.open_vault({"password": b"p0"})

    gate_admin.set_policy(policy, opened, password="p0", drives=home.drives, without_code=True)

    assert gone not in vault.factors() and pk.get_policy() == policy
    pair = {"password": b"p0", "key": home.key()}
    assert reads_what_was_stored({policy: pair[policy]})
    assert not reads_what_was_stored({gone: pair[gone]})
    assert access_gate.gate_state()["vault_opens_alone"] == []


def test_with_a_proven_code_the_other_slot_goes_without_a_question(home):
    code = a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})

    gate_admin.set_policy("password", opened, password="p0", drives=home.drives)

    assert sorted(vault.factors()) == ["password", "recovery"]
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})


def test_an_old_gate_s_question_is_answered_by_choosing_its_policy_again(home):
    an_old_password_policy_gate(home)
    opened = home.unlock("p0")[1]

    with pytest.raises(gate_admin.NeedsAnswer):
        gate_admin.set_policy("password", opened, password="p0", drives=home.drives)
    gate_admin.set_policy("password", opened, password="p0", drives=home.drives,
                          without_code=True)

    assert vault.factors() == ["password"]


def the_slot_wraps_another_key(home, name: str, secret: bytes) -> None:
    header = json.loads(home.header.read_text("utf-8"))
    header["slots"][name] = vault._wrap(
        bytes(32), vault._scrypt(secret, bytes.fromhex(header["salt"])))
    home.header.write_text(json.dumps(header), encoding="utf-8")


@pytest.mark.parametrize("answer", ["yes", "a proven code"])
def test_a_policy_does_not_take_an_existing_slot_that_its_factor_cannot_open(home, answer):
    a_gate_with_both(home, code=answer == "a proven code")
    the_slot_wraps_another_key(home, "key", home.key())
    assert reads_what_was_stored({"password": b"p0"})
    assert not reads_what_was_stored({"key": home.key()})
    opened = vault.open_vault({"password": b"p0"})
    before = home.everything()

    with pytest.raises(gate_admin.Refused) as refused:
        gate_admin.set_policy("key", opened, password="p0", drives=home.drives,
                              without_code=answer == "yes")

    assert str(refused.value) == (
        "The key that is in does not open the encrypted vault's slot for the key. The policy "
        "'key' would take away the way in that the password gives, and the key would then not "
        "open the vault. Nothing was changed.")
    assert home.everything() == before
    assert reads_what_was_stored({"password": b"p0"})


def test_a_policy_reads_the_stored_data_back_before_it_drops_anything(home, monkeypatch):
    a_gate_with_both(home, code=False)
    opened = vault.open_vault({"password": b"p0"})
    before = home.everything()

    def unreadable(self):
        raise ValueError("vault data corrupt or tampered")

    monkeypatch.setattr(vault.Vault, "load", unreadable)
    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.set_policy("password", opened, password="p0", drives=home.drives,
                              without_code=True)

    assert home.everything() == before


WAITING_WORDS = ("The encrypted vault still opens with the password alone or the key alone, "
                 "until it is changed over to need both.")
ONE_FACTOR_WORDS = ("The encrypted vault still opens with the key alone too, though a start asks "
                    "only for the password.")
CHOICES_WORDS = ("Once you are in you are asked about it: make or prove a recovery code, "
                 "answer yes to go on without one, or leave it for now.")
BOTH_CHOICES_WORDS = "Once you are in, make or prove a recovery code, or leave it for now."


def test_a_waiting_vault_is_named_at_the_unlock_prompt(home):
    from src.security import gate_prompt
    a_gate_with_both(home, code=False)

    said = gate_prompt.Unlock().asks.policy

    assert said == ("Enter the admin password AND insert the physical key. " + WAITING_WORDS
                    + " " + BOTH_CHOICES_WORDS)


def test_a_slot_kept_beside_a_one_factor_policy_is_named_at_the_unlock_prompt(home):
    from src.security import gate_prompt
    an_old_password_policy_gate(home)

    assert gate_prompt.Unlock().asks.policy == ("Enter the admin password. " + ONE_FACTOR_WORDS
                                                + " " + CHOICES_WORDS)


def test_a_vault_with_nothing_beyond_its_policy_is_asked_as_before(home):
    from src.security import gate_prompt
    a_joint_gate(home)

    assert gate_prompt.Unlock().asks.policy == ("Enter the admin password AND insert the "
                                                "physical key, or type the recovery code.")


def at_the_console(monkeypatch, typed_password, *answers):
    asked = []
    waiting = iter(answers)

    def answer(prompt=""):
        asked.append(prompt)
        return next(waiting)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": typed_password)
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(access_gate, "_has_console", lambda: True)
    access_gate.revoke_current_vault()
    return asked


QUESTION = ("  Type CODE to make a recovery code now, the recovery code you have to prove it, or "
            "press Enter to leave it for now: ")


def test_the_console_unlock_asks_and_leaves_it_on_enter_and_asks_again(home, monkeypatch,
                                                                         capsys):
    a_gate_with_both(home, code=False)
    before = home.header.read_bytes()

    for _start in range(2):
        asked = at_the_console(monkeypatch, "p0", "")
        assert access_gate.enforce("console") is True
        assert asked == [QUESTION]
        said = capsys.readouterr()
        assert WAITING_WORDS in said.err and gate_admin.price("both") in said.err
        assert "Left as it is. You are asked again at the next unlock." in said.err

    assert home.header.read_bytes() == before


def test_the_console_unlock_takes_yes_as_enter_under_both(home, monkeypatch, capsys):
    a_gate_with_both(home, code=False)
    before = home.header.read_bytes()
    asked = at_the_console(monkeypatch, "p0", "YES")

    assert access_gate.enforce("console") is True

    assert asked == [QUESTION] and gate_admin.vault_both() == "waiting"
    said = capsys.readouterr().err
    assert "Left as it is. You are asked again at the next unlock." in said
    assert "Not finished." not in said and home.header.read_bytes() == before


def test_the_console_unlock_takes_the_code_typed_as_proof(home, monkeypatch, capsys):
    a_gate_with_both(home, code=False)
    opened = vault.open_vault({"password": b"p0"})
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, None)
    at_the_console(monkeypatch, "p0", code)

    assert access_gate.enforce("console") is True

    assert gate_admin.vault_both() == "done" and slots() == {"both", "recovery"}
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})
    capsys.readouterr()


def test_the_console_unlock_makes_a_code_first(home, monkeypatch, capsys):
    a_gate_with_both(home, code=False)
    shown = []

    def typed(_prompt=""):
        if not shown:
            shown.append("asked")
            return "CODE"
        found = re.search(r"\b(?:[0-9A-Z]{4}-){6}[0-9A-Z]{4}\b", capsys.readouterr().out)
        shown.append(found.group(0))
        return shown[1][-4:]
    at_the_console(monkeypatch, "p0")
    monkeypatch.setattr("builtins.input", typed)

    assert access_gate.enforce("console") is True

    assert gate_admin.vault_both() == "done" and slots() == {"both", "recovery"}
    assert reads_what_was_stored({"recovery": recovery_code.secret(shown[1])})


def test_the_console_unlock_takes_away_a_kept_slot_on_yes(home, monkeypatch, capsys):
    an_old_password_policy_gate(home)
    at_the_console(monkeypatch, "p0", "YES")

    assert access_gate.enforce("console") is True

    assert vault.factors() == ["password"] and not reads_what_was_stored({"key": home.key()})
    assert ONE_FACTOR_WORDS in capsys.readouterr().err


def at_the_window(monkeypatch, answer):
    import sys
    import types
    asked = []

    def ask_after_unlock(words):
        asked.append(words)
        return answer
    monkeypatch.setitem(sys.modules, "src.ui.dialogs", types.SimpleNamespace(
        unlock_gui=lambda: (True, "p0"), ask_after_unlock=ask_after_unlock))
    monkeypatch.setattr(access_gate, "_uses_gui_unlock", lambda ui: True)
    access_gate.revoke_current_vault()
    return asked


@pytest.mark.parametrize("answer", [True, False])
def test_a_windowed_unlock_offers_no_yes_under_both(home, monkeypatch, answer):
    a_gate_with_both(home, code=False)
    asked = at_the_window(monkeypatch, answer)

    assert access_gate.enforce("desktop") is True

    assert asked == [] and gate_admin.vault_both() == "waiting"


@pytest.mark.parametrize("answer, gone", [(True, True), (False, False)])
def test_a_windowed_unlock_still_asks_about_a_kept_slot(home, monkeypatch, answer, gone):
    an_old_password_policy_gate(home)
    asked = at_the_window(monkeypatch, answer)

    assert access_gate.enforce("desktop") is True

    assert asked == [ONE_FACTOR_WORDS + "\n\n" + gate_admin.price("password")
                     + "\n\nTo make a recovery code first, choose Not now and make one in "
                     "Settings, Access Gate: once it is confirmed, the next unlock finishes "
                     "this."]
    assert reads_what_was_stored({"key": home.key()}) is not gone


def test_an_unlock_with_a_proven_code_keeps_a_kept_slot_until_it_is_answered(home):
    code = an_old_password_policy_gate(home, code=True)

    granted, opened = home.unlock("p0")

    assert granted and opened is not None
    assert sorted(vault.factors()) == ["key", "password", "recovery"]
    assert reads_what_was_stored({"recovery": recovery_code.secret(code)})


def test_the_status_says_a_kept_slot_still_opens_the_vault(home, capsys):
    an_old_password_policy_gate(home)
    home.unlock("p0")

    access_gate.status_cli()

    assert ("  vault      : " + ONE_FACTOR_WORDS + " Choose 'password' again (--gate-policy "
            "password) to take that away: after a recovery code is proven, or with your yes to "
            "going on without one\n") in capsys.readouterr().out


def test_the_card_and_the_command_line_give_the_same_warning_for_a_password_alone():
    from pathlib import Path
    card = (Path(__file__).parents[1] / "src/ui/web/static/gate_card.js").read_text("utf-8")

    assert access_gate.ALONE_WORDS == (
        "Or make the new password the one thing the app asks for: the policy becomes "
        "'password', and the encrypted vault then opens with that password alone, or with the "
        "recovery code. The key no longer opens it.")
    assert f'"{access_gate.ALONE_WORDS}"' in card


def test_a_key_s_place_is_told_by_its_name_and_never_by_its_path(home, caplog):
    import logging
    caplog.set_level(logging.INFO)
    elsewhere, theirs = home.root / "mnt-usb", home.root / "their-stick"
    elsewhere.mkdir()
    theirs.mkdir()
    (theirs / pk.KEY_FILENAME).write_text('{"version": 1, "key_id": "CCK-SOMEONE1", "secret": "'
                                          + "ab" * 32 + '"}', encoding="utf-8")
    said = []
    for target, drives in ((elsewhere, home.drives), (home.root / "absent", home.drives),
                           (theirs, [home.stick, theirs])):
        with pytest.raises(gate_admin.Refused) as refused:
            gate_admin.enroll_key(target, None, drives=drives)
        said.append(str(refused.value))
    gate_admin.enroll_key(home.stick, None, drives=home.drives)
    made = home.root / "first-stick"
    made.mkdir()
    pk.create_physical_key(made)

    assert "mnt-usb" in said[0] and "stick" in said[0]
    assert "absent" in said[1]
    assert pk.KEY_FILENAME in said[2] and "their-stick" in said[2]
    logged = caplog.text
    assert "stick" in logged and "first-stick" in logged
    for words in (*said, logged):
        assert str(home.root) not in words, words


def test_the_limit_an_old_slot_grafted_back_opens_with_one_factor_and_is_not_called_done(home):
    # Migration keeps the data key. Restoring a slot from a copied header can still grant
    # access, so the reported state must acknowledge that limit.
    a_gate_with_both(home)
    old = json.loads(home.header.read_text("utf-8"))
    home.unlock("p0")
    assert gate_admin.vault_both() == "done"
    changed = json.loads(home.header.read_text("utf-8"))
    changed["slots"]["key"] = old["slots"]["key"]
    home.header.write_text(json.dumps(changed), encoding="utf-8")

    assert reads_what_was_stored({"key": home.key()})
    assert gate_admin.vault_both() == "waiting"
    assert access_gate.gate_state()["vault_opens_alone"] == ["key"]


def test_a_password_alone_takes_the_key_s_old_slot_away_as_its_warning_says(home):
    code = a_gate_with_both(home)
    (home.stick / pk.KEY_FILENAME).unlink()
    access_gate.revoke_current_vault()
    opened = home.unlock(code)[1]
    assert "key" in vault.factors()

    gate_admin.change_password("p-new", opened, alone=True)

    assert vault.factors() == ["password", "recovery"]
    assert reads_what_was_stored({"password": b"p-new"})
    assert "The key no longer opens it." in access_gate.ALONE_WORDS


def test_a_code_whose_slot_wraps_another_key_proves_nothing_when_it_is_typed(home):
    code = a_gate_with_both(home, code=False) or gate_admin.make_recovery_code(
        vault.open_vault({"password": b"p0"}))
    gate_admin.confirm_recovery_code(code, None)
    opened = home.unlock("p0")[1]
    the_code_slot_wraps_another_key(home, code)
    before = home.header.read_bytes()

    assert gate_admin.prove_code(opened, recovery_code.secret(code)) is False

    assert not gate_admin.way_out(opened) and home.header.read_bytes() == before


def test_an_old_proof_is_not_a_way_out_after_the_gate_accepts_a_new_code(home):
    old = a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})
    assert opened is not None and gate_admin.way_out(opened)
    new = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(new, None)
    assert pk.recovery_match(old) is None
    assert pk.recovery_match(new) is not None

    assert not gate_admin.way_out(opened)


def test_a_replaced_code_with_no_working_slot_cannot_remove_the_old_ways_in(home):
    old = a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})
    assert opened is not None
    new = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(new, None)
    opened.discard("recovery")
    assert pk.recovery_match(old) is None
    assert pk.recovery_match(new) is not None
    assert not reads_what_was_stored({"recovery": recovery_code.secret(new)})

    home.unlock("p0")

    assert gate_admin.vault_both() == "waiting"
    assert reads_what_was_stored({"key": home.key()})


def test_an_older_slot_and_its_proof_beside_a_newer_gate_are_no_way_out(home):
    a_gate_with_both(home)
    before = json.loads(home.header.read_text("utf-8"))
    opened = vault.open_vault({"password": b"p0"})
    new = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(new, opened)
    assert gate_admin.way_out(opened)
    current = json.loads(home.header.read_text("utf-8"))
    current["slots"]["recovery"] = before["slots"]["recovery"]
    current["recovery_proof"] = before["recovery_proof"]
    home.header.write_text(json.dumps(current), encoding="utf-8")

    assert not gate_admin.way_out(opened)


def test_the_proof_survives_json_key_order_and_the_checked_header_replace(home):
    a_gate_with_both(home)
    opened = vault.open_vault({"password": b"p0"})
    assert gate_admin.way_out(opened)
    header = json.loads(home.header.read_text("utf-8"))
    proof = header["recovery_proof"]
    slot = header["slots"]["recovery"]
    header["slots"]["recovery"] = {"nonce": slot["nonce"], "ct": slot["ct"]}
    home.header.write_text(json.dumps(header, sort_keys=True), encoding="utf-8")
    assert gate_admin.way_out(opened)

    home.unlock("p0")

    assert gate_admin.vault_both() == "done"
    assert json.loads(home.header.read_text("utf-8"))["recovery_proof"] == proof


def test_an_automatic_key_unlock_keeps_the_password_slot_without_an_answer(home, monkeypatch):
    an_old_password_policy_gate(home, code=True)
    pk.set_policy("key")
    assert pk.key_alone_suffices(home.drives)

    assert access_gate.enforce("console") is True

    assert reads_what_was_stored({"password": b"p0"})
    assert access_gate.gate_state()["vault_opens_alone"] == ["password"]


def test_a_console_unlock_with_a_proven_code_and_nobody_to_answer_keeps_the_slot(
        home, monkeypatch, capsys):
    an_old_password_policy_gate(home, code=True)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")

    assert access_gate.enforce("console") is True

    assert reads_what_was_stored({"key": home.key()})
    assert ONE_FACTOR_WORDS in capsys.readouterr().err


PROVEN_QUESTION = ("  Type YES to take that way in away now, or press Enter to leave it for now: ")


@pytest.mark.parametrize("answer, gone", [("YES", True), ("", False)])
def test_a_console_unlock_with_a_proven_code_says_the_slot_and_takes_it_only_on_yes(
        home, monkeypatch, capsys, answer, gone):
    an_old_password_policy_gate(home, code=True)
    asked = at_the_console(monkeypatch, "p0", answer)

    assert access_gate.enforce("console") is True

    assert asked == [PROVEN_QUESTION]
    said = capsys.readouterr().err
    assert (ONE_FACTOR_WORDS + " The recovery code that was seen to open this vault stays the "
            "other way in.") in said
    assert reads_what_was_stored({"key": home.key()}) is not gone


@pytest.mark.parametrize("answer, gone", [(True, True), (False, False)])
def test_a_windowed_unlock_with_a_proven_code_asks_before_taking_the_slot(
        home, monkeypatch, answer, gone):
    an_old_password_policy_gate(home, code=True)
    asked = []

    def ask_after_unlock(words, yes="Yes, go on without a recovery code"):
        asked.append((words, yes))
        return answer
    import sys
    import types
    monkeypatch.setitem(sys.modules, "src.ui.dialogs", types.SimpleNamespace(
        unlock_gui=lambda: (True, "p0"), ask_after_unlock=ask_after_unlock))
    monkeypatch.setattr(access_gate, "_uses_gui_unlock", lambda ui: True)

    assert access_gate.enforce("desktop") is True

    assert asked == [(ONE_FACTOR_WORDS + " The recovery code that was seen to open this vault "
                      "stays the other way in.", "Yes, take it away now")]
    assert reads_what_was_stored({"key": home.key()}) is not gone


@pytest.mark.parametrize("answer", ["", "YES"])
def test_the_command_asks_the_price_before_it_asks_for_a_secret(home, monkeypatch, capsys,
                                                                answer):
    a_gate_with_both(home, code=False)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.unlock("p0")[1])
    asked = []

    def typed_secret(prompt=""):
        asked.append(("secret", prompt))
        return "p0"

    def typed_answer(prompt=""):
        asked.append(("answer", prompt))
        return answer
    monkeypatch.setattr(access_gate.getpass, "getpass", typed_secret)
    monkeypatch.setattr("builtins.input", typed_answer)

    access_gate.set_policy_cli("both")

    assert [kind for kind, _prompt in asked] == ["answer"], asked
    assert gate_admin.vault_both() == "waiting"
    capsys.readouterr()


def test_a_vault_made_to_need_both_by_an_earlier_yes_is_kept(home, monkeypatch, capsys):
    _code, opened = a_joint_gate(home)
    gate_admin.remove_recovery_code(opened, without_code=True)
    assert slots() == {"both"}
    access_gate.revoke_current_vault()
    granted, opened = home.unlock("p0")
    assert granted and reads_what_was_stored({"password": b"p0", "key": home.key()})
    no_header_is_written(monkeypatch)

    gate_admin.set_policy("both", opened, password="p0", drives=home.drives)

    assert pk.get_policy() == "both" and slots() == {"both"}
    access_gate.status_cli()
    assert ("and nothing else does: if either one is lost, everything in it is lost for good"
            in capsys.readouterr().out)


@pytest.mark.parametrize("how", ["at the next unlock with the pair", "by choosing both again"])
def test_a_joint_change_left_by_an_earlier_yes_is_finished(home, how):
    _code, opened = an_either_gate(home, code=False)
    opened.ensure(vault.JOINT, vault.joint_secret(b"p0", home.key()))
    pk.set_policy("both")

    if how == "by choosing both again":
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives)
    else:
        access_gate.revoke_current_vault()
        home.unlock("p0")

    assert gate_admin.vault_both() == "done" and slots() == {"both"}
    assert reads_what_was_stored({"password": b"p0", "key": home.key()})
    assert not reads_what_was_stored({"password": b"p0"})
    assert not reads_what_was_stored({"key": home.key()})


CODES = ["no code", "a code that waits to be confirmed", "a code confirmed with the vault shut"]


@pytest.mark.parametrize("answer", [True, False], ids=["on yes", "with no answer"])
@pytest.mark.parametrize("code", CODES)
def test_both_is_not_made_without_a_proven_code_whatever_the_answer(home, code, answer):
    _none, opened = an_either_gate(home, code=False)
    if code != "no code":
        made = gate_admin.make_recovery_code(opened)
        if code == "a code confirmed with the vault shut":
            gate_admin.confirm_recovery_code(made, None)
    before = home.everything()

    with pytest.raises(gate_admin.Refused) as refused:
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives,
                              without_code=answer)

    assert type(refused.value) is gate_admin.Refused
    assert str(refused.value) == gate_admin.price("both")
    assert home.everything() == before and pk.get_policy() == "either"
    assert vault.JOINT not in slots()


def test_a_vault_that_waits_under_both_is_not_changed_over_on_yes(home):
    a_gate_with_both(home, code=False)
    opened = home.unlock("p0")[1]
    assert gate_admin.vault_both() == "waiting"
    before = home.everything()

    with pytest.raises(gate_admin.Refused) as refused:
        gate_admin.set_policy("both", opened, password="p0", drives=home.drives,
                              without_code=True)

    assert type(refused.value) is gate_admin.Refused
    assert str(refused.value) == gate_admin.price("both")
    assert home.everything() == before and gate_admin.vault_both() == "waiting"
    assert reads_what_was_stored({"password": b"p0"})
    assert reads_what_was_stored({"key": home.key()})


def test_the_words_for_both_offer_no_yes():
    assert gate_admin.price("both") == (
        "With 'both' the encrypted vault opens only with the admin password and the key "
        "together. No recovery code has been seen to open this vault, so if either the password "
        "or the key were lost, everything in it would be lost for good. The vault is made to "
        "need both only once a recovery code has been made, typed back and seen to open it. "
        "Make one first. In Settings, Access Gate, make a recovery code, type its last four "
        "characters back to confirm it and choose 'both' again, or run cyber-controller "
        "--gate-policy both and type CODE. Nothing was changed.")
    assert gate_admin.BOTH_WITHOUT_CODE == gate_admin.price("both")


def test_the_command_the_refusal_of_both_names_is_one_the_app_takes(home, monkeypatch, capsys):
    from src.app import _parse_args
    assert "run cyber-controller --gate-policy both and type CODE." in gate_admin.price("both")
    assert _parse_args(["--gate-policy", "both"]).gate_policy == "both"
    a_gate_with_both(home, code=False)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", home.unlock("p0")[1])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    asked = []

    def typed(prompt=""):
        asked.append(prompt)
        if len(asked) == 1:
            return "CODE"
        made = re.search(r"\b(?:[0-9A-Z]{4}-){6}[0-9A-Z]{4}\b", capsys.readouterr().out)
        return made.group(0)[-4:]
    monkeypatch.setattr("builtins.input", typed)

    assert access_gate.set_policy_cli("both") == 0

    assert asked == ["  Type CODE to make one first, or anything else to stop: ",
                     "  Type its last four characters to confirm that you have it: "]
    assert gate_admin.vault_both() == "done"


def test_the_console_unlock_still_offers_the_yes_for_a_kept_slot(home, monkeypatch, capsys):
    an_old_password_policy_gate(home)
    asked = at_the_console(monkeypatch, "p0", "")

    assert access_gate.enforce("console") is True

    assert asked == ["  Type YES to go on without a recovery code, CODE to make one now, the "
                     "recovery code you have to prove it, or press Enter to leave it for now: "]
    assert gate_admin.price("password") in capsys.readouterr().err
    assert reads_what_was_stored({"key": home.key()})
