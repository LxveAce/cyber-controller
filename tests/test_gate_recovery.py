"""The recovery code: it opens the gate and the vault when the password is forgotten or the key is
lost, whatever the policy. A new code works beside the old one until it is confirmed or used, and
no crash while one is made, confirmed or dropped leaves the user holding a code that stopped
working."""
from __future__ import annotations

import json
import re
import sys
import threading
import types

import pytest

import src.app as app
from src.security import access_gate, gate_admin, recovery_code, vault
from src.security import physical_key as pk
from src.security.macro_storage_owner import require_storage_owner
from tests.support.gate_home import (
    NOTE,
    Died,
    GateHome,
    assert_secret_absent,
    dies_at_write,
    holds_the_note,
    opens_the_vault,
    passes_the_gate,
)

CODE = re.compile(r"\b(?:[0-9A-HJKMNP-TV-Z]{4}-){6}[0-9A-HJKMNP-TV-Z]{4}\b")


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def confirmed_code(opened) -> str:
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    return code


def mistyped(code: str) -> str:
    plain = code.replace("-", "")
    return plain[:-1] + next(c for c in recovery_code.ALPHABET if c != plain[-1])


def counters(home) -> tuple[int, int]:
    """The failures counted toward the cooldown, and those counted toward the duress wipe."""
    cfg = json.loads(home.gate_file.read_text("utf-8"))
    return cfg.get("failed_attempts", 0), cfg.get("wipe_failures", 0)


def works(code: str) -> bool:
    return passes_the_gate(code) and opens_the_vault(code)


def opens_nothing(code: str) -> bool:
    return not passes_the_gate(code) and not opens_the_vault(code)


def feed(monkeypatch, *typed) -> None:
    answers = iter(typed)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda prompt="": next(answers))


# -- making one, and the one before it --------------------------------------------------------

def test_a_code_is_made_for_a_gate_works_at_once_and_is_kept_nowhere(home):
    opened = home.with_password("p0")

    code = gate_admin.make_recovery_code(opened)

    assert CODE.fullmatch(code) and works(code)
    stored = b"".join(home.everything().values())
    assert_secret_absent(code.encode(), stored, "gate and vault files")
    assert_secret_absent(code.replace("-", "").encode(), stored, "gate and vault files")
    state = access_gate.gate_state()
    assert state["has_recovery"] and state["recovery_unconfirmed"]
    assert state["change_pending"] is False, "a code that waits is not a change cut short"


def test_a_confirmed_code_is_the_gates_code(home):
    opened = home.with_password("p0")

    code = confirmed_code(opened)

    assert works(code) and not pk.recovery_pending()
    assert sorted(vault.factors()) == ["password", "recovery"] and vault.staged() == []
    assert set(json.loads(home.gate_file.read_text("utf-8"))["recovery"]) == {
        "salt", "hash", "n", "r", "p"}


def test_there_is_no_code_without_a_gate_and_none_with_the_vault_closed(home):
    with pytest.raises(gate_admin.Refused, match="no access gate yet"):
        gate_admin.make_recovery_code(None)
    assert not home.gate_file.exists() and not vault.exists()

    home.with_password("p0")
    before = home.everything()
    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.make_recovery_code(None)
    assert home.everything() == before and not pk.has_recovery()


def test_the_code_from_before_works_until_the_new_one_is_confirmed(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)

    new = gate_admin.make_recovery_code(opened)
    assert works(old) and works(new)

    gate_admin.confirm_recovery_code(new, opened)
    assert works(new) and opens_nothing(old)
    assert vault.staged() == [] and not pk.recovery_pending()


