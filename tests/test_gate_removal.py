"""Removing the access gate keeps what the vault holds. The app then starts without asking and
opens the vault itself, with a secret kept in the gate file. Setting a password or making a key
puts the gate back and takes that secret away again."""
from __future__ import annotations

import json

import pytest

from src.security import access_gate, gate_admin, vault
from src.security import physical_key as pk
from tests.support.gate_home import NOTE, Died, GateHome, dies_at_write, holds_the_note


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def gate_file(home) -> dict:
    return json.loads(home.gate_file.read_text("utf-8"))


def nobody_is_there(*_prompt):
    raise AssertionError("the gate asked for someone to be there")


def start_unattended(monkeypatch):
    """A launch at which nobody types anything. The vault the session holds, or None."""
    access_gate.revoke_current_vault()
    with monkeypatch.context() as patch:
        patch.setattr("builtins.input", nobody_is_there)
        patch.setattr(access_gate.getpass, "getpass", nobody_is_there)
        assert access_gate.enforce("console") is True
    return access_gate.get_current_vault()


def start_typing(monkeypatch, typed):
    """A launch at which *typed* is given to every prompt. The vault the session holds."""
    access_gate.revoke_current_vault()
    with monkeypatch.context() as patch:
        patch.setattr("builtins.input", lambda *_prompt: "")
        patch.setattr(access_gate.getpass, "getpass", lambda _prompt="": typed)
        assert access_gate.enforce("console") is True
    return access_gate.get_current_vault()


# -- removing it ------------------------------------------------------------------------------

def test_a_removed_gate_asks_nothing_and_the_vault_still_holds_everything(home, monkeypatch):
    opened = home.with_password("p0")

    assert gate_admin.remove_gate(opened) is True

    assert pk.is_configured() is False and pk.config_state() == "unconfigured"
    assert start_unattended(monkeypatch).get("note") == NOTE
    assert vault.factors() == ["open"] and vault.staged() == []
    assert vault.open_vault({"password": b"p0"}) is None, "the old password still opens the vault"


def test_a_removed_gate_keeps_no_factor_no_code_no_threshold_and_no_count(home):
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    gate_admin.confirm_recovery_code(gate_admin.make_recovery_code(opened), opened)
    gate_admin.make_recovery_code(opened)
    pk.stage_key_verifier("CCK-PENDING1", b"n" * 32)
    pk.set_policy("either")
    pk.set_wipe_on_failures(7)
    pk.record_failed_attempt()

    gate_admin.remove_gate(opened)

    kept = gate_file(home)
    assert set(kept) == {"version", "policy", "password", "key", "open"}
    assert kept["password"] is None and kept["key"] is None and kept["policy"] == "both"
    assert len(bytes.fromhex(kept["open"])) == 32
    assert pk.lockout_status()["failed_attempts"] == 0


def test_what_a_newer_version_wrote_into_the_gate_file_is_kept_when_the_gate_is_removed(home):
    opened = home.with_password("p0")
    cfg = pk.load_config()
    cfg["a_later_setting"] = {"kept": True}
    pk.save_config(cfg)

    gate_admin.remove_gate(opened)

    assert gate_file(home)["a_later_setting"] == {"kept": True}


def test_a_gate_with_no_vault_behind_it_is_simply_removed(home, monkeypatch):
    pk.set_admin_password("p0")
    assert pk.is_configured() and not vault.exists()

    assert gate_admin.remove_gate(None) is False

    assert pk.is_configured() is False and "open" not in gate_file(home)
    assert start_unattended(monkeypatch) is None and not vault.exists()


def test_the_gate_is_not_removed_when_the_vault_cannot_be_opened(home):
    home.with_password("p0")
    before = home.everything()

    with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
        gate_admin.remove_gate(None)

    assert home.everything() == before and pk.is_configured()


def test_removing_a_gate_that_is_already_removed_changes_nothing(home, monkeypatch):
    opened = home.with_password("p0")
    gate_admin.remove_gate(opened)
    before = home.everything()

    assert gate_admin.remove_gate(start_unattended(monkeypatch)) is True

    assert home.everything() == before


# -- putting it back --------------------------------------------------------------------------

