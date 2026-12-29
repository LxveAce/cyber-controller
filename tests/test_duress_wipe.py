"""The duress wipe: after the number of wrong secrets in a row that the owner chose, the app
destroys its keys, stays shut, and says what happened. Every wipe here runs on a scratch folder."""
from __future__ import annotations

import json
import os

import pytest

from src.config import settings
from src.core.uploads import keys
from src.security import (
    access_gate,
    audit_trail,
    duress_wipe,
    gate_admin,
    recovery_code,
    vault,
)
from src.security import physical_key as pk
from tests.support.gate_home import NOTE, Died, GateHome, holds_the_note

WRONG = "not the password"


@pytest.fixture
def home(tmp_path, monkeypatch):
    made = GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setenv("CC_DATA_DIR", str(made.state))
    return made


def counts(home) -> tuple[int, int]:
    """``(failed attempts, failures toward the wipe)`` as the gate file holds them."""
    cfg = json.loads(home.gate_file.read_text("utf-8"))
    return cfg.get("failed_attempts", 0), cfg.get("wipe_failures", 0)


def container(home, *names: str) -> list:
    """Files in the secure container, as the store would have written them."""
    made = []
    for name in names:
        file = home.state / "secure" / "macros" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"ciphertext " + name.encode())
        made.append(file)
    return made


def armed(home, after: int = 3):
    """A gate with a password, a vault that holds NOTE, a container, and the wipe armed."""
    opened = home.with_password("p0")
    container(home, "a.enc", "b.enc")
    gate_admin.set_duress_wipe(after)
    home.logged_at_setup = audit_trail.app_trail().length
    return opened


def fail(home, times: int, typed=WRONG) -> list[tuple[bool, str]]:
    return [pk.check_access(password=typed, drives=home.drives) for _ in range(times)]


def start(monkeypatch, typed=None) -> bool:
    def answer(*_prompt):
        if typed is None:
            raise AssertionError("the gate asked for someone to be there")
        return typed

    access_gate.revoke_current_vault()
    with monkeypatch.context() as patch:
        patch.setattr("builtins.input", answer)
        patch.setattr(access_gate.getpass, "getpass", answer)
        return access_gate.enforce("console")


def typing(monkeypatch, *answers):
    waiting = iter(answers)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(waiting))
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(waiting))


def test_at_the_threshold_the_keys_are_destroyed_and_a_marker_is_left(home):
    armed(home)

    answers = fail(home, 3)

    assert [granted for granted, _why in answers] == [False, False, False]
    assert "wipe triggered" in answers[-1][1] and "wipe" not in answers[1][1]
    assert not home.header.exists() and not (home.state / "vault.enc").exists()
    assert not (home.state / "secure").exists()
    assert pk.config_state() == "wiped" and duress_wipe.left() == []
    marker = json.loads(home.gate_file.read_text("utf-8"))
    assert set(marker) == {"version", "wiped"} and set(marker["wiped"]) == {"at", "after_failures"}
    assert marker["wiped"]["after_failures"] == 3 and pk.wiped() == marker["wiped"]


def test_a_start_after_a_wipe_is_refused_and_says_what_happened(home, monkeypatch, capsys):
    armed(home)
    fail(home, 3)

    assert start(monkeypatch) is False, "the wipe opened the app"

    why = access_gate.why_refused()
    assert "destroyed its keys after 3 failed unlocks" in why
    assert "Nothing that was protected can be recovered" in why and "--reset-after-wipe" in why
    assert "--recover-gate" not in why, "there is no vault left to recover"
    assert why in capsys.readouterr().err


def test_the_gate_takes_no_answer_after_a_wipe_and_counts_nothing(home):
    armed(home)
    fail(home, 3)
    before = home.gate_file.read_bytes()

    for typed in ("p0", WRONG, None):
        granted, why = pk.check_access(password=typed, drives=home.drives)
        assert granted is False and "wiped" in why

    assert access_gate.prove("p0")[0] is False
    assert home.gate_file.read_bytes() == before


