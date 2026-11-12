"""src/security/gate_admin.py: a change of the gate's factors can never lose the vault.

The rule under test: at every instant of a change, including a crash at that instant, at least
one secret the owner holds opens both the gate and the vault, and the vault still holds what was
in it. Every test runs on a scratch state folder, with a folder standing in for the stick.
"""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.security import access_gate, gate_admin, vault
from src.security import physical_key as pk

NOTE = "the node keys"


class Died(BaseException):
    """The process ended here. Nothing after this line of the change ran, no clean-up either."""


@pytest.fixture
def home(tmp_path, monkeypatch):
    state, stick = tmp_path / "state", tmp_path / "stick"
    state.mkdir()
    stick.mkdir()
    monkeypatch.setenv("CC_GATE_CONFIG", str(state / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(state))
    # The real cost of each derivation is a tenth of a second and this file makes hundreds.
    monkeypatch.setattr(pk, "_N", 2 ** 4)
    monkeypatch.setattr(vault, "_N", 2 ** 4)
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 10 ** 6)
    access_gate.revoke_current_vault()
    return SimpleNamespace(state=state, stick=stick, drives=[stick], root=tmp_path)


def unlock(home, password=None):
    """What a launch does: the gate decides, then the vault is opened. (granted, vault)."""
    granted, _why = pk.check_access(password=password, drives=home.drives)
    return granted, (gate_admin.settle(password, home.drives) if granted else None)


def key_on(home):
    return pk._read_key_secret(home.stick / pk.KEY_FILENAME)


def key_only_gate(home):
    gate_admin.enroll_key(home.stick, None, drives=home.drives)
    granted, opened = unlock(home)
    assert granted and opened is not None
    opened.set("note", NOTE)
    return opened


def password_gate(home, password="p0"):
    gate_admin.change_password(password, None)
    granted, opened = unlock(home, password)
    assert granted and opened is not None
    opened.set("note", NOTE)
    return opened


def everything(home) -> dict:
    """Every byte the three stores hold."""
    files = [*home.state.iterdir(), *home.stick.iterdir()]
    return {path.name: path.read_bytes() for path in files
            if path.is_file() and path.suffix != ".lock"}


def nothing_is_pending(home) -> None:
    assert "key_next" not in pk.load_config()
    assert vault.staged() == []
    assert not (home.stick / pk.STAGED_KEY_FILENAME).exists()


def opens_and_holds_the_note(secrets: dict) -> bool:
    opened = vault.open_vault(secrets)
    return opened is not None and opened.get("note") == NOTE


# -- the defect ---------------------------------------------------------------------------------

def test_replacing_the_key_of_a_key_only_gate_keeps_the_vault(home):
    opened = key_only_gate(home)
    old = key_on(home)

    gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    new = key_on(home)
    assert new != old
    granted, reopened = unlock(home)
    assert granted and reopened is not None and reopened.get("note") == NOTE
    assert not opens_and_holds_the_note({"key": old}), "the old key still opens the vault"
    assert vault.factors() == ["key"]
    nothing_is_pending(home)


def test_the_command_run_again_on_a_key_only_gate_keeps_the_vault(home, monkeypatch, capsys):
    # The reported trigger: --create-physical-key a second time, on the stick that is in.
    key_only_gate(home)
    monkeypatch.setattr(pk, "list_removable_drives", lambda: home.drives)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    assert access_gate.enforce("console") is True

    assert access_gate.create_key_cli(str(home.stick)) == 0

    said = capsys.readouterr()
    assert "NOT" not in said.err and "required" not in said.err, said.err
    assert "opens the encrypted vault" in said.out
    access_gate.revoke_current_vault()
    assert access_gate.enforce("console") is True
    assert access_gate.get_current_vault().get("note") == NOTE


# -- every other change ends with every factor opening the vault ------------------------------

def test_a_key_is_added_to_a_password_gate(home):
    opened = password_gate(home)

    gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert opens_and_holds_the_note({"password": b"p0"})
    assert opens_and_holds_the_note({"key": key_on(home)})
    assert sorted(vault.factors()) == ["key", "password"]
    nothing_is_pending(home)