def test_a_password_set_on_a_removed_gate_protects_the_vault_again(home, monkeypatch):
    gate_admin.remove_gate(home.with_password("p0"))
    kept_open_by = bytes.fromhex(gate_file(home)["open"])

    gate_admin.change_password("p1", start_unattended(monkeypatch))

    assert pk.is_configured() and "open" not in gate_file(home)
    assert vault.factors() == ["password"]
    assert vault.open_vault({"open": kept_open_by}) is None, "the stored secret still opens it"
    assert start_typing(monkeypatch, "p1").get("note") == NOTE


def test_a_key_made_on_a_removed_gate_protects_the_vault_again(home, monkeypatch):
    gate_admin.remove_gate(home.with_password("p0"))
    kept_open_by = bytes.fromhex(gate_file(home)["open"])

    gate_admin.enroll_key(home.stick, start_unattended(monkeypatch), drives=home.drives)

    assert pk.is_configured() and "open" not in gate_file(home)
    assert vault.factors() == ["key"]
    assert vault.open_vault({"open": kept_open_by}) is None
    assert start_unattended(monkeypatch).get("note") == NOTE      # the key is in the stick


def test_the_command_that_sets_a_password_opens_a_removed_gates_vault_by_itself(
        home, monkeypatch, capsys):
    gate_admin.remove_gate(home.with_password("p0"))
    access_gate.revoke_current_vault()
    answers = iter(["p1", "p1"])
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(answers))

    assert access_gate.set_password_cli() == 0

    assert start_typing(monkeypatch, "p1").get("note") == NOTE
    assert "open" not in gate_file(home)


# -- the gate file cannot be used to walk round the gate ---------------------------------------

def test_a_vault_with_no_gate_file_still_refuses_to_start(home, capsys):
    gate_admin.remove_gate(home.with_password("p0"))
    home.gate_file.unlink()
    access_gate.revoke_current_vault()

    assert access_gate.enforce("console") is False

    assert access_gate.get_current_vault() is None
    assert "no access gate" in access_gate.why_refused()


def test_an_opening_secret_that_does_not_open_the_vault_refuses_to_start(home):
    # Someone who can write the gate file and cannot open the vault writes a gate that asks
    # for nothing.
    home.with_password("p0")
    home.gate_file.write_text(json.dumps({"open": "ab" * 32}), encoding="utf-8")
    access_gate.revoke_current_vault()

    assert access_gate.enforce("console") is False

    assert access_gate.get_current_vault() is None
    assert "does not open" in access_gate.why_refused()
    assert holds_the_note({"password": b"p0"}), "the refused start changed the vault"


@pytest.mark.parametrize("bad", ["ab", 7, None, "AB" * 32, "zz" * 32, ["ab" * 32]],
                         ids=["short", "a number", "null", "capitals", "not hex", "a list"])
def test_an_opening_secret_of_the_wrong_shape_makes_the_gate_file_corrupt(home, bad):
    home.gate_file.write_text(json.dumps({"open": bad}), encoding="utf-8")

    assert pk.config_state() == "corrupt"


def test_a_gate_file_with_a_factor_and_an_opening_secret_is_corrupt(home):
    # No version writes both. A gate that asks for something keeps no way round itself.
    home.with_password("p0")
    cfg = gate_file(home)
    cfg["open"] = "ab" * 32
    home.gate_file.write_text(json.dumps(cfg), encoding="utf-8")

    assert pk.config_state() == "corrupt"


def test_an_opening_secret_alone_never_makes_a_vault(home, monkeypatch):
    home.gate_file.write_text(json.dumps({"open": "ab" * 32}), encoding="utf-8")

    assert gate_admin.settle() is None
    assert start_unattended(monkeypatch) is None

    assert not vault.exists()


# -- a crash at every write -------------------------------------------------------------------

def protect_with_a_password(home, monkeypatch):
    gate_admin.change_password("p1", start_unattended(monkeypatch))


def protect_with_a_key(home, monkeypatch):
    gate_admin.enroll_key(home.stick, start_unattended(monkeypatch), drives=home.drives)


def remove(home, monkeypatch):
    gate_admin.remove_gate(start_typing(monkeypatch, "p0"))