def test_the_old_settings_are_overwritten_and_not_only_replaced(home, monkeypatch):
    armed(home)
    verifier = json.loads(home.gate_file.read_text("utf-8"))["password"]["hash"]
    overwritten = []
    real = pk._secure_delete

    def spy(path):
        overwritten.append((path.name, verifier in path.read_text("utf-8", "replace")))
        return real(path)

    monkeypatch.setattr(pk, "_secure_delete", spy)

    fail(home, 3)

    assert ("access_gate.json.wiping", True) in overwritten, "the verifiers were only replaced"
    assert sorted(file.name for file in home.state.iterdir() if file.suffix != ".lock") == [
        "access_gate.json"]


def test_where_the_old_settings_cannot_get_a_second_name_the_wipe_says_it_is_not_complete(
        home, monkeypatch):
    armed(home)

    def no_links(*_names):
        raise OSError("this file system has no hard links")

    monkeypatch.setattr(os, "link", no_links)

    answers = fail(home, 3)

    assert "wipe triggered" not in answers[-1][1], "a wipe that was not complete was announced"
    assert pk.config_state() == "wiped" and not home.header.exists()


def test_a_wipe_that_could_not_destroy_something_still_leaves_the_marker(home, monkeypatch):
    armed(home)
    real = pk._secure_delete
    monkeypatch.setattr(pk, "_secure_delete",
                        lambda path: False if path.name == "vault.enc" else real(path))

    answers = fail(home, 3)

    assert "wipe triggered" not in answers[-1][1]
    assert pk.config_state() == "wiped" and duress_wipe.left() == [home.state / "vault.enc"]


@pytest.mark.parametrize("deletion", range(1, 6))
def test_a_wipe_cut_off_before_any_of_its_deletions_leaves_an_app_that_stays_shut(
        home, monkeypatch, deletion):
    # The marker is written first: the old settings, the vault's two files and the container's
    # two files are five deletions after it.
    armed(home)
    made, real = [0], pk._secure_delete

    def dies(path):
        made[0] += 1
        if made[0] == deletion:
            raise Died(f"before deletion {deletion}")
        return real(path)

    monkeypatch.setattr(pk, "_secure_delete", dies)

    with pytest.raises(Died):
        fail(home, 3)

    monkeypatch.setattr(pk, "_secure_delete", real)
    assert pk.config_state() == "wiped"
    assert start(monkeypatch) is False and "--reset-after-wipe" in access_gate.why_refused()
    assert len(duress_wipe.left()) == 6 - deletion


def test_a_wipe_cut_off_before_its_marker_has_destroyed_nothing(home, monkeypatch):
    armed(home)

    def dies(*_args, **_kwargs):
        raise Died("before the marker")

    monkeypatch.setattr(pk, "mark_wiped", dies)

    with pytest.raises(Died):
        fail(home, 3)

    assert pk.config_state() == "configured" and holds_the_note({"password": b"p0"})
    assert len(list((home.state / "secure" / "macros").iterdir())) == 2


def cut_short(home, monkeypatch):
    """A wipe that got as far as the marker and the old settings, and was cut off there."""
    armed(home)
    made, real = [0], pk._secure_delete

    def dies(path):
        made[0] += 1
        if made[0] == 2:
            raise Died("after the old settings")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(pk, "_secure_delete", dies)
        with pytest.raises(Died):
            fail(home, 3)
    home.logged_at_setup = audit_trail.app_trail().length


def test_a_start_after_a_wipe_that_was_cut_short_says_what_is_left_and_both_ways_on(
        home, monkeypatch):
    cut_short(home, monkeypatch)

    assert start(monkeypatch) is False

    why = access_gate.why_refused()
    assert "did not finish" in why and "4 protected files are still there" in why
    assert "--reset-after-wipe destroys them" in why and "--recover-gate" in why
    assert "Nothing that was protected can be recovered" not in why
    assert holds_the_note({"password": b"p0"}), "a start destroyed something"