def test_a_password_is_added_to_a_key_gate(home):
    opened = key_only_gate(home)

    gate_admin.change_password("p1", opened)

    assert pk.verify_admin_password("p1")
    assert opens_and_holds_the_note({"password": b"p1"})
    assert opens_and_holds_the_note({"key": key_on(home)})
    nothing_is_pending(home)


def test_the_password_is_changed(home):
    opened = password_gate(home, "p0")

    gate_admin.change_password("p1", opened)

    assert pk.verify_admin_password("p1") and not pk.verify_admin_password("p0")
    assert opens_and_holds_the_note({"password": b"p1"})
    assert vault.open_vault({"password": b"p0"}) is None
    nothing_is_pending(home)


def test_the_key_is_replaced_on_a_gate_that_also_has_a_password(home):
    opened = password_gate(home)
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    first = key_on(home)

    gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert key_on(home) != first
    assert opens_and_holds_the_note({"key": key_on(home)})
    assert opens_and_holds_the_note({"password": b"p0"})
    assert vault.open_vault({"key": first}) is None
    nothing_is_pending(home)


def test_the_first_factor_of_a_new_gate_makes_the_vault(home):
    gate_admin.change_password("p0", None)

    assert vault.factors() == ["password"]
    assert vault.open_vault({"password": b"p0"}) is not None


# -- a refusal changes nothing ----------------------------------------------------------------

def test_a_vault_that_is_not_open_refuses_every_change_and_changes_nothing(home):
    key_only_gate(home)
    before = everything(home)

    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.enroll_key(home.stick, None, drives=home.drives)
    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.change_password("p1", None)

    assert everything(home) == before