def test_a_new_code_that_is_used_at_the_gate_is_confirmed_by_that(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    granted, reopened = home.unlock(new)

    assert granted and reopened.get("note") == NOTE
    assert works(new) and opens_nothing(old) and not pk.recovery_pending()


def test_using_the_code_from_before_leaves_the_new_one_waiting(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    granted, reopened = home.unlock(old)

    assert granted and reopened.get("note") == NOTE
    assert works(old) and works(new) and pk.recovery_pending()


def test_another_code_replaces_the_one_that_was_never_confirmed(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    never_confirmed = gate_admin.make_recovery_code(opened)

    newest = gate_admin.make_recovery_code(opened)

    assert works(old) and works(newest) and opens_nothing(never_confirmed)


def test_only_the_code_that_waits_can_be_confirmed(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)
    before = home.everything()

    for not_it in (old, recovery_code.new_code(), mistyped(new), "", None):
        with pytest.raises(gate_admin.Refused, match="not the recovery code that is waiting"):
            gate_admin.confirm_recovery_code(not_it, opened)
    assert home.everything() == before

    gate_admin.confirm_recovery_code(new, opened)
    gate_admin.confirm_recovery_code(new, opened)    # said twice: nothing more happens
    assert works(new) and opens_nothing(old)


def test_a_code_is_confirmed_without_the_vault_and_the_next_unlock_finishes_it(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    gate_admin.confirm_recovery_code(new)
    assert passes_the_gate(new) and not passes_the_gate(old)

    assert home.unlock("p0")[0]
    assert works(new) and opens_nothing(old) and vault.staged() == []


def test_a_code_that_was_never_confirmed_can_be_dropped(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    assert gate_admin.drop_unconfirmed_recovery_code(opened) is True

    assert works(old) and opens_nothing(new)
    assert gate_admin.drop_unconfirmed_recovery_code(opened) is False
    with pytest.raises(gate_admin.Refused, match="not open"):
        gate_admin.drop_unconfirmed_recovery_code(None)


def test_a_code_whose_slot_could_not_be_dropped_stays_at_the_gate(home, monkeypatch):
    # Its verifier gone and its slot still there would read, at the next unlock, as a
    # confirmation that was cut short, and the code from before would be put out of use.
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    def in_use(_vault, _name):
        raise gate_admin.StorageUnavailable("gate vault generation changed")

    with monkeypatch.context() as patch:
        patch.setattr(vault.Vault, "discard", in_use)
        with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
            gate_admin.drop_unconfirmed_recovery_code(opened)

    assert works(old) and works(new)
    assert home.unlock("p0")[0]
    assert works(old) and works(new)


def test_a_removed_code_opens_nothing(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    assert gate_admin.remove_recovery_code(opened) is True

    assert opens_nothing(old) and opens_nothing(new)
    assert vault.factors() == ["password"] and vault.staged() == []
    assert access_gate.gate_state()["has_recovery"] is False
    assert gate_admin.remove_recovery_code(opened) is False


def test_the_code_outlives_a_change_of_the_password_and_of_the_key(home):
    opened = home.with_password("p0")
    code = confirmed_code(opened)

    gate_admin.change_password("p1", opened)
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)

    assert pk.check_access(password=code, drives=[])[0] is True and works(code)


# -- unlocking with it ------------------------------------------------------------------------

@pytest.mark.parametrize("policy", ["both", "either", "password", "key"])
def test_the_code_opens_the_gate_and_the_vault_whatever_the_policy(home, policy):
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    code = confirmed_code(opened)
    pk.set_policy(policy)
    (home.stick / pk.KEY_FILENAME).unlink()       # the key is lost, and so is the password

    granted, why = pk.check_access(password=code, drives=home.drives)
    reopened = gate_admin.settle(code, home.drives)

    assert granted is True and why == pk.RECOVERY
    assert reopened is not None and reopened.get("note") == NOTE


def test_the_code_is_typed_at_the_console_where_the_password_is(home, monkeypatch, capsys):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    feed(monkeypatch, code.lower().replace("-", " "))

    assert access_gate.enforce("console") is True

    assert access_gate.get_current_vault().get("note") == NOTE
    assert access_gate.gate_state()["unlocked_with_recovery"] is True
    assert "Unlocked with the recovery code" in capsys.readouterr().err


def test_a_gate_with_only_a_key_takes_the_code_at_its_prompt(home, monkeypatch, capsys):
    opened = home.with_key()
    code = confirmed_code(opened)
    (home.stick / pk.KEY_FILENAME).unlink()
    feed(monkeypatch, code)

    assert access_gate.enforce("console") is True

    assert access_gate.get_current_vault().get("note") == NOTE
    assert "or type the recovery code" in capsys.readouterr().err


def test_an_ordinary_unlock_is_not_an_unlock_by_code(home, monkeypatch):
    opened = home.with_password("p0")
    confirmed_code(opened)
    feed(monkeypatch, "p0")

    assert access_gate.enforce("console") is True

    state = access_gate.gate_state()
    assert state["unlocked_with_recovery"] is False and state["has_recovery"] is True


def test_the_session_is_no_longer_one_unlocked_by_code_once_it_is_locked_again(home, monkeypatch):
    opened = home.with_password("p0")
    feed(monkeypatch, confirmed_code(opened))
    assert access_gate.enforce("console") is True

    access_gate.revoke_current_vault()

    assert access_gate.gate_state()["unlocked_with_recovery"] is False


def test_a_wrong_code_is_a_failed_attempt_like_any_other(home):
    opened = home.with_password("p0")
    confirmed_code(opened)
    not_this_gates = recovery_code.new_code()

    granted, why = pk.check_access(password=not_this_gates, drives=home.drives)

    assert granted is False and "mistyped" not in why
    assert counters(home) == (1, 1)
    assert gate_admin.settle(not_this_gates, home.drives) is None


def test_a_mistyped_code_is_named_and_counts_toward_the_cooldown_only(home):
    opened = home.with_password("p0")
    code = confirmed_code(opened)

    granted, why = pk.check_access(password=mistyped(code), drives=home.drives)

    assert granted is False and "a character mistyped" in why and "(failed: 1)" in why
    assert counters(home) == (1, 0)


def test_a_mistyped_code_brings_the_duress_wipe_no_closer(home, monkeypatch):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    pk.set_wipe_on_failures(3)
    wiped = []
    monkeypatch.setattr(pk, "trigger_duress_wipe", lambda: wiped.append("wiped") or True)

    for _ in range(5):
        pk.check_access(password=mistyped(code), drives=home.drives)
    assert wiped == [] and counters(home) == (5, 0)

    for _ in range(3):
        pk.check_access(password="not the password", drives=home.drives)
    assert wiped == ["wiped"]


def test_a_text_shaped_like_a_mistyped_code_is_still_tried_as_the_password(home):
    # A password set before this version may have that shape, and it must go on working.
    shaped = mistyped(recovery_code.new_code())
    opened = home.with_password(shaped)
    confirmed_code(opened)

    assert pk.check_access(password=shaped, drives=home.drives) == (True, "ok")


def test_a_gate_without_a_code_treats_one_as_a_wrong_password(home):
    home.with_password("p0")

    granted, why = pk.check_access(password=mistyped(recovery_code.new_code()),
                                   drives=home.drives)

    assert granted is False and "mistyped" not in why
    assert counters(home) == (1, 1)


def test_the_lockout_holds_for_the_code_too(home, monkeypatch):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 2)
    for _ in range(2):
        pk.check_access(password="wrong", drives=home.drives)

    granted, why = pk.check_access(password=code, drives=home.drives)

    assert granted is False and "locked" in why


# -- what the code is for ---------------------------------------------------------------------

def test_a_forgotten_password_is_replaced_after_an_unlock_by_code(home, monkeypatch):
    opened = home.with_password("forgotten")
    code = confirmed_code(opened)
    access_gate.revoke_current_vault()
    feed(monkeypatch, code, "p-new", "p-new")   # at the unlock, then the new password twice

    assert access_gate.enforce("console") is True
    assert access_gate.set_password_cli() == 0

    assert home.unlock("p-new")[1].get("note") == NOTE
    assert pk.check_access(password="forgotten", drives=home.drives)[0] is False
    assert vault.open_vault({"password": b"forgotten"}) is None
    assert works(code)


def test_a_lost_key_is_replaced_after_an_unlock_by_code(home, monkeypatch):
    opened = home.with_key()
    code = confirmed_code(opened)
    lost = home.key()
    (home.stick / pk.KEY_FILENAME).unlink()
    access_gate.revoke_current_vault()
    feed(monkeypatch, code)

    assert access_gate.enforce("console") is True
    assert access_gate.create_key_cli(str(home.stick)) == 0

    assert home.key() != lost and home.unlock()[1].get("note") == NOTE
    assert vault.open_vault({"key": lost}) is None, "the lost key still opens the vault"
    assert works(code)


# -- a gate that asks for the key alone -------------------------------------------------------

def nobody_is_there(*_prompt):
    raise AssertionError("the gate asked for someone to be there")


def test_a_gate_with_only_a_key_starts_without_asking_when_the_key_is_in(home, monkeypatch):
    home.with_key()
    monkeypatch.setattr("builtins.input", nobody_is_there)
    monkeypatch.setattr(access_gate.getpass, "getpass", nobody_is_there)

    assert access_gate.enforce("console") is True

    assert access_gate.get_current_vault().get("note") == NOTE


def gate_with_a_password_and_a_key(home, policy: str):
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    pk.set_policy(policy)
    access_gate.revoke_current_vault()


def test_a_gate_that_takes_either_starts_without_asking_when_the_key_is_in(home, monkeypatch):
    gate_with_a_password_and_a_key(home, "either")
    monkeypatch.setattr("builtins.input", nobody_is_there)
    monkeypatch.setattr(access_gate.getpass, "getpass", nobody_is_there)

    assert access_gate.enforce("console") is True

    assert access_gate.get_current_vault().get("note") == NOTE


def test_no_unlock_window_is_shown_when_the_key_that_is_in_suffices(home, monkeypatch):
    gate_with_a_password_and_a_key(home, "either")
    monkeypatch.setattr(access_gate, "can_show_windows", lambda: True)
    monkeypatch.setitem(sys.modules, "src.ui.dialogs",
                        types.SimpleNamespace(unlock_gui=nobody_is_there))

    assert access_gate.enforce("desktop") is True


def test_a_gate_that_asks_for_both_still_asks_for_the_password_with_the_key_in(
        home, monkeypatch):
    gate_with_a_password_and_a_key(home, "both")
    asked = []

    def type_it(_prompt=""):
        assert counters(home) == (0, 0), "looking for the key counted as a failed attempt"
        asked.append("asked")
        return "p0"

    monkeypatch.setattr(access_gate.getpass, "getpass", type_it)

    assert access_gate.enforce("console") is True

    assert asked == ["asked"]


def test_a_gate_with_only_a_key_asks_for_it_when_it_is_not_in(home, monkeypatch, capsys):
    home.with_key()
    pocket = home.root / "pocket"
    (home.stick / pk.KEY_FILENAME).rename(pocket)
    asked = []

    def insert_it_and_press_enter(*_prompt):
        assert counters(home) == (0, 0), "a start with the key out counted as a failed attempt"
        asked.append("asked")
        pocket.rename(home.stick / pk.KEY_FILENAME)
        return ""

    monkeypatch.setattr("builtins.input", insert_it_and_press_enter)

    assert access_gate.enforce("console") is True

    assert asked == ["asked"] and "Insert the physical key" in capsys.readouterr().err


# -- a crash at every write -------------------------------------------------------------------
# Each scene is a change of the recovery code. It is cut off before its first write, before its
# second, and so on past its last. Then the app starts again.

def make(opened, held):
    held["new"] = gate_admin.make_recovery_code(opened)


SCENES = {
    # name: (codes the user holds before, what is done, codes that must go on working)
    "a first code is made": ([], make, []),
    "a second code is made": (["old"], make, ["old"]),
    "a code is made over one that was never confirmed": (["old", "waiting"], make, ["old"]),
    "a first code is confirmed": (
        ["waiting"], lambda opened, held: gate_admin.confirm_recovery_code(held["waiting"], opened),
        ["waiting"]),
    "a second code is confirmed": (
        ["old", "waiting"],
        lambda opened, held: gate_admin.confirm_recovery_code(held["waiting"], opened),
        ["waiting"]),
    "a code that waits is dropped": (
        ["old", "waiting"],
        lambda opened, held: gate_admin.drop_unconfirmed_recovery_code(opened), ["old"]),
    "the code is removed": (
        ["old", "waiting"], lambda opened, held: gate_admin.remove_recovery_code(opened), []),
}
MOST_WRITES = 4


def set_the_scene(home, before):
    opened = home.with_password("p0")
    held = {}
    if "old" in before:
        held["old"] = confirmed_code(opened)
    if "waiting" in before:
        held["waiting"] = gate_admin.make_recovery_code(opened)
    return opened, held


@pytest.mark.parametrize("first_unlock", ["with the password", "with a code"])
@pytest.mark.parametrize("write", range(1, MOST_WRITES + 2))
@pytest.mark.parametrize("scene", SCENES)
def test_a_crash_never_leaves_a_code_the_user_holds_that_has_stopped_working(
        home, monkeypatch, scene, write, first_unlock):
    before, change, kept = SCENES[scene]
    opened, held = set_the_scene(home, before)

    try:
        with dies_at_write(write, monkeypatch):
            change(opened, held)
        kept = [*kept, *(["new"] if "new" in held else [])]   # it was shown: it has to work
    except Died:
        pass
    access_gate.revoke_current_vault()

    for name in kept:
        assert works(held[name]), f"the {name} code stopped working"
    typed = held[kept[0]] if kept and first_unlock == "with a code" else "p0"
    granted, reopened = home.unlock(typed)
    assert granted and reopened is not None and reopened.get("note") == NOTE
    for name in kept:
        assert works(held[name]), f"the {name} code stopped working at the next unlock"
    for name, code in held.items():
        assert works(code) or opens_nothing(code), (
            f"the {name} code opens the gate or the vault and not the other")
    assert access_gate.gate_state()["change_pending"] is False
    assert holds_the_note({"password": b"p0"})


@pytest.mark.parametrize("scene", SCENES)
def test_the_crashes_above_reach_past_the_last_write_of_every_change(home, monkeypatch, scene):
    before, change, _kept = SCENES[scene]
    opened, held = set_the_scene(home, before)

    with dies_at_write(99, monkeypatch) as made:
        change(opened, held)

    assert 1 <= made[0] <= MOST_WRITES


# -- the vault follows the gate ---------------------------------------------------------------

def test_a_factor_the_gate_no_longer_has_keeps_no_slot_in_the_vault(home):
    # A gate rebuilt from the password alone: the key that was lost, or stolen, must not go on
    # opening the vault's file for whoever has it.
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    code = confirmed_code(opened)
    lost_key = home.key()
    assert holds_the_note({"key": lost_key})
    pk.rebuild_config(password="p0")

    assert home.unlock("p0")[1].get("note") == NOTE

    assert vault.factors() == ["password"]
    assert vault.open_vault({"key": lost_key}) is None and opens_nothing(code)


def test_a_slot_this_version_does_not_know_is_left_alone(home):
    opened = home.with_password("p0")
    opened._edit_slots(lambda slots, wrap: slots.__setitem__("later-factor", wrap(b"secret")))

    assert home.unlock("p0")[0]

    assert sorted(vault.factors()) == ["later-factor", "password"]


def test_a_vault_is_never_left_with_no_slot(home):
    opened = home.with_password("p0")

    assert opened.drop("password") is False

    assert holds_the_note({"password": b"p0"})


def test_a_recovery_code_alone_never_makes_a_vault(home):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    home.header.unlink()
    (home.state / "vault.enc").unlink()

    granted, reopened = home.unlock(code)

    assert granted is True and reopened is None and not vault.exists()


# -- two apps at once -------------------------------------------------------------------------

def test_an_unlock_elsewhere_waits_for_a_change_to_finish(home, monkeypatch):
    # Settled halfway through, the change of the password would have ended with a password the
    # gate takes and the vault does not.
    opened = home.with_password("p0")
    halfway, carry_on = threading.Event(), threading.Event()
    set_the_verifier = pk.set_admin_password

    def slowly(new):
        halfway.set()
        assert carry_on.wait(20)
        set_the_verifier(new)

    monkeypatch.setattr(pk, "set_admin_password", slowly)
    change = threading.Thread(target=gate_admin.change_password, args=("p1", opened))
    unlock = threading.Thread(target=gate_admin.settle, args=("p0", home.drives))
    change.start()
    assert halfway.wait(20)
    unlock.start()
    unlock.join(0.5)
    waited = unlock.is_alive()
    carry_on.set()
    change.join(20)
    unlock.join(20)

    assert waited, "the unlock did not wait for the change"
    assert home.unlock("p1")[1].get("note") == NOTE


def test_the_settling_at_unlock_holds_the_lock_from_its_first_look_at_the_gate(
        home, monkeypatch):
    # What it reads from the gate and what it then writes to the vault are one step. With the
    # lock taken only for each write, a whole change by another process fits in between, and
    # the slot it wrote is then written over with the secret that was read before it.
    home.with_password("p0")
    looks = []
    verify = pk.verify_admin_password

    def look(password):
        require_storage_owner()
        looks.append("held")
        return verify(password)

    monkeypatch.setattr(pk, "verify_admin_password", look)

    assert gate_admin.settle("p0", home.drives) is not None

    assert looks == ["held"]


def test_a_change_is_refused_while_the_store_is_held_elsewhere(home, monkeypatch):
    opened = home.with_password("p0")
    before = home.everything()

    def held_elsewhere(**_how):
        raise gate_admin.StorageBusy("storage owner busy")

    monkeypatch.setattr(gate_admin, "storage_fence", held_elsewhere)

    for change in (lambda: gate_admin.change_password("p1", opened),
                   lambda: gate_admin.make_recovery_code(opened),
                   lambda: gate_admin.enroll_key(home.stick, opened, drives=home.drives)):
        with pytest.raises(gate_admin.Refused, match="in use.*Nothing was changed"):
            change()
    assert home.everything() == before


def test_a_vault_changed_under_a_change_refuses_it(home):
    # Another copy of the app replaced the vault after this one opened it.
    opened = home.with_password("p0")
    home.header.unlink()
    (home.state / "vault.enc").unlink()
    vault.set_factor("password", b"p0")
    before = home.everything()

    for change in (lambda: gate_admin.change_password("p1", opened),
                   lambda: gate_admin.make_recovery_code(opened)):
        with pytest.raises(gate_admin.Refused, match="was changed.*Nothing was changed"):
            change()
    assert home.everything() == before


def test_a_gate_is_still_set_up_where_the_store_can_have_no_lock(home, monkeypatch):
    # A home folder that others may write to, for one. No vault is kept there, and the gate
    # is a gate all the same.
    def no_lock_here(**_how):
        raise gate_admin.StorageUnavailable("storage owner unavailable")

    monkeypatch.setattr(gate_admin, "storage_fence", no_lock_here)
    monkeypatch.setattr(vault, "storage_fence", no_lock_here)

    gate_admin.change_password("p0", None)

    assert pk.check_access(password="p0", drives=[])[0] is True and not vault.exists()


# -- the gate file and the state --------------------------------------------------------------

@pytest.mark.parametrize("field", ["recovery", "recovery_next"])
@pytest.mark.parametrize("bad", [None, {"salt": 5, "hash": "x"}, "text", {}],
                         ids=["null", "a malformed verifier", "text", "an empty object"])
def test_a_recovery_verifier_that_is_not_one_makes_the_gate_file_corrupt(home, field, bad):
    home.with_password("p0")
    cfg = json.loads(home.gate_file.read_text("utf-8"))
    cfg[field] = bad
    home.gate_file.write_text(json.dumps(cfg), encoding="utf-8")

    assert pk.config_state() == "corrupt"
    assert pk.check_access(password="p0", drives=home.drives)[0] is False


def test_the_state_says_whether_there_is_a_code_and_never_the_code(home):
    opened = home.with_password("p0")
    assert access_gate.gate_state()["has_recovery"] is False
    assert "recovery code: not set" in access_gate.state_line()

    code = confirmed_code(opened)

    state = access_gate.gate_state()
    assert state["has_recovery"] is True and state["recovery_unconfirmed"] is False
    assert "recovery" in state["vault_factors"]
    told = json.dumps(state) + access_gate.state_line()
    assert_secret_absent(code, told, "gate status")
    assert_secret_absent(code.replace("-", ""), told, "gate status")
    assert "recovery code: set" in access_gate.state_line()


def test_the_status_says_when_a_code_waits_and_when_one_does_not_open_the_vault(home, capsys):
    opened = home.with_password("p0")
    first = gate_admin.make_recovery_code(opened)
    access_gate.status_cli()
    assert "recovery   : made, and waits to be confirmed" in capsys.readouterr().out
    state = access_gate.gate_state()
    assert state["recovery_unconfirmed"] and not state["recovery_confirmed"]

    gate_admin.confirm_recovery_code(first, opened)
    assert access_gate.gate_state()["recovery_confirmed"] is True
    gate_admin.make_recovery_code(opened)

    access_gate.status_cli()
    said = capsys.readouterr().out
    assert "a new one waits to be confirmed" in said and "does not open" not in said
    assert "cut short" not in said

    opened.drop("recovery")
    access_gate.status_cli()
    assert "it does not open the encrypted vault" in capsys.readouterr().out


@pytest.mark.parametrize("scene, write", [("a second code is made", 2),
                                          ("a second code is confirmed", 2)])
def test_the_state_says_when_a_change_of_the_code_was_cut_short(
        home, monkeypatch, capsys, scene, write):
    before, change, _kept = SCENES[scene]
    opened, held = set_the_scene(home, before)
    with pytest.raises(Died), dies_at_write(write, monkeypatch):
        change(opened, held)

    assert access_gate.gate_state()["change_pending"] is True
    access_gate.status_cli()
    assert "cut short" in capsys.readouterr().out

    assert home.unlock("p0")[0]
    assert access_gate.gate_state()["change_pending"] is False


def test_a_removed_gate_keeps_no_recovery_code(home):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    new = gate_admin.make_recovery_code(opened)

    gate_admin.remove_gate(opened)

    assert pk.has_recovery() is False and opens_nothing(old) and opens_nothing(new)


# -- recovering a damaged gate with it --------------------------------------------------------

def test_a_damaged_gate_is_rebuilt_from_the_code_and_a_new_password_is_set_at_once(
        home, monkeypatch, capsys):
    # The password is forgotten and the gate file is damaged. The code opens the vault, and a
    # code on its own is not a gate, so a password is asked for in the same run.
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    home.gate_file.write_text("{", encoding="utf-8")
    feed(monkeypatch, code, "p-new", "p-new")

    assert access_gate.recover_cli() == 0

    assert pk.config_state() == "configured" and pk.verify_admin_password("p-new")
    assert works(code), "the code that was presented is kept"
    assert holds_the_note({"password": b"p-new"})
    assert vault.open_vault({"password": b"p0"}) is None, "the forgotten password opens nothing"
    said = capsys.readouterr().out
    assert "the recovery code, with the new admin password" in said
    assert home.unlock("p-new")[1].get("note") == NOTE


@pytest.mark.parametrize("typed_again", ["", "something else"])
def test_a_new_password_that_is_not_typed_twice_alike_rebuilds_nothing(
        home, monkeypatch, capsys, typed_again):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    home.gate_file.write_text("{", encoding="utf-8")
    before = home.everything()
    feed(monkeypatch, code, "p-new", typed_again)

    assert access_gate.recover_cli() == 2

    assert home.everything() == before
    assert "Nothing was changed" in capsys.readouterr().err


def test_a_damaged_gate_is_rebuilt_from_the_key_and_the_code_with_no_new_password(
        home, monkeypatch, capsys):
    opened = home.with_key()
    code = confirmed_code(opened)
    home.gate_file.write_text("{", encoding="utf-8")
    feed(monkeypatch, code)

    assert access_gate.recover_cli() == 0

    assert pk.has_physical_key() and not pk.has_admin_password() and works(code)
    assert "the recovery code." in capsys.readouterr().out


@pytest.mark.parametrize("presented, gone", [("old", "waiting"), ("waiting", "old")])
def test_the_code_that_rebuilt_the_gate_is_its_only_code_afterwards(
        home, monkeypatch, presented, gone):
    opened = home.with_password("p0")
    held = {"old": confirmed_code(opened), "waiting": gate_admin.make_recovery_code(opened)}
    home.gate_file.write_text("{", encoding="utf-8")
    feed(monkeypatch, held[presented], "p-new", "p-new")

    assert access_gate.recover_cli() == 0

    assert works(held[presented]) and opens_nothing(held[gone])
    assert home.unlock("p-new")[1].get("note") == NOTE
    assert works(held[presented]) and opens_nothing(held[gone])
    assert vault.staged() == [] and not pk.recovery_pending()


def test_a_mistyped_code_rebuilds_nothing_and_is_named(home, monkeypatch, capsys):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    home.gate_file.write_text("{", encoding="utf-8")
    before = home.everything()
    feed(monkeypatch, mistyped(code))

    assert access_gate.recover_cli() == 2

    assert home.everything() == before
    assert "a character mistyped" in capsys.readouterr().err


def test_a_code_that_is_not_this_vaults_rebuilds_nothing(home, monkeypatch, capsys):
    opened = home.with_password("p0")
    confirmed_code(opened)
    home.gate_file.write_text("{", encoding="utf-8")
    before = home.everything()
    feed(monkeypatch, recovery_code.new_code())

    assert access_gate.recover_cli() == 2

    assert home.everything() == before
    said = capsys.readouterr().err
    assert "Nothing was changed" in said and "mistyped" not in said


def test_a_gate_rebuilt_from_the_password_has_no_code_and_says_so(home, monkeypatch, capsys):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    home.gate_file.write_text("{", encoding="utf-8")
    feed(monkeypatch, "p0")

    assert access_gate.recover_cli() == 0

    assert "neither is a recovery code" in capsys.readouterr().out
    assert not passes_the_gate(code)
    assert home.unlock("p0")[1].get("note") == NOTE
    assert opens_nothing(code)


# -- the commands -----------------------------------------------------------------------------

def typing_back(capsys, shown, ending):
    def typed(_prompt=""):
        shown.append(CODE.search(capsys.readouterr().out).group(0))
        return ending(shown[0])
    return typed


def test_the_command_shows_a_code_and_confirms_it_when_its_ending_is_typed_back(
        home, monkeypatch, capsys):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)
    shown = []
    monkeypatch.setattr("builtins.input",
                        typing_back(capsys, shown, lambda code: code[-4:].lower()))

    assert access_gate.recovery_code_cli() == 0

    assert "Confirmed" in capsys.readouterr().out
    assert works(shown[0]) and opens_nothing(old) and not pk.recovery_pending()


@pytest.mark.parametrize("ending", [lambda code: "", lambda code: code[:4]],
                         ids=["nothing typed", "the wrong characters"])
def test_a_code_that_is_not_confirmed_at_the_command_works_and_so_does_the_one_before(
        home, monkeypatch, capsys, ending):
    opened = home.with_password("p0")
    old = confirmed_code(opened)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)
    shown = []
    monkeypatch.setattr("builtins.input", typing_back(capsys, shown, ending))

    assert access_gate.recovery_code_cli() == 0

    said = capsys.readouterr().out
    assert "Not confirmed" in said and "so does the one from before" in said
    assert works(shown[0]) and works(old) and pk.recovery_pending()


def test_the_command_makes_no_code_when_the_vault_cannot_be_opened(home, monkeypatch, capsys):
    home.with_password("p0")
    feed(monkeypatch, "not the password")

    assert access_gate.recovery_code_cli() == 2

    assert "No recovery code was made" in capsys.readouterr().err and not pk.has_recovery()


def test_the_command_that_removes_the_code(home, monkeypatch, capsys):
    opened = home.with_password("p0")
    code = confirmed_code(opened)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)

    assert access_gate.remove_recovery_code_cli() == 0
    assert "accepts no recovery code any more" in capsys.readouterr().out and opens_nothing(code)

    assert access_gate.remove_recovery_code_cli() == 0
    assert "has no recovery code" in capsys.readouterr().out


@pytest.mark.parametrize("flag, command", [("--new-recovery-code", "recovery_code_cli"),
                                           ("--remove-recovery-code", "remove_recovery_code_cli")])
def test_the_recovery_code_commands_run_only_past_the_gate(home, monkeypatch, flag, command):
    home.with_password("p0")
    ran = []
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: True)
    monkeypatch.setattr(access_gate, command, lambda: ran.append(command) or 0)

    monkeypatch.setattr(access_gate, "enforce", lambda ui: False)
    assert app.main([flag]) != 0 and ran == []

    monkeypatch.setattr(access_gate, "enforce", lambda ui: True)
    assert app.main([flag]) == 0 and ran == [command]


@pytest.mark.parametrize("flag", ["--new-recovery-code", "--remove-recovery-code"])
def test_recovering_a_gate_runs_on_its_own(home, monkeypatch, flag):
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: True)
    monkeypatch.setattr(access_gate, "recover_cli", lambda: pytest.fail("it ran"))

    assert app.main(["--recover-gate", flag]) == 1