def test_the_owner_puts_a_gate_back_on_what_a_cut_short_wipe_left(home, monkeypatch, capsys):
    cut_short(home, monkeypatch)
    typing(monkeypatch, "p0")

    assert access_gate.recover_cli() == 0

    assert pk.config_state() == "configured" and pk.wiped() is None
    assert start(monkeypatch, "p0") is True and access_gate.get_current_vault().get("note") == NOTE
    assert pk.load_config().get("wipe_on_failures", 0) == 0, "the rebuilt gate came back armed"
    capsys.readouterr()


def test_a_wrong_password_puts_no_gate_back(home, monkeypatch, capsys):
    cut_short(home, monkeypatch)
    typing(monkeypatch, WRONG)

    assert access_gate.recover_cli() == 2
    assert pk.config_state() == "wiped"
    capsys.readouterr()


def test_the_reset_after_a_complete_wipe_asks_nothing_and_the_app_starts_fresh(
        home, monkeypatch, capsys):
    armed(home)
    fail(home, 3)

    assert access_gate.reset_after_wipe_cli() == 0

    assert not home.gate_file.exists() and pk.config_state() == "absent"
    assert start(monkeypatch) is True and access_gate.get_current_vault() is None
    assert "starts fresh" in capsys.readouterr().out


def test_the_reset_names_what_is_left_and_destroys_it_only_when_told(home, monkeypatch, capsys):
    cut_short(home, monkeypatch)

    typing(monkeypatch, "yes")
    assert access_gate.reset_after_wipe_cli() == 2
    assert pk.config_state() == "wiped" and len(duress_wipe.left()) == 4
    said = capsys.readouterr()
    assert "4 protected files are still there" in said.out and "Nothing was changed" in said.err

    typing(monkeypatch, "RESET")
    assert access_gate.reset_after_wipe_cli() == 0
    assert duress_wipe.left() == [] and not home.gate_file.exists()
    assert not home.header.exists() and not (home.state / "secure").exists()


def test_a_reset_that_cannot_destroy_what_is_left_keeps_the_marker(home, monkeypatch, capsys):
    cut_short(home, monkeypatch)
    monkeypatch.setattr(pk, "_secure_delete", lambda path: False)
    typing(monkeypatch, "RESET")

    assert access_gate.reset_after_wipe_cli() == 1

    assert pk.config_state() == "wiped", "the app would start with protected files still there"
    assert "could not be destroyed" in capsys.readouterr().err


def test_reset_keeps_wipe_mark_when_container_cannot_be_listed_or_removed(home, monkeypatch):
    home.with_password("p0")
    ciphertext = container(home, "private.enc")[0]
    pk.mark_wiped()
    monkeypatch.setattr(pk, "_files_under", lambda _folder: [])
    monkeypatch.setattr(duress_wipe.shutil, "rmtree", lambda *_args, **_kwargs: None)

    assert duress_wipe.reset() == [home.state / "secure"]
    assert ciphertext.exists()
    assert pk.config_state() == "wiped"


def test_unreadable_container_folder_is_named_in_reset_refusal(home, monkeypatch, capsys):
    home.with_password("p0")
    ciphertext = container(home, "private.enc")[0]
    pk.mark_wiped()
    original_scandir = pk.os.scandir
    unreadable = ciphertext.parent

    def scandir(folder):
        if str(folder) == str(unreadable):
            raise PermissionError("cannot list container")
        return original_scandir(folder)

    monkeypatch.setattr(pk.os, "scandir", scandir)
    monkeypatch.setattr(duress_wipe.shutil, "rmtree", lambda *_args, **_kwargs: None)
    typing(monkeypatch, "RESET")

    assert access_gate.reset_after_wipe_cli() == 1
    said = capsys.readouterr()
    assert str(unreadable) in said.out and str(unreadable) in said.err
    assert pk.config_state() == "wiped"
    assert start(monkeypatch) is False


def test_inaccessible_container_keeps_the_wipe_mark(home, monkeypatch):
    home.with_password("p0")
    ciphertext = container(home, "private.enc")[0]
    folder = home.state / "secure"
    pk.mark_wiped()
    original_lstat = os.lstat

    def inaccessible(path, *args, **kwargs):
        if str(path) == str(folder):
            raise PermissionError("cannot inspect container")
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", inaccessible)
    monkeypatch.setattr(duress_wipe.shutil, "rmtree", lambda *_args, **_kwargs: None)

    assert duress_wipe.reset() == [folder]
    assert ciphertext.exists()
    assert pk.config_state() == "wiped"


