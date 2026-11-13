"""The access gate writes what happened at it into the activity log: an unlock and what it was
made with, a start that was refused and why, each wrong attempt, and each change. Never what was
typed, and never a verifier."""
from __future__ import annotations

import json
import sys
import types

import pytest

from src.security import access_gate, audit_trail, gate_admin, vault
from src.security import physical_key as pk
from tests.support.gate_home import Died, GateHome, dies_at_write

WRONG = "not the password"


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def start(monkeypatch, typed=None) -> bool:
    """A launch. *typed* is given to every prompt, and with None nobody is there to type."""
    def answer(*_prompt):
        if typed is None:
            raise AssertionError("the gate asked for someone to be there")
        return typed

    access_gate.revoke_current_vault()
    with monkeypatch.context() as patch:
        patch.setattr("builtins.input", answer)
        patch.setattr(access_gate.getpass, "getpass", answer)
        return access_gate.enforce("console")


def key_out(monkeypatch) -> None:
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [])


def with_both(home):
    """A gate with a password and a key, under the policy that asks for both."""
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    home.logged_at_setup = audit_trail.app_trail().length
    return opened


# -- an unlock, and what it was made with -------------------------------------------------------

def test_an_unlock_with_the_password_is_recorded(home, monkeypatch):
    home.with_password("p0")

    assert start(monkeypatch, "p0") is True

    assert home.recorded() == [("access_gate_unlocked", {"by": "password"})]


def test_an_unlock_with_the_key_is_recorded_and_nobody_typed_anything(home, monkeypatch):
    home.with_key()

    assert start(monkeypatch) is True

    assert home.recorded() == [("access_gate_unlocked", {"by": "key"})]


def test_an_unlock_that_took_both_names_both(home, monkeypatch):
    with_both(home)

    assert start(monkeypatch, "p0") is True

    assert home.recorded() == [("access_gate_unlocked", {"by": "password and key"})]


@pytest.mark.parametrize("the_key_is_in, typed, by",
                         [(True, None, "key"), (False, "p0", "password")])
def test_under_either_the_record_names_the_one_that_was_used(
        home, monkeypatch, the_key_is_in, typed, by):
    with_both(home)
    gate_admin.set_policy("either")
    if not the_key_is_in:
        key_out(monkeypatch)

    assert start(monkeypatch, typed) is True

    assert home.recorded()[-1] == ("access_gate_unlocked", {"by": by})


def test_an_unlock_with_the_recovery_code_says_so_and_confirms_a_code_by_its_use(
        home, monkeypatch):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    home.logged_at_setup = audit_trail.app_trail().length

    assert start(monkeypatch, code) is True

    assert home.recorded() == [("access_gate_recovery_code_confirmed", {"by": "use"}),
                               ("access_gate_unlocked", {"by": "recovery code"})]


def test_a_start_with_the_gate_off_and_the_vault_kept_is_recorded_as_that(home, monkeypatch):
    opened = home.with_password("p0")
    gate_admin.remove_gate(opened)
    home.logged_at_setup = audit_trail.app_trail().length

    assert start(monkeypatch) is True

    assert home.recorded() == [("access_gate_unlocked", {"by": "gate off"})]


def test_a_start_with_no_gate_and_no_vault_is_no_business_of_the_gate(home, monkeypatch):
    assert start(monkeypatch) is True

    assert home.recorded() == []


def test_a_gate_that_is_passed_while_the_vault_stays_shut_says_that_too(home, monkeypatch):
    home.with_password("p0")

    def fails(*_args, **_kwargs):
        raise RuntimeError("the header cannot be read")

    monkeypatch.setattr(gate_admin, "settle", fails)

    assert start(monkeypatch, "p0") is True

    assert home.recorded() == [("access_gate_unlocked", {"by": "password", "vault_locked": True})]


def start_at_the_dialog(home, monkeypatch, typed) -> bool:
    """A launch at which the unlock dialog is shown, the key goes in while it is open, and
    *typed* is in its password field when Unlock is pressed. The dialog hands back what was
    typed whatever the policy."""
    looks = iter([[]])

    def dialog():
        return pk.check_access(password=typed)[0], typed

    monkeypatch.setattr(pk, "list_removable_drives", lambda: next(looks, home.drives))
    monkeypatch.setitem(sys.modules, "src.ui.qt.access_gate_dialog",
                        types.SimpleNamespace(unlock_gui=dialog))
    monkeypatch.setattr(access_gate, "_uses_gui_unlock", lambda ui: True)
    access_gate.revoke_current_vault()
    return access_gate.enforce(None)


