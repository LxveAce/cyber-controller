"""The conversation at the unlock prompt, with no window: what it asks for and how it ends.

Every gate here is in a scratch folder, and its stick is a folder too.
"""
from __future__ import annotations

import pytest

from src.security import gate_admin, gate_prompt
from src.security import physical_key as pk
from src.security.gate_prompt import Answer, Asks, Unlock
from tests.support.gate_home import GateHome


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


# -- what the prompt shows -------------------------------------------------------------------------

def test_a_gate_with_a_password_asks_for_it_and_for_nothing_else(home):
    home.with_password("p0")

    asks = Unlock().asks

    assert (asks.password, asks.key, asks.recovery) == (True, False, False)


def test_a_gate_with_a_key_shows_the_key_and_no_password_field(home):
    home.with_key()

    asks = Unlock().asks

    assert (asks.password, asks.key, asks.recovery) == (False, True, False)


def test_a_gate_with_a_recovery_code_has_a_field_for_it(home):
    opened = home.with_password("p0")
    gate_admin.make_recovery_code(opened)

    assert Unlock().asks.recovery is True


@pytest.mark.parametrize("policy, sentence", [
    ("both", "Enter the admin password AND insert the physical key."),
    ("either", "Enter the admin password OR insert the physical key."),
    ("password", "Enter the admin password."),
    ("key", "Insert the physical key USB."),
    ("something newer", "Authenticate to continue."),
])
def test_the_policy_is_said_in_a_sentence(monkeypatch, policy, sentence):
    monkeypatch.setattr(pk, "load_config", lambda: {"policy": policy, "password": {}, "key": {}})
    monkeypatch.setattr(pk, "has_recovery", lambda: False)

    assert Unlock().asks == Asks(policy=sentence, password=True, key=True, recovery=False)


def test_a_gate_file_that_names_no_policy_is_asked_under_the_usual_one(monkeypatch):
    monkeypatch.setattr(pk, "load_config", lambda: {"password": {}, "key": {}})
    monkeypatch.setattr(pk, "has_recovery", lambda: False)

    assert Unlock().asks.policy == gate_prompt._POLICY[pk.DEFAULT_POLICY]


@pytest.mark.parametrize("policy", ["both", "either"])
@pytest.mark.parametrize("config, sentence", [
    ({"password": {}, "key": None}, "Enter the admin password."),
    ({"password": None, "key": {}}, "Insert the physical key USB."),
])
def test_a_gate_with_one_thing_set_asks_for_that_and_not_for_what_it_never_had(
        monkeypatch, policy, config, sentence):
    monkeypatch.setattr(pk, "load_config", lambda: {"policy": policy, **config})
    monkeypatch.setattr(pk, "has_recovery", lambda: False)

    assert Unlock().asks.policy == sentence


@pytest.mark.parametrize("policy, sentence", [
    ("key", "Insert the physical key USB."), ("password", "Enter the admin password.")])
def test_a_policy_that_names_one_thing_is_said_as_it_is_whatever_the_gate_has(
        monkeypatch, policy, sentence):
    monkeypatch.setattr(pk, "load_config", lambda: {"policy": policy, "password": {}, "key": None})
    monkeypatch.setattr(pk, "has_recovery", lambda: False)

    assert Unlock().asks.policy == sentence


def test_a_new_gate_with_only_a_password_asks_for_the_password(home):
    home.with_password("p0")

    assert Unlock().asks.policy == "Enter the admin password."


def test_a_new_gate_with_only_a_key_asks_for_the_key(home):
    home.with_key()

    assert Unlock().asks.policy == "Insert the physical key USB."


def test_the_key_s_line_says_whether_it_is_in(home):
    home.with_key()
    unlock = Unlock()

    assert unlock.key_line() == ("Physical key: detected ✓", True)
    (home.stick / pk.KEY_FILENAME).unlink()
    assert unlock.key_line() == ("Physical key: not detected", False)


# -- one attempt -----------------------------------------------------------------------------------