def test_container_removal_cannot_claim_unknown_path_is_gone(home, monkeypatch):
    folder = home.state / "secure"
    folder.mkdir()
    original_lstat = os.lstat

    def inaccessible(path, *args, **kwargs):
        if str(path) == str(folder):
            raise PermissionError("cannot inspect container")
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", inaccessible)
    monkeypatch.setattr(duress_wipe.shutil, "rmtree", lambda *_args, **_kwargs: None)

    assert duress_wipe._remove_container() is False


def test_empty_container_removal_has_no_false_file_failure(home, caplog):
    home.with_password("p0")
    (home.state / "secure").mkdir(parents=True)
    pk.mark_wiped()

    assert duress_wipe.reset() == []
    assert "FAILED to destroy" not in caplog.text


@pytest.mark.parametrize("state", ["no gate", "a gate"])
def test_a_copy_that_was_not_wiped_is_not_reset(home, state, capsys):
    if state == "a gate":
        armed(home)
    before = home.everything()

    assert access_gate.reset_after_wipe_cli() == 2

    assert home.everything() == before
    assert "was not wiped" in capsys.readouterr().err


def test_a_backup_put_back_over_a_wiped_copy_is_a_gate_again(home, monkeypatch):
    armed(home)
    backup = home.everything()
    fail(home, 3)

    for name, content in backup.items():
        (home.state / name).write_bytes(content)

    assert pk.config_state() == "configured"
    assert start(monkeypatch, "p0") is True and access_gate.get_current_vault().get("note") == NOTE


def both(home):
    """A gate that asks for the password and the key, with the wipe armed far away."""
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    gate_admin.confirm_recovery_code(gate_admin.make_recovery_code(opened), opened)
    gate_admin.set_duress_wipe(50)
    return opened


def another_gates_key(home) -> None:
    kid, secret = pk.new_key()
    pk.stage_key_file(home.stick, kid, secret)
    pk.commit_key_file(home.stick)


def mistyped(code: str) -> str:
    last = "2" if code[-1] != "2" else "3"
    slip = code[:-1] + last
    assert recovery_code.looks_like_one(slip) and recovery_code.secret(slip) is None
    return slip


@pytest.mark.parametrize("what, toward_the_wipe", [
    ("a wrong password", 1),
    ("the right password with the stick not in", 0),
    ("the right password with another gate's key on the stick", 1),
    ("a well-formed recovery code that is not the gate's", 1),
    ("a recovery code with a typing slip", 0),
    ("nothing typed and no stick in", 0),
])
def test_only_a_wrong_secret_counts_toward_the_wipe(home, what, toward_the_wipe):
    both(home)
    code = gate_admin.make_recovery_code(vault.open_vault({"password": b"p0"}))
    typed, drives = {
        "a wrong password": (WRONG, home.drives),
        "the right password with the stick not in": ("p0", []),
        "the right password with another gate's key on the stick": ("p0", home.drives),
        "a well-formed recovery code that is not the gate's": (recovery_code.new_code(), []),
        "a recovery code with a typing slip": (mistyped(code), []),
        "nothing typed and no stick in": (None, []),
    }[what]
    if "another gate" in what:
        another_gates_key(home)

    granted, _why = pk.check_access(password=typed, drives=drives)

    assert granted is False
    assert counts(home) == (1, toward_the_wipe), "the cooldown counts every failure"


def test_an_owner_who_forgot_the_stick_cannot_wipe_their_own_data(home):
    both(home)
    gate_admin.set_duress_wipe(3)

    for _ in range(6):
        assert pk.check_access(password="p0", drives=[])[0] is False

    assert pk.config_state() == "configured" and holds_the_note({"password": b"p0"})
    assert counts(home) == (6, 0)