SCENES = {
    # name: (the gate is removed before the change, the change)
    "the gate is removed": (False, remove),
    "a password is set on a removed gate": (True, protect_with_a_password),
    "a key is made on a removed gate": (True, protect_with_a_key),
}
MOST_WRITES = 6


@pytest.mark.parametrize("write", range(1, MOST_WRITES + 2))
@pytest.mark.parametrize("scene", SCENES)
def test_a_crash_never_leaves_an_app_that_will_not_start_or_a_vault_that_will_not_open(
        home, monkeypatch, scene, write):
    removed_first, change = SCENES[scene]
    opened = home.with_password("p0")
    if removed_first:
        gate_admin.remove_gate(opened)

    try:
        with dies_at_write(write, monkeypatch):
            change(home, monkeypatch)
    except Died:
        pass

    # Whatever the gate now asks for is one of these, and the key is in the stick.
    for _launch in range(2):
        typed = "p1" if pk.verify_admin_password("p1") else "p0"
        session = start_typing(monkeypatch, typed)
        assert session is not None and session.get("note") == NOTE
    kept_open = "open" in gate_file(home)
    assert kept_open != pk.is_configured(), "a gate that asks, and a secret that lets round it"
    assert ("open" in vault.factors()) == kept_open
    assert vault.staged() == [] and access_gate.gate_state()["change_pending"] is False


@pytest.mark.parametrize("scene", SCENES)
def test_the_crashes_above_reach_past_the_last_write_of_every_change(home, monkeypatch, scene):
    removed_first, change = SCENES[scene]
    opened = home.with_password("p0")
    if removed_first:
        gate_admin.remove_gate(opened)

    with dies_at_write(99, monkeypatch) as made:
        change(home, monkeypatch)

    assert 1 <= made[0] <= MOST_WRITES


# -- every refusal to start says why, and names the way out -------------------------------------

def test_a_gate_file_that_cannot_be_read_refuses_and_names_the_way_to_rebuild_it(home, capsys):
    home.with_password("p0")
    home.gate_file.write_text("{", encoding="utf-8")
    access_gate.revoke_current_vault()

    assert access_gate.enforce("console") is False

    why = access_gate.why_refused()
    assert "cannot be read" in why and "--recover-gate" in why and "recovery code" in why
    assert why in capsys.readouterr().err


def test_a_locked_out_gate_says_how_long_and_that_a_code_is_taken_then(home, monkeypatch):
    opened = home.with_password("p0")
    gate_admin.confirm_recovery_code(gate_admin.make_recovery_code(opened), opened)
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 2)
    monkeypatch.setattr(pk, "_now", lambda: 1_700_000_000.0)
    access_gate.revoke_current_vault()
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "not the password")

    assert access_gate.enforce("console") is False

    why = access_gate.why_refused()
    assert "too many failed attempts" in why and "Try again in 30 seconds" in why
    assert "recovery code" in why


def test_a_long_lockout_is_told_in_minutes_and_names_no_code_the_gate_does_not_have(
        home, monkeypatch):
    home.with_password("p0")
    access_gate.revoke_current_vault()
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "not the password")
    monkeypatch.setattr(pk, "lockout_status", lambda: {
        "failed_attempts": 9, "locked": True, "remaining_secs": 1790})

    assert access_gate.enforce("console") is False

    why = access_gate.why_refused()
    assert "Try again in 30 minutes" in why and "recovery code" not in why


def test_someone_who_gives_up_at_the_prompt_is_told_nothing_more(home, monkeypatch):
    home.with_password("p0")
    access_gate.revoke_current_vault()

    def leaves(_prompt=""):
        raise EOFError

    monkeypatch.setattr(access_gate.getpass, "getpass", leaves)

    assert access_gate.enforce("console") is False
    assert access_gate.why_refused() == ""


def test_a_start_that_goes_ahead_forgets_the_refusal_before_it(home, monkeypatch):
    home.with_password("p0")
    good = home.gate_file.read_bytes()
    home.gate_file.write_text("{", encoding="utf-8")
    assert access_gate.enforce("console") is False and access_gate.why_refused()

    home.gate_file.write_bytes(good)

    assert start_typing(monkeypatch, "p0").get("note") == NOTE
    assert access_gate.why_refused() == ""


# -- the commands and the state ---------------------------------------------------------------