def test_the_right_password_opens_the_gate_and_is_handed_on_for_the_vault(home):
    home.with_password("p0")

    assert Unlock().attempt("p0") == Answer(granted=True, over=True, message="", secret="p0")


def test_a_wrong_password_is_refused_with_the_reason_and_what_is_left(home):
    home.with_password("p0")

    answer = Unlock().attempt("not it")

    assert (answer.granted, answer.over, answer.secret) == (False, False, None)
    assert answer.message.startswith("Access denied: ")
    assert answer.message.endswith(". 4 attempt(s) left.")


def test_the_reason_is_the_gate_s_own(home, monkeypatch):
    home.with_password("p0")
    monkeypatch.setattr(pk, "check_access", lambda password=None: (False, "the gate's reason"))

    assert Unlock().attempt("x").message == "Access denied: the gate's reason. 4 attempt(s) left."


def test_the_fifth_wrong_answer_closes_the_prompt(home):
    home.with_password("p0")
    unlock = Unlock()

    answers = [unlock.attempt("not it") for _ in range(gate_prompt.MAX_TRIES)]

    assert [answer.over for answer in answers] == [False, False, False, False, True]
    assert [answer.message.rsplit(". ", 1)[1] for answer in answers[:4]] == [
        f"{left} attempt(s) left." for left in (4, 3, 2, 1)]
    assert answers[-1] == Answer(False, True, "Too many failed attempts — exiting.")


def test_a_right_answer_after_wrong_ones_still_opens_the_gate(home):
    home.with_password("p0")
    unlock = Unlock()
    unlock.attempt("not it")
    unlock.attempt("nor this")

    assert unlock.attempt("p0").granted is True


def test_a_key_that_is_in_opens_a_key_gate_with_nothing_typed(home):
    home.with_key()

    assert Unlock().attempt() == Answer(True, True, "", None)


def test_a_key_that_is_out_is_an_attempt_that_is_refused(home):
    home.with_key()
    (home.stick / pk.KEY_FILENAME).unlink()

    answer = Unlock().attempt()

    assert (answer.granted, answer.over) == (False, False) and "4 attempt(s) left" in answer.message


def test_nothing_typed_reaches_the_gate_as_no_password_and_not_as_an_empty_one(home, monkeypatch):
    home.with_password("p0")
    given = []
    monkeypatch.setattr(pk, "check_access",
                        lambda password=None: given.append(password) or (False, "no"))

    Unlock().attempt("", "   ")

    assert given == [None]


# -- the recovery code -----------------------------------------------------------------------------

def test_a_recovery_code_opens_the_gate_when_the_key_is_lost(home):
    opened = home.with_key()
    code = gate_admin.make_recovery_code(opened)
    (home.stick / pk.KEY_FILENAME).unlink()

    answer = Unlock().attempt("", "  " + code.lower() + " ")

    assert answer.granted is True
    assert answer.secret == code.lower(), "the code is handed on as typed, with no space round it"
    assert pk.recovery_match(answer.secret) is not None


def test_the_code_is_tried_and_not_the_password_when_both_fields_are_filled(home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)

    answer = Unlock().attempt("a password nobody remembers", code)

    assert answer.granted is True and answer.secret == code


def test_a_mistyped_code_is_named_as_one(home):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    slip = code[:-1] + ("0" if code[-1] != "0" else "1")

    answer = Unlock().attempt("", slip)

    assert (answer.granted, answer.over) == (False, False)
    assert "a character mistyped" in answer.message


# -- the duress wipe -------------------------------------------------------------------------------

def test_the_prompt_closes_without_a_word_when_an_attempt_sets_the_wipe_off(home, monkeypatch):
    from src.security import secure_store

    monkeypatch.setattr(secure_store, "_DIR", home.state / "secure")
    home.with_password("p0")
    gate_admin.set_duress_wipe(3)
    unlock = Unlock()

    answers = [unlock.attempt("not the password") for _ in range(3)]

    assert [answer.over for answer in answers] == [False, False, True]
    assert pk.config_state() == "wiped"
    assert answers[-1] == Answer(False, True, ""), "the start that follows says what happened"