@pytest.mark.parametrize("threshold", [1, 2])
def test_a_threshold_below_three_is_refused_with_the_reason(home, threshold):
    home.with_password("p0")

    with pytest.raises(ValueError, match="3 or more"):
        gate_admin.set_duress_wipe(threshold)

    assert pk.load_config().get("wipe_on_failures", 0) == 0


@pytest.mark.parametrize("threshold", [0, 3, 100])
def test_off_three_and_a_hundred_are_taken(home, threshold):
    home.with_password("p0")

    gate_admin.set_duress_wipe(threshold)

    assert pk.wipe_threshold() == threshold


@pytest.mark.parametrize("stored", [1, 2])
def test_a_threshold_below_three_that_an_older_version_stored_is_read_as_three(home, stored):
    armed(home)
    cfg = json.loads(home.gate_file.read_text("utf-8"))
    cfg["wipe_on_failures"] = stored
    home.gate_file.write_text(json.dumps(cfg), encoding="utf-8")

    assert pk.wipe_threshold() == 3 and access_gate.gate_state()["duress_threshold"] == 3
    fail(home, 2)
    assert pk.config_state() == "configured", "one slip or two destroyed everything"
    fail(home, 1)
    assert pk.config_state() == "wiped"


def test_the_wipe_destroys_exactly_what_its_list_names(home):
    armed(home)
    plain = [home.state / "macros" / "plain.json", home.state / "settings.json",
             home.state / "web_auth.json", home.root / "audit-trail.jsonl"]
    for file in plain[:3]:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("kept", encoding="utf-8")
    named = [file for item in duress_wipe.WIPED for file in item.files()]
    assert len(named) == 5 and all(file.exists() for file in named)

    fail(home, 3)

    assert [file for file in named if file.exists()] == [home.gate_file], "only the marker stays"
    assert all(file.exists() for file in plain), "something outside the list was destroyed"


KEY = "marker-key-J7zP"


def keys_everywhere(home) -> dict:
    """An upload key in every place one can lie: the vault, the settings, and the copies of the
    settings that a failed write and a damaged file leave."""
    opened = armed(home)
    opened.set(keys.ENTRY, {"wdgwars": KEY})
    settings.patch_settings({"serial": {"default_baud": 9600},
                             "uploads": {"wigle_token": KEY, "wardrift_key": KEY,
                                         "auto_upload": True}})
    main = home.state / "settings.json"
    places = {"settings": main, "failed write": home.state / "settings.json.tmp",
              "damaged": home.state / "settings.unreadable-20270101_000000.json",
              "damaged, no key": home.state / "settings.unreadable-20270101_000001.json"}
    places["failed write"].write_bytes(main.read_bytes())
    places["damaged"].write_bytes(main.read_bytes()[:-3])
    places["damaged, no key"].write_text('{"serial": {"default_baud": 96', encoding="utf-8")
    places["earlier wipe"] = home.state / "settings.json.wiping"
    places["earlier wipe"].write_bytes(main.read_bytes())
    return places


def holding_a_key(home) -> list:
    return [file for file in home.root.rglob("*")
            if file.is_file() and KEY.encode() in file.read_bytes()]


def test_the_wipe_takes_the_upload_keys_wherever_they_lie_and_keeps_the_settings(
        home, monkeypatch):
    places = keys_everywhere(home)
    held = {file.name: file.stat().st_ino for file in holding_a_key(home)}
    assert len(held) == 4
    destroyed, real = set(), pk._secure_delete

    def destroys(file):
        if file.exists() and KEY.encode() in file.read_bytes():
            destroyed.add(file.stat().st_ino)
        return real(file)

    monkeypatch.setattr(pk, "_secure_delete", destroys)

    fail(home, 3)

    assert holding_a_key(home) == [] and duress_wipe.left() == []
    assert destroyed == set(held.values()), "a file with a key was replaced and not overwritten"
    saved = json.loads(places["settings"].read_text("utf-8"))
    assert saved["serial"]["default_baud"] == 9600 and saved["uploads"] == {"auto_upload": True}
    assert not places["damaged"].exists() and places["damaged, no key"].exists()
    settings.patch_settings({"serial": {"default_baud": 115200}})
    assert holding_a_key(home) == [] and keys.key("wigle") == ""