@pytest.mark.parametrize("policy, typed, by", [
    ("key", "anything at all", "key"),
    ("either", WRONG, "key"),
    ("either", "p0", "password"),
    ("both", "p0", "password and key"),
])
def test_the_record_names_what_the_gate_took_not_what_was_in_the_field(
        home, monkeypatch, policy, typed, by):
    with_both(home)
    gate_admin.set_policy(policy)
    home.logged_at_setup = audit_trail.app_trail().length

    assert start_at_the_dialog(home, monkeypatch, typed) is True

    assert home.recorded() == [("access_gate_unlocked", {"by": by})]


# -- a start that was refused -------------------------------------------------------------------

def test_each_wrong_attempt_is_recorded_and_then_the_refusal(home, monkeypatch):
    home.with_password("p0")

    assert start(monkeypatch, WRONG) is False

    tries = [("access_gate_attempt_failed",
              {"why": "admin password required", "failed_attempts": n}) for n in range(1, 6)]
    assert home.recorded() == [*tries, ("access_gate_refused", {"why": "not unlocked"})]
    assert WRONG not in (home.root / "audit-trail.jsonl").read_text("utf-8")


def test_someone_who_leaves_the_prompt_is_recorded_as_a_start_that_was_not_unlocked(
        home, monkeypatch):
    home.with_password("p0")
    access_gate.revoke_current_vault()

    def leaves(_prompt=""):
        raise EOFError

    monkeypatch.setattr(access_gate.getpass, "getpass", leaves)

    assert access_gate.enforce("console") is False
    assert home.recorded() == [("access_gate_refused", {"why": "not unlocked"})]


def test_a_lockout_is_recorded_once_and_the_asking_during_it_is_counted(home, monkeypatch):
    home.with_password("p0")
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 2)
    monkeypatch.setattr(pk, "_now", lambda: 1_700_000_000.0)

    assert start(monkeypatch, WRONG) is False
    audit_trail.app_trail().flush()

    assert home.recorded() == [
        ("access_gate_attempt_failed", {"why": "admin password required", "failed_attempts": 1}),
        ("access_gate_attempt_failed", {"why": "admin password required", "failed_attempts": 2,
                                 "locked_for": 30}),
        ("access_gate_locked", {"remaining_secs": 30}),
        ("access_gate_refused", {"why": "locked"}),
        ("access_gate_locked", {"repeats": 2, "source": "gate", "summary": True}),
    ]


def test_a_gate_file_that_cannot_be_read_is_recorded_as_the_reason(home):
    home.with_password("p0")
    home.gate_file.write_text("{damaged", encoding="utf-8")

    assert access_gate.enforce("console") is False

    assert home.recorded() == [("access_gate_refused", {"why": "settings unreadable"})]


def test_a_vault_whose_gate_file_is_gone_is_recorded_as_the_reason(home):
    home.with_password("p0")
    home.gate_file.unlink()

    assert access_gate.enforce("console") is False

    assert home.recorded() == [("access_gate_refused", {"why": "vault with no gate"})]


def test_a_gate_file_that_does_not_open_the_vault_it_says_it_opens_is_recorded(home):
    opened = home.with_password("p0")
    gate_admin.remove_gate(opened)
    kept = json.loads(home.gate_file.read_text("utf-8"))
    kept["open"] = "00" * 32
    home.gate_file.write_text(json.dumps(kept), encoding="utf-8")
    home.logged_at_setup = audit_trail.app_trail().length

    assert access_gate.enforce("console") is False

    assert home.recorded() == [
        ("access_gate_refused", {"why": "vault not opened by the gate's settings"})]


def test_the_attempt_that_sets_the_duress_wipe_off_writes_nothing(home, monkeypatch):
    # What the wipe leaves behind is not decided in this unit. The attempts before it are there.
    home.with_password("p0")
    gate_admin.set_duress_wipe(2)
    home.logged_at_setup = audit_trail.app_trail().length

    assert pk.check_access(password=WRONG, drives=[])[0] is False
    denied, why = pk.check_access(password=WRONG, drives=[])

    assert denied is False and "wipe triggered" in why and not home.gate_file.exists()
    assert home.recorded() == [
        ("access_gate_attempt_failed", {"why": "admin password required", "failed_attempts": 1})]

    assert start(monkeypatch, WRONG) is True, "after a wipe there is no gate"
    assert [action for action, _details in home.recorded()] == ["access_gate_attempt_failed"]


# -- asked again inside the app -----------------------------------------------------------------