def test_clearing_the_gate_keeps_the_data_and_says_what_protects_it_now(
        home, monkeypatch, capsys):
    opened = home.with_password("p0")
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", opened)

    assert access_gate.clear_cli() == 0

    said = capsys.readouterr().out
    assert "starts without asking" in said
    assert "nothing but the file permissions" in said and "delete" not in said.lower()
    assert start_unattended(monkeypatch).get("note") == NOTE


def test_clearing_a_gate_with_no_vault_says_only_that_the_app_starts_without_asking(
        home, capsys):
    pk.set_admin_password("p0")

    assert access_gate.clear_cli() == 0

    said = capsys.readouterr().out
    assert "starts without asking" in said and "file permissions" not in said


def test_clearing_a_damaged_gate_asks_for_what_opens_the_vault(home, monkeypatch, capsys):
    home.with_password("p0")
    access_gate.revoke_current_vault()
    home.gate_file.write_text("{", encoding="utf-8")
    before = home.everything()

    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "not the password")
    assert access_gate.clear_cli() == 2
    assert home.everything() == before
    assert "--recover-gate" in capsys.readouterr().err

    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")
    assert access_gate.clear_cli() == 0
    assert pk.config_state() == "unconfigured"
    assert start_unattended(monkeypatch).get("note") == NOTE


def test_the_state_of_a_removed_gate_says_the_vault_is_kept_open(home, capsys):
    gate_admin.remove_gate(home.with_password("p0"))

    state = access_gate.gate_state()
    assert state["state"] == "unconfigured" and state["vault_kept_open"] is True
    assert gate_file(home)["open"] not in json.dumps(state) + access_gate.state_line()
    assert "file permissions" in access_gate.state_line()

    access_gate.status_cli()
    assert "file permissions" in capsys.readouterr().out


def test_the_state_of_a_gate_that_asks_does_not_say_the_vault_is_kept_open(home):
    home.with_password("p0")

    assert access_gate.gate_state()["vault_kept_open"] is False
    assert "file permissions" not in access_gate.state_line()


def test_recovery_says_when_only_the_lost_gate_file_could_open_the_vault(
        home, monkeypatch, capsys):
    gate_admin.remove_gate(home.with_password("p0"))
    home.gate_file.unlink()
    monkeypatch.setattr(access_gate.getpass, "getpass", nobody_is_there)

    assert access_gate.recover_cli() == 2

    assert "nothing else opens it" in capsys.readouterr().err


def test_recovery_reads_the_opening_secret_out_of_a_damaged_gate_file(
        home, monkeypatch, capsys):
    gate_admin.remove_gate(home.with_password("p0"))
    damaged = gate_file(home)
    damaged["policy"] = 3
    home.gate_file.write_text(json.dumps(damaged), encoding="utf-8")
    assert pk.config_state() == "corrupt"
    monkeypatch.setattr(access_gate.getpass, "getpass", nobody_is_there)

    assert access_gate.recover_cli() == 0

    assert "could still be read" in capsys.readouterr().out
    assert pk.config_state() == "unconfigured"
    assert start_unattended(monkeypatch).get("note") == NOTE


LEFT_IN_THE_FILE = {
    "another vault's secret": lambda right: json.dumps({"policy": 3, "open": "ab" * 32}),
    "no secret": lambda right: '{"policy": 3}',
    "not JSON": lambda right: "{",
    "a list": lambda right: '["open"]',
    "the right secret in a file too large to be a gate file":
        lambda right: '{"policy": 3, "open": "%s"' % right + " " * 70_000 + "}",
}


@pytest.mark.parametrize("left", LEFT_IN_THE_FILE)
def test_recovery_takes_from_a_damaged_gate_file_only_a_secret_that_opens_the_vault(
        home, monkeypatch, capsys, left):
    gate_admin.remove_gate(home.with_password("p0"))
    home.gate_file.write_text(LEFT_IN_THE_FILE[left](gate_file(home)["open"]), encoding="utf-8")
    before = home.everything()
    monkeypatch.setattr(access_gate.getpass, "getpass", nobody_is_there)

    assert access_gate.recover_cli() == 2

    assert "nothing else opens it" in capsys.readouterr().err
    assert home.everything() == before