def test_settings_that_cannot_be_rewritten_go_whole(home, monkeypatch):
    places = keys_everywhere(home)

    def refuses(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(settings, "_save_settings_unlocked", refuses)

    fail(home, 3)

    assert holding_a_key(home) == [] and duress_wipe.left() == []
    assert not places["settings"].exists()


def test_a_key_that_stays_is_said_and_the_reset_takes_it(home, monkeypatch):
    places = keys_everywhere(home)
    rewrite, real = settings._save_settings_unlocked, pk._secure_delete

    def refuses(*_args):
        raise OSError("held open")

    monkeypatch.setattr(settings, "_save_settings_unlocked", refuses)
    monkeypatch.setattr(pk, "_secure_delete", lambda file: file.name != "settings.json.wiping"
                        and real(file))
    fail(home, 3)

    assert duress_wipe.left() == [home.state / "settings.json.wiping"]
    assert not (home.state / "vault.enc").exists(), "a held file saved the vault"
    assert "did not finish" in access_gate.after_a_wipe()

    monkeypatch.setattr(settings, "_save_settings_unlocked", rewrite)
    monkeypatch.setattr(pk, "_secure_delete", real)
    assert duress_wipe.reset() == [] and holding_a_key(home) == []
    assert json.loads(places["settings"].read_text("utf-8"))["serial"]["default_baud"] == 9600


def test_a_leftover_that_cannot_be_destroyed_is_not_written_over(home, monkeypatch):
    places = keys_everywhere(home)
    held, real = places["failed write"].stat().st_ino, pk._secure_delete
    monkeypatch.setattr(pk, "_secure_delete", lambda file: file.name != "settings.json.tmp"
                        and real(file))

    fail(home, 3)

    assert duress_wipe.left() == [places["failed write"]] == holding_a_key(home)
    assert places["failed write"].stat().st_ino == held


@pytest.mark.parametrize("fault", ["the folder cannot be listed", "a file cannot be looked at"])
def test_a_wipe_that_could_not_look_is_not_complete(home, monkeypatch, fault):
    places = keys_everywhere(home)
    state, damaged = str(home.state), str(places["damaged"])
    listing, stat, scan = os.listdir, os.stat, os.scandir

    def refuses(real, wanted):
        def call(path=".", *args, **kwargs):
            if os.fspath(path) == wanted:
                raise PermissionError("held")
            return real(path, *args, **kwargs)
        return call

    with monkeypatch.context() as patch:
        if fault.startswith("the folder"):
            patch.setattr(os, "listdir", refuses(listing, state))
            patch.setattr(os, "scandir", refuses(scan, state))
        else:
            patch.setattr(os, "stat", refuses(stat, damaged))
            patch.setattr(pk, "_secure_delete", lambda file, real=pk._secure_delete:
                          str(file) != damaged and real(file))
        fail(home, 3)
        assert duress_wipe.left() != []
        assert "did not finish" in access_gate.after_a_wipe()
    assert not (home.state / "vault.enc").exists() and not (home.state / "secure").exists()

    assert duress_wipe.reset() == [] and holding_a_key(home) == []


def test_a_folder_named_like_the_settings_does_not_hold_up_a_wipe(home):
    armed(home)
    (home.state / "settings.old").mkdir()

    fail(home, 3)

    assert duress_wipe.left() == []


def test_a_wipe_cut_off_between_the_two_settings_files_loses_neither(home, monkeypatch):
    places = keys_everywhere(home)

    def dies(*_args):
        raise Died("before the new copy")

    with monkeypatch.context() as patch:
        patch.setattr(settings, "_save_settings_unlocked", dies)
        with pytest.raises(Died):
            fail(home, 3)
    assert not places["settings"].exists()
    assert home.state / "settings.json.wiping" in duress_wipe.left()

    assert duress_wipe.reset() == [] and holding_a_key(home) == []
    assert json.loads(places["settings"].read_text("utf-8"))["serial"]["default_baud"] == 9600


def test_both_lists_say_in_words_what_goes_and_what_stays():
    goes = " ".join(item.words for item in duress_wipe.WIPED)
    stays = " ".join(item.words for item in duress_wipe.KEPT)

    assert len(duress_wipe.WIPED) == 4 and len(duress_wipe.KEPT) >= 6
    for word in ("vault", "access gate", "encrypted macros", "wigle", "wdg wars", "wardrift"):
        assert word in goes.lower()
    for word in ("activity log", "captures", "settings", "scans", "macros that are not encrypted",
                 "firmware profiles"):
        assert word in stays.lower()
    assert all(item.words[0].isupper() and item.words.endswith(".")
               for item in (*duress_wipe.WIPED, *duress_wipe.KEPT))


def test_the_wipe_the_refused_start_and_the_reset_are_recorded(home, monkeypatch, capsys):
    armed(home)

    fail(home, 3)
    start(monkeypatch)
    access_gate.reset_after_wipe_cli()

    recorded = home.recorded()
    assert [action for action, _details in recorded] == [
        "access_gate_attempt_failed", "access_gate_attempt_failed", "access_gate_wiped",
        "access_gate_refused", "access_gate_reset_after_wipe"]
    assert recorded[2][1] == {"after_failures": 3, "complete": True}
    assert recorded[3][1] == {"why": "wiped"}
    assert recorded[4][1] == {"destroyed": 0}
    capsys.readouterr()


@pytest.mark.parametrize("change", [
    lambda home: gate_admin.change_password("p1", None),
    lambda home: gate_admin.enroll_key(home.stick, None, drives=home.drives),
    lambda home: gate_admin.remove_gate(None),
    lambda home: gate_admin.set_policy("password"),
    lambda home: gate_admin.set_duress_wipe(5),
], ids=["a password", "a key", "removal", "the policy", "the threshold"])
def test_no_change_of_the_gate_is_made_on_a_wiped_copy(home, change):
    armed(home)
    fail(home, 3)
    before = home.gate_file.read_bytes()

    with pytest.raises(gate_admin.Refused, match="--reset-after-wipe"):
        change(home)

    assert home.gate_file.read_bytes() == before


def test_the_prompt_stops_asking_once_the_wipe_has_run_and_the_start_says_why(
        home, monkeypatch, capsys):
    armed(home)
    asked = []

    def wrong(prompt=""):
        asked.append(prompt)
        return WRONG

    access_gate.revoke_current_vault()
    monkeypatch.setattr(access_gate.getpass, "getpass", wrong)

    assert access_gate.enforce("console") is False

    assert len(asked) == 3, "it went on asking with nothing left to check an answer against"
    assert "destroyed its keys after 3 failed unlocks" in access_gate.why_refused()
    assert [action for action, _details in home.recorded()] == [
        "access_gate_attempt_failed", "access_gate_attempt_failed", "access_gate_wiped",
        "access_gate_refused"]
    assert home.recorded()[-1][1] == {"why": "wiped"}
    capsys.readouterr()


@pytest.mark.parametrize("damage", [
    lambda mark: {**mark, "password": None},
    lambda mark: {**mark, "open": "00" * 32},
    lambda mark: {**mark, "wiped": {**mark["wiped"], "by": "someone"}},
    lambda mark: {**mark, "wiped": {"at": mark["wiped"]["at"]}},
    lambda mark: {**mark, "wiped": {"at": -1, "after_failures": 3}},
    lambda mark: {**mark, "wiped": {"at": "yesterday", "after_failures": 3}},
    lambda mark: {**mark, "wiped": {"at": 1.0, "after_failures": 3.5}},
    lambda mark: {**mark, "wiped": True},
], ids=["a factor beside it", "a way round beside it", "a field of its own too many",
        "no count", "a time before time", "a time in words", "a count that is a fraction",
        "no mark at all"])
def test_a_mark_that_is_not_what_the_wipe_writes_is_a_gate_file_that_cannot_be_read(home, damage):
    armed(home)
    fail(home, 3)
    mark = json.loads(home.gate_file.read_text("utf-8"))

    home.gate_file.write_text(json.dumps(damage(mark)), encoding="utf-8")

    assert pk.config_state() == "corrupt" and pk.wiped() is None
    assert pk.check_access(password="p0", drives=[])[0] is False, "a damaged mark opened the app"


def test_a_failure_counted_from_elsewhere_leaves_the_mark_alone(home):
    armed(home)
    fail(home, 3)
    before = home.gate_file.read_bytes()

    status = pk.record_failed_attempt(allow_wipe=False)

    assert status["wipe_triggered"] is False and home.gate_file.read_bytes() == before


def test_the_state_says_a_copy_was_wiped_and_what_is_left(home, monkeypatch):
    cut_short(home, monkeypatch)

    state = access_gate.gate_state()

    assert state["state"] == "wiped" and state["wiped_after"] == 3 and state["left_after_wipe"] == 4
    assert state["wiped_at"] == pk.wiped()["at"] and state["has_password"] is False
    assert "WIPED" in access_gate.state_line()


def test_a_second_name_left_by_a_wipe_that_was_cut_off_before_its_mark_is_still_overwritten(home):
    # The second name is made before the mark is written. A crash between the two leaves both.
    armed(home)
    second = home.gate_file.with_name(home.gate_file.name + ".wiping")
    os.link(home.gate_file, second)

    answers = fail(home, 3)

    assert "wipe triggered" in answers[-1][1], "the old settings were left under their second name"
    assert not second.exists() and duress_wipe.left() == []


def test_a_container_folder_that_cannot_be_removed_makes_the_wipe_incomplete(home, monkeypatch):
    armed(home)
    monkeypatch.setattr(duress_wipe.shutil, "rmtree", lambda *_args, **_kwargs: None)

    answers = fail(home, 3)

    assert "wipe triggered" not in answers[-1][1] and (home.state / "secure").exists()


def test_a_wipe_with_no_gate_file_at_all_is_complete_when_the_rest_is_gone(home):
    opened = home.with_password("p0")
    opened.set("note", NOTE)
    container(home, "a.enc")
    home.gate_file.unlink()

    assert pk.trigger_duress_wipe() is True

    assert pk.config_state() == "wiped" and duress_wipe.left() == []


def test_the_reset_destroys_nothing_on_a_copy_that_was_not_wiped(home):
    armed(home)
    before = home.everything()

    with pytest.raises(ValueError, match="was not wiped"):
        duress_wipe.reset()
    with pytest.raises(ValueError, match="was not wiped"):
        access_gate.start_fresh()

    assert home.everything() == before and holds_the_note({"password": b"p0"})
    assert len(list((home.state / "secure" / "macros").iterdir())) == 2


def test_a_gate_put_back_takes_the_settings_from_before_the_wipe_away(home, monkeypatch, capsys):
    # Cut off before the first deletion: the old settings are still there under their second name.
    armed(home)

    def dies(path):
        raise Died("before the first deletion")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "_secure_delete", dies)
        with pytest.raises(Died):
            fail(home, 3)
    second = home.gate_file.with_name(home.gate_file.name + ".wiping")
    assert second.exists() and pk.config_state() == "wiped"
    typing(monkeypatch, "p0")

    assert access_gate.recover_cli() == 0

    assert not second.exists(), "the verifiers from before the wipe were left beside the new gate"
    assert pk.config_state() == "configured"
    capsys.readouterr()


def test_taking_the_mark_away_leaves_a_gate_file_that_is_no_mark(home):
    # A backup can be put back between the reset's look at the mark and its last step.
    armed(home)
    before = home.gate_file.read_bytes()

    pk.clear_wiped()

    assert home.gate_file.read_bytes() == before and pk.config_state() == "configured"


def test_recovery_on_a_wiped_copy_with_no_vault_says_that_it_was_wiped(home, capsys):
    armed(home)
    fail(home, 3)

    assert access_gate.recover_cli() == 2

    said = capsys.readouterr().err
    assert "This copy was wiped" in said and "--reset-after-wipe starts it fresh" in said
    assert "There is no access gate" not in said and pk.config_state() == "wiped"