def test_a_vault_replaced_under_the_session_refuses_and_changes_nothing(home):
    # Another process replaced the vault. The handle this session holds is for the old one.
    opened = password_gate(home, "p0")
    header = home.state / "vault.hdr.json"
    changed = json.loads(header.read_text(encoding="utf-8"))
    changed["check"]["ct"] = "00" * (len(changed["check"]["ct"]) // 2)
    header.write_text(json.dumps(changed), encoding="utf-8")
    before = everything(home)

    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.change_password("p1", opened)
    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert everything(home) == before


def test_a_folder_the_app_never_looks_in_is_refused_before_anything_is_written(home):
    elsewhere = home.root / "mnt-usb"
    elsewhere.mkdir()

    with pytest.raises(gate_admin.Refused, match="would never be found") as refused:
        gate_admin.enroll_key(elsewhere, None, drives=home.drives)

    assert str(home.stick) in str(refused.value), "it says where the app does look"
    assert list(elsewhere.iterdir()) == []
    assert not pk.has_physical_key() and not vault.exists()


def test_a_key_file_of_another_gate_is_never_written_over(home):
    key_only_gate(home)
    theirs = json.dumps({"version": 1, "key_id": "CCK-SOMEONE1", "secret": "ab" * 32})
    other_stick = home.root / "their-stick"
    other_stick.mkdir()
    (other_stick / pk.KEY_FILENAME).write_text(theirs, encoding="utf-8")
    _granted, opened = unlock(home)

    with pytest.raises(gate_admin.Refused, match="does not belong to this gate"):
        gate_admin.enroll_key(other_stick, opened, drives=[home.stick, other_stick])

    assert (other_stick / pk.KEY_FILENAME).read_text(encoding="utf-8") == theirs
    assert [path.name for path in other_stick.iterdir()] == [pk.KEY_FILENAME]
    nothing_is_pending(home)


def test_an_unreadable_key_file_is_not_written_over_either(home):
    (home.stick / pk.KEY_FILENAME).write_text("not a key", encoding="utf-8")

    with pytest.raises(gate_admin.Refused, match="does not belong to this gate"):
        gate_admin.enroll_key(home.stick, None, drives=home.drives)

    assert (home.stick / pk.KEY_FILENAME).read_text(encoding="utf-8") == "not a key"


def test_an_empty_password_and_a_path_that_is_no_folder_are_refused(home):
    with pytest.raises(gate_admin.Refused):
        gate_admin.change_password("", None)
    with pytest.raises(gate_admin.Refused, match="is not a folder"):
        gate_admin.enroll_key(home.root / "absent", None, drives=home.drives)
    assert not pk.is_configured() and not vault.exists()


def test_a_staging_file_left_by_a_crashed_attempt_does_not_block_the_next(home):
    opened = key_only_gate(home)
    (home.stick / pk.STAGED_KEY_FILENAME).write_text("half a key", encoding="utf-8")

    gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert opens_and_holds_the_note({"key": key_on(home)})
    nothing_is_pending(home)


# -- a crash after every step -----------------------------------------------------------------
# The step named is the first one that does NOT run. Everything before it has been written, and
# the clean-up that an exception would trigger does not run either: the process is gone.

KEY_STEPS = [
    ("gate", "stage_key_file"), ("vault", "stage"), ("gate", "stage_key_verifier"),
    ("gate", "commit_key_file"), ("gate", "promote_key_verifier"), ("vault", "promote")]
PASSWORD_STEPS = [("vault", "stage"), ("gate", "set_admin_password"), ("vault", "promote")]
CLEAN_UP = [("gate", "discard_key_verifier"), ("gate", "discard_key_file"), ("vault", "discard")]


def _holder(side):
    # Looked up when it is used: another test file reloads these modules, and the class a
    # handle is made from is then a new one.
    return vault.Vault if side == "vault" else pk


@contextlib.contextmanager
def dies_before(step, monkeypatch, *, clean_up_runs=False,
                error: type[BaseException] = Died):
    side, name = step

    def die(*args, **kwargs):
        raise error("the step did not run")

    with monkeypatch.context() as patch:
        patch.setattr(_holder(side), name, die)
        if not clean_up_runs:
            for undo_side, undo in CLEAN_UP:
                patch.setattr(_holder(undo_side), undo, lambda *a, **k: False)
        yield


@pytest.mark.parametrize("step", KEY_STEPS, ids=lambda step: step[1])
@pytest.mark.parametrize("with_password", [False, True], ids=["key-only", "key-and-password"])
def test_a_crash_before_any_step_of_a_key_change_leaves_a_key_that_opens_everything(
        home, monkeypatch, step, with_password):
    if with_password:
        opened = password_gate(home, "p0")
        gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    else:
        opened = key_only_gate(home)
    typed = "p0" if with_password else None

    with dies_before(step, monkeypatch), pytest.raises(Died):
        gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    # A new process, with the stick as the crash left it.
    access_gate.revoke_current_vault()
    granted, reopened = unlock(home, typed)
    assert granted, "no key on the stick is accepted by the gate"
    assert reopened is not None and reopened.get("note") == NOTE, "the vault is lost"
    nothing_is_pending(home)
    # And it stays that way: a second launch finds a settled gate.
    granted, again = unlock(home, typed)
    assert granted and again is not None and again.get("note") == NOTE


@pytest.mark.parametrize("step", PASSWORD_STEPS, ids=lambda step: step[1])
def test_a_crash_before_any_step_of_a_password_change_leaves_a_password_that_opens_everything(
        home, monkeypatch, step):
    opened = password_gate(home, "p0")

    with dies_before(step, monkeypatch), pytest.raises(Died):
        gate_admin.change_password("p1", opened)

    access_gate.revoke_current_vault()
    working = [typed for typed in ("p0", "p1") if unlock(home, typed)[0]]
    assert len(working) == 1, f"the gate accepts {working}"
    granted, reopened = unlock(home, working[0])
    assert reopened is not None and reopened.get("note") == NOTE, "the vault is lost"
    assert vault.staged() == []
    other = "p1" if working[0] == "p0" else "p0"
    assert vault.open_vault({"password": other.encode()}) is None


@pytest.mark.parametrize("step", KEY_STEPS[:4], ids=lambda step: step[1])
def test_a_step_that_fails_before_the_change_takes_effect_is_undone(home, monkeypatch, step):
    opened = key_only_gate(home)
    old = key_on(home)
    before = everything(home)

    with dies_before(step, monkeypatch, clean_up_runs=True, error=OSError), pytest.raises(OSError):
        gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert key_on(home) == old and opens_and_holds_the_note({"key": old})
    nothing_is_pending(home)
    assert everything(home)[pk.KEY_FILENAME] == before[pk.KEY_FILENAME]


@pytest.mark.parametrize("step", KEY_STEPS[4:], ids=lambda step: step[1])
def test_a_step_that_fails_after_the_change_took_effect_does_not_fail_the_change(
        home, monkeypatch, step):
    opened = key_only_gate(home)
    old = key_on(home)

    with dies_before(step, monkeypatch, clean_up_runs=True, error=OSError):
        gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert key_on(home) != old
    access_gate.revoke_current_vault()
    granted, reopened = unlock(home)
    assert granted and reopened is not None and reopened.get("note") == NOTE
    nothing_is_pending(home)


def test_a_password_step_that_fails_before_the_change_takes_effect_is_undone(home, monkeypatch):
    opened = password_gate(home, "p0")

    with dies_before(PASSWORD_STEPS[1], monkeypatch, clean_up_runs=True, error=OSError), \
            pytest.raises(OSError):
        gate_admin.change_password("p1", opened)

    assert pk.verify_admin_password("p0") and opens_and_holds_the_note({"password": b"p0"})
    assert vault.staged() == []


def test_a_key_moved_to_another_stick_is_undone_when_only_the_old_stick_comes_back(
        home, monkeypatch):
    # The change took effect on the new stick and the process died before it was finished.
    # Later only the old stick is inserted. The old key still works, and the change is dropped.
    opened = key_only_gate(home)
    old = key_on(home)
    new_stick = home.root / "new-stick"
    new_stick.mkdir()

    with dies_before(KEY_STEPS[4], monkeypatch), pytest.raises(Died):
        gate_admin.enroll_key(new_stick, opened, drives=[home.stick, new_stick])

    access_gate.revoke_current_vault()
    granted, reopened = unlock(home)
    assert granted and reopened is not None and reopened.get("note") == NOTE
    assert key_on(home) == old
    nothing_is_pending(home)


# -- what an unlock settles -------------------------------------------------------------------

def test_a_factor_the_gate_accepts_and_the_vault_does_not_know_gets_a_slot(home, monkeypatch):
    # The state older versions could leave: a key in the gate that was never added to the vault.
    password_gate(home, "p0")
    pk.create_physical_key(home.stick)
    assert vault.factors() == ["password"]

    granted, opened = unlock(home, "p0")

    assert granted and opened is not None
    assert sorted(vault.factors()) == ["key", "password"]
    assert opens_and_holds_the_note({"key": key_on(home)})


def test_a_wrong_password_typed_beside_a_good_key_gets_no_slot(home):
    opened = password_gate(home, "p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    pk.set_policy("either")
    before = (home.state / "vault.hdr.json").read_bytes()

    granted, reopened = unlock(home, "not the password")

    assert granted and reopened is not None and reopened.get("note") == NOTE
    assert vault.open_vault({"password": b"not the password"}) is None
    assert (home.state / "vault.hdr.json").read_bytes() == before


def test_a_gate_whose_vault_is_missing_gets_a_vault_at_the_next_unlock(home):
    pk.set_admin_password("p0")
    assert not vault.exists()

    granted, opened = unlock(home, "p0")

    assert granted and opened is not None and vault.factors() == ["password"]


def test_nothing_is_opened_when_nothing_was_presented(home):
    password_gate(home, "p0")

    assert gate_admin.settle(None, home.drives) is None
    assert gate_admin.settle("wrong", home.drives) is None


# -- the pieces -------------------------------------------------------------------------------

def test_a_staged_slot_is_not_a_factor_until_it_is_promoted(home):
    opened = password_gate(home, "p0")

    opened.stage("password", b"p1")
    assert vault.factors() == ["password"] and vault.staged() == ["password"]
    assert opened.slot_opened_by("password", b"p0") == "password"
    assert opened.slot_opened_by("password", b"p1") == "password-next"
    assert opened.slot_opened_by("password", b"p2") is None
    assert opens_and_holds_the_note({"password": b"p0"})
    assert opens_and_holds_the_note({"password": b"p1"})

    assert opened.promote("password") is True and opened.promote("password") is False
    assert vault.staged() == [] and vault.open_vault({"password": b"p0"}) is None
    assert opens_and_holds_the_note({"password": b"p1"})
    assert opened.is_current(), "the handle is still good after its own edits"

    opened.stage("password", b"p2")
    assert opened.discard("password") is True and opened.discard("password") is False
    assert vault.open_vault({"password": b"p2"}) is None
    assert opened.ensure("password", b"p1") is False, "it already opens a slot"
    assert opened.ensure("key", b"k" * 32) is True and "key" in vault.factors()


def test_a_slot_of_another_vault_is_not_taken_for_this_ones(home):
    # The vault on disk is replaced by another that takes the same password. The handle is for
    # the first one, and a slot that yields another key is not one of its slots.
    opened = password_gate(home, "p0")
    for name in ("vault.hdr.json", "vault.enc"):
        (home.state / name).unlink(missing_ok=True)
    vault.set_factor("password", b"p0")
    assert vault.open_vault({"password": b"p0"}) is not None

    assert opened.slot_opened_by("password", b"p0") is None
    assert opened.is_current() is False


def test_a_first_key_is_written_through_a_rename_and_never_over_a_key_file(home):
    kid = pk.create_physical_key(home.stick)

    assert kid.startswith("CCK-") and pk.key_present(home.drives)
    assert [path.name for path in home.stick.iterdir()] == [pk.KEY_FILENAME]
    before = (home.stick / pk.KEY_FILENAME).read_bytes()
    with pytest.raises(FileExistsError):
        pk.create_physical_key(home.stick)
    assert (home.stick / pk.KEY_FILENAME).read_bytes() == before


def test_a_key_that_does_not_read_back_is_not_kept(home, monkeypatch):
    monkeypatch.setattr(pk, "_read_key_secret", lambda path: None)

    with pytest.raises(OSError, match="does not read back"):
        pk.stage_key_file(home.stick, "CCK-TESTTEST", b"s" * 32)

    assert list(home.stick.iterdir()) == []


def test_a_header_with_a_staged_slot_still_opens_for_a_reader_that_predates_them(home):
    # 2.0.1 looked up a slot by the factor's name and never listed the others.
    opened = password_gate(home, "p0")
    opened.stage("password", b"p1")
    header = json.loads((home.state / "vault.hdr.json").read_text(encoding="utf-8"))

    def as_2_0_1_reads_it(available: dict):
        salt = bytes.fromhex(header["salt"])
        for name, secret in available.items():
            slot = header["slots"].get(name)
            if slot and vault._unwrap(slot, vault._scrypt(secret, salt)) is not None:
                return True
        return False

    assert as_2_0_1_reads_it({"password": b"p0"}) is True
    assert set(header) == {"version", "salt", "slots", "check"}


def test_removing_the_key_forgets_a_staged_one_too(home):
    key_only_gate(home)
    pk.stage_key_verifier("CCK-PENDING1", b"n" * 32)

    pk.remove_physical_key()

    cfg = pk.load_config()
    assert cfg["key"] is None and "key_next" not in cfg


def test_the_gate_accepts_the_old_key_and_the_new_while_a_change_is_open(home):
    key_only_gate(home)
    old = key_on(home)
    kid, new = pk.new_key()
    pk.stage_key_verifier(kid, new)

    assert pk.present_key_secret(home.drives) == old
    pk.stage_key_file(home.stick, kid, new)
    assert pk.present_key_secret(home.drives) == new, "the new key is preferred when both are in"
    assert pk.foreign_key_on(home.stick) is False
    assert Path(home.stick / pk.STAGED_KEY_FILENAME).exists()
