"""The policy ``both`` in the encrypted vault: the password and the key together open it, and a
recovery code is the one other way in.

Every test runs on a scratch state folder, with a folder standing in for the stick. A copied
vault is a copy of the header, the data file and the key file in another folder, opened with no
gate in front of it: what someone who took the files would try.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
from pathlib import Path

import pytest

from src.security import access_gate, gate_admin, recovery_code, vault
from src.security import physical_key as pk
from tests.support.gate_home import Died, GateHome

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


# -- decision 2: an old header is changed over at a full unlock ------------------------------------

def a_gate_with_both(home, *, code: bool = True):
    """A password and a key under the default policy, a vault that holds STORED in a slot for
    each factor, as every version before this one left it, and a confirmed recovery code. The
    session is over. Returns the code, or None."""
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


# -- the change-over, ended or failed at each of its steps ---------------------------------------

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
    """Inside the block the change-over meets *fault*: a name in FAULTS, or a function that
    patches. Nothing else the unlock does meets it."""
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


# -- decision 3: the header that was committed stays as it is -------------------------------------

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


# -- decision 4: a factor is changed under the joint slot ----------------------------------------

def joint_and_code_only(home, password: bytes, code) -> None:
    """The vault holds the joint slot and the code's, the password and the key in now open it
    together, and neither alone does."""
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