def test_a_wrong_answer_inside_the_app_is_recorded_as_one_made_in_the_session(home):
    home.with_password("p0")

    assert access_gate.prove(WRONG)[0] is False
    assert access_gate.prove("p0") == (True, "")
    assert access_gate.prove(None)[0] is False, "nothing presented is not an attempt"

    assert home.recorded() == [("access_gate_attempt_failed", {
        "why": "admin password required", "failed_attempts": 1, "in_session": True})]


# -- a change -----------------------------------------------------------------------------------

def test_each_change_of_the_gate_is_recorded_where_it_is_made(home):
    gate_admin.change_password("p0", None)
    opened = vault.open_vault({"password": b"p0"})
    kid = gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    gate_admin.set_policy("either")
    gate_admin.set_duress_wipe(9)
    first = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(first, opened)
    gate_admin.make_recovery_code(opened)
    assert gate_admin.drop_unconfirmed_recovery_code(opened) is True
    assert gate_admin.remove_recovery_code(opened) is True
    assert gate_admin.remove_gate(opened) is True

    assert home.recorded() == [
        ("access_gate_password_set", {}),
        ("access_gate_key_made", {"key_id": kid}),
        ("access_gate_policy_set", {"policy": "either"}),
        ("access_gate_duress_wipe_set", {"after_failures": 9}),
        ("access_gate_recovery_code_made", {}),
        ("access_gate_recovery_code_confirmed", {}),
        ("access_gate_recovery_code_made", {}),
        ("access_gate_recovery_code_dropped", {}),
        ("access_gate_recovery_code_removed", {}),
        ("access_gate_removed", {"vault_kept": True}),
    ]


def test_a_change_that_changes_nothing_is_not_recorded(home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    home.logged_at_setup = audit_trail.app_trail().length

    gate_admin.confirm_recovery_code(code, opened)
    assert gate_admin.drop_unconfirmed_recovery_code(opened) is False
    gate_admin.remove_recovery_code(opened)
    assert gate_admin.remove_recovery_code(opened) is False
    gate_admin.remove_gate(opened)
    assert gate_admin.remove_gate(opened) is True, "removed already"

    assert [action for action, _details in home.recorded()] == [
        "access_gate_recovery_code_removed", "access_gate_removed"]


def test_a_gate_removed_when_its_vault_is_gone_says_that_none_was_kept(home):
    home.with_password("p0")
    for file in (home.header, home.state / "vault.enc"):
        file.unlink()

    assert gate_admin.remove_gate(None) is False
    assert gate_admin.remove_gate(None) is False, "no gate is left to remove"

    assert home.recorded() == [("access_gate_removed", {"vault_kept": False})]


@pytest.mark.parametrize("refused", [
    lambda home: gate_admin.change_password("p1", None),
    lambda home: gate_admin.change_password("", vault.open_vault({"password": b"p0"})),
    lambda home: gate_admin.enroll_key(home.root / "nowhere", None, drives=home.drives),
    lambda home: gate_admin.make_recovery_code(None),
    lambda home: gate_admin.confirm_recovery_code("0000-0000-0000-0000-0000-0000-0000"),
    lambda home: gate_admin.remove_gate(None),
], ids=["a password with the vault shut", "an empty password", "a key in no folder",
        "a code with the vault shut", "a code that is not the one", "removal with the vault shut"])
def test_a_change_that_is_refused_is_not_recorded(home, refused):
    home.with_password("p0")

    with pytest.raises(gate_admin.Refused):
        refused(home)

    assert home.recorded() == []


@pytest.mark.parametrize("change, problem", [
    (lambda: gate_admin.set_policy("key"), "no physical key"),
    (lambda: gate_admin.set_policy("nonsense"), "policy must be one of"),
    (lambda: gate_admin.set_duress_wipe(-1), "whole number"),
], ids=["a policy the gate cannot meet", "no such policy", "no such threshold"])
def test_a_setting_the_gate_does_not_take_is_not_recorded(home, change, problem):
    home.with_password("p0")

    with pytest.raises(ValueError, match=problem):
        change()

    assert home.recorded() == []


@pytest.mark.parametrize("write, recorded", [(1, []), (2, []), (3, ["access_gate_password_set"])])
def test_a_change_cut_short_is_recorded_only_once_it_has_taken_effect(
        home, monkeypatch, write, recorded):
    # Write 1 gives the vault a second slot, write 2 is the gate's and makes the new password
    # the password, write 3 tidies the vault.
    opened = home.with_password("p0")

    with pytest.raises(Died), dies_at_write(write, monkeypatch):
        gate_admin.change_password("p1", opened)

    assert [action for action, _details in home.recorded()] == recorded
    assert pk.verify_admin_password("p1") is bool(recorded)


# -- the commands in a terminal -----------------------------------------------------------------

def typing(monkeypatch, *answers):
    """The prompts of a gate command are answered with *answers*, in order."""
    waiting = iter(answers)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(waiting))
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(waiting))


def test_the_commands_leave_the_same_records(home, monkeypatch, capsys):
    typing(monkeypatch, "p0", "p0")
    assert access_gate.set_password_cli() == 0
    access_gate._CURRENT_VAULT = vault.open_vault({"password": b"p0"})
    assert access_gate.create_key_cli(str(home.stick)) == 0
    assert access_gate.set_policy_cli("either") == 0
    assert access_gate.set_policy_cli("nonsense") == 2

    made, make = [], gate_admin.make_recovery_code
    monkeypatch.setattr(gate_admin, "make_recovery_code",
                        lambda authority: made.append(make(authority)) or made[-1])
    monkeypatch.setattr("builtins.input", lambda _prompt="": made[-1][-4:])
    assert access_gate.recovery_code_cli() == 0
    assert access_gate.remove_recovery_code_cli() == 0
    assert access_gate.clear_cli() == 0

    assert [action.removeprefix("access_gate_") for action, _details in home.recorded()] == [
        "password_set", "key_made", "policy_set", "recovery_code_made",
        "recovery_code_confirmed", "recovery_code_removed", "removed"]
    assert made[-1] not in (home.root / "audit-trail.jsonl").read_text("utf-8")
    capsys.readouterr()


@pytest.mark.parametrize("gate, typed, by", [
    ("password", ["p0"], {"by": "password"}),
    ("key", [], {"by": "key"}),
    ("code", ["<the code>", "p-new", "p-new"], {"by": "recovery code", "new_password": True}),
])
def test_a_rebuilt_gate_is_recorded_with_what_opened_the_vault(
        home, monkeypatch, capsys, gate, typed, by):
    code = None
    if gate == "key":
        home.with_key()
    else:
        opened = home.with_password("p0")
        if gate == "code":
            code = gate_admin.make_recovery_code(opened)
            gate_admin.confirm_recovery_code(code, opened)
    home.gate_file.write_text("{damaged", encoding="utf-8")
    home.logged_at_setup = audit_trail.app_trail().length
    typing(monkeypatch, *[code if answer == "<the code>" else answer for answer in typed])

    assert access_gate.recover_cli() == 0

    assert home.recorded() == [("access_gate_recovered", by)]
    capsys.readouterr()


def test_a_gate_that_was_off_is_rebuilt_as_off_and_recorded_so(home, capsys):
    opened = home.with_password("p0")
    gate_admin.remove_gate(opened)
    damaged = json.loads(home.gate_file.read_text("utf-8"))
    damaged["policy"] = 3
    home.gate_file.write_text(json.dumps(damaged), encoding="utf-8")
    home.logged_at_setup = audit_trail.app_trail().length

    assert access_gate.recover_cli() == 0

    assert home.recorded() == [("access_gate_recovered", {"by": "gate off"})]
    capsys.readouterr()


# -- nothing secret -----------------------------------------------------------------------------

def secrets_of(value) -> set[str]:
    """Every text of some length inside a parsed file: verifiers, salts, the opening secret."""
    if isinstance(value, dict):
        return set().union(*(secrets_of(inner) for inner in value.values()), set())
    if isinstance(value, list):
        return set().union(*(secrets_of(inner) for inner in value), set())
    return {value} if isinstance(value, str) and len(value) >= 16 else set()


def test_the_log_holds_no_password_no_code_no_key_and_nothing_the_gate_file_holds(
        home, monkeypatch):
    opened = home.with_password("the-admin-password")
    kid = gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    code = gate_admin.make_recovery_code(opened)
    held = set()
    for file in (home.gate_file, home.header, home.stick / pk.KEY_FILENAME):
        held |= secrets_of(json.loads(file.read_text("utf-8")))
    assert start(monkeypatch, WRONG) is False
    assert start(monkeypatch, code) is True
    assert start(monkeypatch, "the-admin-password") is True
    access_gate.prove("another wrong answer")
    gate_admin.remove_gate(access_gate.get_current_vault())
    held |= secrets_of(json.loads(home.gate_file.read_text("utf-8")))
    held -= {kid}   # the key's name is no secret, and the record of making it gives it

    written = (home.root / "audit-trail.jsonl").read_text("utf-8")

    assert len(held) > 6 and home.key().hex() in held, "the files were not read"
    for secret in (*held, code, code.replace("-", ""), "the-admin-password", WRONG,
                   "another wrong answer"):
        assert secret not in written
