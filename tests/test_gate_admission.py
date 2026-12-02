"""The gate reads only files it can account for.

A gate file, a key file or a vault header that parses as JSON and is not what this app writes is
corrupt: the gate stays closed, nothing raises, nothing is rewritten, and every surface says the
same thing about it. What 2.0.1 wrote is read unchanged.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from src.security import access_gate, vault
from src.security import physical_key as pk

GOLDEN = Path(__file__).resolve().parent / "golden" / "storage_2_0_1"
SALT, HASH = "b18dee9f7bb54245d95a9f6cf37ceffa", "b5" * 32
GOOD = {"salt": SALT, "hash": HASH, "n": 32768, "r": 8, "p": 1}
GOOD_KEY = {**GOOD, "key_id": "CCK-GOLDEN01"}
GOLDEN_PASSWORD = "correct horse battery staple"   # tests/golden/storage_2_0_1/make_fixture.py


def verifier(**changes) -> dict:
    made = {**GOOD, **changes}
    return {name: value for name, value in made.items() if value is not ...}


def key(**changes) -> dict:
    made = {**GOOD_KEY, **changes}
    return {name: value for name, value in made.items() if value is not ...}


BAD_CONFIGS = {
    "a list": [],
    "null": None,
    "a number": 123,
    "a string": "gate",
    "version 2": {"version": 2},
    "version as text": {"version": "1"},
    "version true": {"version": True},
    "an unknown policy": {"policy": "nope"},
    "a policy that is a number": {"policy": 3},
    "a policy that is null": {"policy": None},
    "a password that is text": {"password": "hunter2"},
    "a password that is a list": {"password": [SALT, HASH]},
    "a salt that is a number": {"password": verifier(salt=5)},
    "a salt in capitals": {"password": verifier(salt=SALT.upper())},
    "a salt that is short": {"password": verifier(salt="ab")},
    "a salt that is not hex": {"password": verifier(salt="zz" * 16)},
    "a hash that is short": {"password": verifier(hash="b5" * 31)},
    "no hash": {"password": verifier(hash=...)},
    "no salt": {"password": verifier(salt=...)},
    "an unknown field in a verifier": {"password": verifier(extra="x")},
    "a key id on a password": {"password": key()},
    "n as text": {"password": verifier(n="32768")},
    "n of another cost": {"password": verifier(n=16384)},
    "n true": {"password": verifier(n=True)},
    "r of another cost": {"password": verifier(r=1)},
    "a key with no id": {"key": verifier()},
    "a key id that is a number": {"key": key(key_id=7)},
    "a key id with a path in it": {"key": key(key_id="../../x")},
    "a key id that is too long": {"key": key(key_id="K" * 65)},
    "an empty key id": {"key": key(key_id="")},
    "a staged key that is malformed": {"key": key(), "key_next": verifier()},
    "a staged key that is null": {"key": key(), "key_next": None},
    "a counter below zero": {"failed_attempts": -1},
    "a counter that is true": {"failed_attempts": True},
    "a counter that is a fraction": {"wipe_failures": 1.5},
    "a counter that is text": {"failed_attempts": "3"},
    "a counter beyond the limit": {"failed_attempts": 10 ** 9},
    "a wipe threshold beyond the limit": {"wipe_on_failures": 101},
    "a time below zero": {"last_failure_ts": -1},
    "a time that is true": {"last_failure_ts": True},
    "a time that is text": {"last_failure_ts": "yesterday"},
}
BAD_BYTES = {
    "not JSON": b"{",
    "empty": b"",
    "invalid UTF-8": b'\xff\xfe{"policy": "both"}',
    "NaN": b'{"last_failure_ts": NaN}',
    "Infinity": b'{"last_failure_ts": Infinity}',
    "a number too large to be one": b'{"last_failure_ts": 1e999}',
    "the same field twice": b'{"policy": "both", "policy": "key"}',
    "a file far too large": b'{"policy": "both"' + b" " * 70_000 + b"}",
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    access_gate.revoke_current_vault()
    return tmp_path


def gate_file(home) -> Path:
    return home / "access_gate.json"


def assert_closed_and_untouched(home, written: bytes) -> None:
    assert pk.config_state() == "corrupt"
    assert pk.config_is_corrupt() is True and pk.is_configured() is False
    assert pk.has_admin_password() is False and pk.has_physical_key() is False
    granted, why = pk.check_access(password="hunter2", drives=[])
    assert granted is False and "corrupt" in why
    assert pk.verify_admin_password("hunter2") is False
    assert pk.key_present(drives=[home]) is False
    pk.record_failed_attempt()
    pk.record_successful_unlock()
    assert pk.lockout_status()["locked"] is False
    assert gate_file(home).read_bytes() == written, "a corrupt gate file was rewritten"
    assert access_gate.gate_state()["state"] == "corrupt"


@pytest.mark.parametrize("shape", BAD_CONFIGS.values(), ids=BAD_CONFIGS.keys())
def test_a_gate_file_of_the_wrong_shape_is_corrupt_and_keeps_the_gate_closed(home, shape):
    written = json.dumps(shape).encode("utf-8")
    gate_file(home).write_bytes(written)

    assert_closed_and_untouched(home, written)


@pytest.mark.parametrize("written", BAD_BYTES.values(), ids=BAD_BYTES.keys())
def test_a_gate_file_that_cannot_be_read_strictly_is_corrupt(home, written):
    gate_file(home).write_bytes(written)

    assert_closed_and_untouched(home, written)


def test_the_gate_file_2_0_1_wrote_is_read_as_it_is(home):
    shutil.copyfile(GOLDEN / "data" / "access_gate.json", gate_file(home))
    before = gate_file(home).read_bytes()

    assert pk.config_state() == "configured"
    cfg = pk.load_config()
    assert cfg["policy"] == "either" and cfg["key"]["key_id"] == "CCK-GOLDEN01"
    assert pk.has_admin_password() and pk.has_physical_key()
    assert pk.key_present(drives=[GOLDEN / "usb"]) is True
    assert gate_file(home).read_bytes() == before, "reading must not rewrite"


def test_a_missing_gate_file_is_no_gate_and_an_empty_object_is_an_unconfigured_one(home):
    assert pk.config_state() == "absent" and pk.is_configured() is False
    assert pk.check_access(password=None, drives=[]) == (True, "no gate configured")

    gate_file(home).write_text("{}", encoding="utf-8")
    assert pk.config_state() == "unconfigured"
    assert pk.load_config()["policy"] == "both"


def test_fields_this_version_does_not_know_are_kept_when_the_file_is_written(home):
    # A newer version may add a field. Writing a counter must not drop it.
    gate_file(home).write_text(json.dumps({"password": GOOD, "from_a_newer_version": [1, 2]}),
                               encoding="utf-8")

    pk.set_policy("password")

    assert json.loads(gate_file(home).read_text("utf-8"))["from_a_newer_version"] == [1, 2]


def test_a_verifier_without_its_cost_fields_is_read_with_the_fixed_ones(home):
    gate_file(home).write_text(json.dumps({"password": {"salt": SALT, "hash": HASH}}),
                               encoding="utf-8")

    assert pk.config_state() == "configured"


def test_a_malformed_config_is_refused_before_any_file_is_written(home):
    with pytest.raises(ValueError):
        pk.save_config({"policy": "nope"})
    with pytest.raises(ValueError):
        pk.save_config({"password": {"salt": 5}})

    assert list(home.iterdir()) == []


@pytest.mark.parametrize("bad", [-1, 101, True, 2.0, "3", None])
def test_the_wipe_threshold_is_a_whole_number_from_0_to_100(home, bad):
    with pytest.raises(ValueError, match="a whole number from 0 to 100"):
        pk.set_wipe_on_failures(bad)
    assert not gate_file(home).exists()


@pytest.mark.parametrize("bad", [b"bytes", 5, None, "", "x" * 2000, "\ud800"])
def test_a_password_that_is_not_usable_text_is_refused_and_never_verifies(home, bad):
    with pytest.raises(ValueError):
        pk.set_admin_password(bad)
    assert pk.verify_admin_password(bad) is False


def test_the_counters_stop_at_their_limit(home, monkeypatch):
    pk.set_admin_password("hunter2")
    cfg = pk.load_config()
    cfg["failed_attempts"] = cfg["wipe_failures"] = pk._MAX_COUNTER
    pk.save_config(cfg)

    pk.record_failed_attempt(allow_wipe=False)

    assert pk.load_config()["failed_attempts"] == pk._MAX_COUNTER
    assert pk.config_state() == "configured"
    assert 0 < pk.lockout_status()["remaining_secs"] <= pk._LOCKOUT_MAX_SECS


# -- the clock ----------------------------------------------------------------------------

def test_a_lockout_dated_in_the_future_lasts_one_cooldown_and_is_rewritten(home, monkeypatch):
    # The clock went back: a dead battery, a Pi with no clock, a correction. The stored time is
    # then far ahead, and the lockout used to last until the clock caught up with it.
    now = 1_700_000_000.0
    monkeypatch.setattr(pk, "_now", lambda: now)
    pk.set_admin_password("hunter2")
    cfg = pk.load_config()
    cfg["failed_attempts"], cfg["last_failure_ts"] = pk._LOCKOUT_AFTER, now + 365 * 86400
    pk.save_config(cfg)

    first = pk.lockout_status()["remaining_secs"]
    assert first == pk._LOCKOUT_BASE_SECS
    assert pk.check_access(password="hunter2", drives=[])[0] is False
    assert pk.load_config()["last_failure_ts"] == now, "the lockout was not restarted from now"

    monkeypatch.setattr(pk, "_now", lambda: now + pk._LOCKOUT_BASE_SECS + 1)
    assert pk.check_access(password="hunter2", drives=[])[0] is True


def locked_out_since(monkeypatch, when: float, now: float) -> None:
    monkeypatch.setattr(pk, "_now", lambda: now)
    pk.set_admin_password("hunter2")
    cfg = pk.load_config()
    cfg["failed_attempts"], cfg["last_failure_ts"] = pk._LOCKOUT_AFTER, when
    pk.save_config(cfg)


def test_an_unlock_attempt_on_its_own_restarts_a_lockout_dated_in_the_future(home, monkeypatch):
    # Nothing looks at the status first here. A console start is exactly that: the first thing
    # to read the stored time is the attempt.
    now = 1_700_000_000.0
    locked_out_since(monkeypatch, now + 365 * 86400, now)

    assert pk.check_access(password="hunter2", drives=[])[0] is False

    monkeypatch.setattr(pk, "_now", lambda: now + pk._LOCKOUT_BASE_SECS + 1)
    assert pk.check_access(password="hunter2", drives=[])[0] is True


def test_a_lockout_dated_in_the_future_is_one_cooldown_when_that_cannot_be_written_down(
        home, monkeypatch):
    # A gate file that cannot be written keeps its future date. The wait is one cooldown all
    # the same, counted from every look.
    now = 1_700_000_000.0
    locked_out_since(monkeypatch, now + 365 * 86400, now)
    monkeypatch.setattr(pk, "_restart_a_lockout_from_the_future", lambda: None)

    assert pk.lockout_status()["remaining_secs"] == pk._LOCKOUT_BASE_SECS


# -- the key file ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "[]", "null", "7", '"text"', "{}", '{"secret": 7}', '{"secret": "ab"}',
    '{"secret": "' + "zz" * 32 + '"}', '{"secret": "' + "AB" * 32 + '"}',
    '{"secret": "' + "ab" * 33 + '"}', '{"secret": "' + "ab" * 32 + '", "secret": "x"}',
    '{"secret": "' + "ab" * 32 + '"' + " " * 5000 + "}", "not json"], ids=[
    "a list",
    "null",
    "a number",
    "text",
    "an empty object",
    "a secret that is a number",
    "a short secret",
    "a secret that is not hex",
    "a secret in capitals",
    "a long secret",
    "the secret twice",
    "a key in a file too large to be one",
    "not JSON"])
def test_a_key_file_that_is_not_a_key_gives_no_secret(home, text):
    path = home / pk.KEY_FILENAME
    path.write_text(text, encoding="utf-8")

    assert pk._read_key_secret(path) is None


def test_the_same_key_in_a_file_of_ordinary_size_is_read(home):
    # So the large one above is refused for its size and for nothing else.
    path = home / pk.KEY_FILENAME
    path.write_text('{"secret": "' + "ab" * 32 + '"' + " " * 500 + "}", encoding="utf-8")

    assert pk._read_key_secret(path) == bytes.fromhex("ab" * 32)


def test_a_key_file_2_0_1_wrote_gives_its_secret(home):
    assert len(pk._read_key_secret(GOLDEN / "usb" / pk.KEY_FILENAME)) == 32
    assert pk._read_key_secret(home / "absent") is None


# -- the vault header -----------------------------------------------------------------------

def header() -> dict:
    return json.loads((GOLDEN / "data" / "vault.hdr.json").read_text(encoding="utf-8"))


def without(name: str) -> dict:
    made = header()
    del made[name]
    return made


def with_slot(slot_name: str, slot) -> dict:
    made = header()
    made["slots"][slot_name] = slot
    return made


BAD_HEADERS = {
    "a list": [],
    "version 2": {**header(), "version": 2},
    "no version": without("version"),
    "no salt": without("salt"),
    "no check": without("check"),
    "no slots": without("slots"),
    "slots that are empty": {**header(), "slots": {}},
    "slots that are a list": {**header(), "slots": []},
    "a salt that is short": {**header(), "salt": "ab"},
    "a salt in capitals": {**header(), "salt": header()["salt"].upper()},
    "a slot whose name is a path": with_slot("../key", header()["slots"]["key"]),
    "a slot whose name has a capital": with_slot("Key", header()["slots"]["key"]),
    "a slot with no name": with_slot("", header()["slots"]["key"]),
    "a slot that is text": with_slot("key", "open sesame"),
    "a slot with an extra field": with_slot("key", {**header()["slots"]["key"], "x": 1}),
    "a slot with a short nonce": with_slot("key", {**header()["slots"]["key"], "nonce": "ab"}),
    "a slot with a short ciphertext": with_slot("key", {**header()["slots"]["key"], "ct": "ab"}),
    "a check with a short ciphertext": {**header(), "check": {**header()["check"], "ct": "ab"}},
}


@pytest.mark.parametrize("shape", BAD_HEADERS.values(), ids=BAD_HEADERS.keys())
def test_a_header_of_the_wrong_shape_is_corrupt_and_is_never_written_over(home, shape):
    written = json.dumps(shape).encode("utf-8")
    (home / "vault.hdr.json").write_bytes(written)

    assert vault.header_state() == "corrupt"
    assert vault.exists() is True, "a corrupt vault is still a vault: the gate stays closed"
    assert vault.factors() == [] and vault.staged() == []
    assert vault.open_vault({"password": b"hunter2", "key": b"k" * 32}) is None
    with pytest.raises(vault.NeedExistingFactor):
        vault.set_factor("password", b"hunter2")
    assert (home / "vault.hdr.json").read_bytes() == written


def padded_header(spaces: int) -> bytes:
    """The 2.0.1 header with spaces before its last brace: the same header, in a larger file."""
    return json.dumps(header()).encode("utf-8")[:-1] + b" " * spaces + b"}"


@pytest.mark.parametrize("written", [b"{", b"", b"\xff\xfe{}", padded_header(70_000)],
                         ids=["not JSON", "empty", "invalid UTF-8", "far too large"])
def test_a_header_that_cannot_be_read_strictly_is_corrupt(home, written):
    (home / "vault.hdr.json").write_bytes(written)

    assert vault.header_state() == "corrupt" and vault.factors() == []
    assert vault.open_vault({"password": GOLDEN_PASSWORD.encode()}) is None


def test_the_same_header_in_a_file_of_ordinary_size_is_read(home):
    # So the large one above is refused for its size and for nothing else.
    (home / "vault.hdr.json").write_bytes(padded_header(500))

    assert vault.header_state() == "ok"
    assert vault.open_vault({"password": GOLDEN_PASSWORD.encode()}) is not None


def test_the_header_2_0_1_wrote_is_read_and_the_names_of_an_open_change_are_admitted(home):
    shutil.copyfile(GOLDEN / "data" / "vault.hdr.json", home / "vault.hdr.json")
    assert vault.header_state() == "ok" and sorted(vault.factors()) == ["key", "password"]

    staged = header()
    staged["slots"]["password-next"] = staged["slots"]["password"]
    staged["slots"]["key-next"] = staged["slots"]["key"]
    (home / "vault.hdr.json").write_text(json.dumps(staged), encoding="utf-8")
    assert vault.header_state() == "ok" and sorted(vault.staged()) == ["key", "password"]

    (home / "vault.hdr.json").unlink()
    assert vault.header_state() == "absent"


def test_what_a_newer_version_may_add_to_a_header_is_read_and_kept(home):
    # A factor this version has no name for, and a field it does not know. Neither is asked
    # for here, neither can open anything by being there, and a write must not drop them.
    newer = with_slot("recovery", header()["slots"]["key"])
    newer["from_a_newer_version"] = {"any": "thing"}
    (home / "vault.hdr.json").write_text(json.dumps(newer), encoding="utf-8")
    shutil.copyfile(GOLDEN / "data" / "vault.enc", home / "vault.enc")

    assert vault.header_state() == "ok" and "recovery" in vault.factors()
    opened = vault.open_vault({"password": GOLDEN_PASSWORD.encode()})
    assert opened is not None
    opened.stage("password", b"another")

    kept = json.loads((home / "vault.hdr.json").read_text(encoding="utf-8"))
    assert kept["from_a_newer_version"] == {"any": "thing"} and "recovery" in kept["slots"]


@pytest.mark.parametrize("name, secret", [
    ("", b"s"), ("Key", b"s"), ("../key", b"s"), ("key-next", b"s"), (7, b"s"),
    ("key", b""), ("key", "text"), ("key", None)])
def test_a_slot_is_made_only_for_a_factor_name_and_a_secret_of_bytes(home, name, secret):
    with pytest.raises(ValueError):
        vault.set_factor(name, secret)
    assert not vault.exists()


def test_vault_contents_that_are_not_one_object_are_corrupt_and_are_never_written(home):
    vault.set_factor("password", b"p0")
    opened = vault.open_vault({"password": b"p0"})
    with pytest.raises(ValueError):
        opened.save(["not", "an", "object"])
    assert not (home / "vault.enc").exists()

    opened.save({"note": "kept"})
    assert opened.load() == {"note": "kept"}


# -- one state for every surface ------------------------------------------------------------

def test_the_state_of_a_gate_that_is_not_there(home):
    state = access_gate.gate_state()

    assert state == {
        "state": "unconfigured", "policy": "both", "has_password": False, "has_key": False,
        "key_id": None, "has_recovery": False, "recovery_confirmed": False,
        "recovery_unconfirmed": False,
        "unlocked_with_recovery": False, "vault_kept_open": False, "change_pending": False,
        "vault": "absent", "vault_factors": [], "locked": False, "remaining_secs": 0,
        "wiped_after": None, "wiped_at": None, "left_after_wipe": 0,
        "duress_threshold": 0, "vault_both": None, "both_needs_answer": False,
        "vault_opens_alone": []}


def test_the_state_of_a_configured_gate_names_what_is_set_and_holds_no_secret(home):
    shutil.copytree(GOLDEN / "data", home, dirs_exist_ok=True)

    state = access_gate.gate_state()

    assert state["state"] == "configured" and state["policy"] == "either"
    assert state["has_password"] is True and state["has_key"] is True
    assert state["key_id"] == "CCK-GOLDEN01" and state["vault"] == "ok"
    assert sorted(state["vault_factors"]) == ["key", "password"]
    text = json.dumps(state)
    assert SALT not in text and "hash" not in text and "salt" not in text


def test_the_state_says_when_a_change_is_unfinished_and_when_the_gate_is_locked_out(
        home, monkeypatch):
    pk.set_admin_password("hunter2")
    pk.stage_key_verifier("CCK-PENDING1", b"n" * 32)
    assert access_gate.gate_state()["change_pending"] is True

    for _ in range(pk._LOCKOUT_AFTER):
        pk.record_failed_attempt(allow_wipe=False)
    state = access_gate.gate_state()
    assert state["locked"] is True and 0 < state["remaining_secs"] <= pk._LOCKOUT_BASE_SECS


def test_the_status_command_prints_the_same_state_and_says_corrupt(home, capsys):
    gate_file(home).write_text('{"policy": 3}', encoding="utf-8")
    (home / "vault.hdr.json").write_text("{", encoding="utf-8")

    assert access_gate.status_cli() == 0

    said = capsys.readouterr().out
    assert "CORRUPT" in said and "fail-closed" in said and "--recover-gate" in said
    assert "present but unreadable" in said
    assert access_gate.enforce("console") is False
    assert "--recover-gate" in capsys.readouterr().err


# -- the way out of a corrupt gate file -----------------------------------------------------

@pytest.fixture
def golden_home(home, monkeypatch):
    """The 2.0.1 data, with its stick, and a gate file that has been damaged."""
    shutil.copytree(GOLDEN / "data", home, dirs_exist_ok=True)
    gate_file(home).write_text('{"policy": 3}', encoding="utf-8")
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [])
    return home


def feed(monkeypatch, typed):
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda prompt="": typed)


def test_a_password_that_opens_the_vault_rebuilds_a_corrupt_gate_file(
        golden_home, monkeypatch, capsys):
    damaged = gate_file(golden_home).read_bytes()
    feed(monkeypatch, GOLDEN_PASSWORD)

    assert access_gate.recover_cli() == 0

    assert pk.config_state() == "configured" and pk.verify_admin_password(GOLDEN_PASSWORD)
    assert pk.has_physical_key() is False, "a key that was not presented is not restored"
    assert pk.get_policy() == "both" and pk.lockout_status()["failed_attempts"] == 0
    assert vault.open_vault({"password": GOLDEN_PASSWORD.encode()}) is not None
    assert "rebuilt" in capsys.readouterr().out
    assert (golden_home / "access_gate.json.damaged").read_bytes() == damaged
    granted, _why = pk.check_access(password=GOLDEN_PASSWORD, drives=[])
    assert granted is True


def test_a_present_key_that_opens_the_vault_rebuilds_it_too(golden_home, monkeypatch):
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [GOLDEN / "usb"])
    feed(monkeypatch, "")

    assert access_gate.recover_cli() == 0

    assert pk.has_physical_key() and pk.load_config()["key"]["key_id"] == "CCK-GOLDEN01"
    assert pk.key_present() is True and pk.has_admin_password() is False


def stick_of_another_gate(golden_home) -> Path:
    stick = golden_home / "another-stick"
    stick.mkdir()
    (stick / pk.KEY_FILENAME).write_text(json.dumps(
        {"version": 1, "key_id": "CCK-OTHER001", "secret": "cd" * 32}), encoding="utf-8")
    return stick


def test_a_key_that_does_not_open_the_vault_is_no_part_of_the_rebuilt_gate(
        golden_home, monkeypatch):
    stick = stick_of_another_gate(golden_home)
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [stick])
    feed(monkeypatch, GOLDEN_PASSWORD)

    assert access_gate.recover_cli() == 0

    assert pk.verify_admin_password(GOLDEN_PASSWORD) and pk.has_physical_key() is False


def test_a_key_that_does_not_open_the_vault_rebuilds_nothing_on_its_own(
        golden_home, monkeypatch, capsys):
    stick = stick_of_another_gate(golden_home)
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [stick])
    before = gate_file(golden_home).read_bytes()
    feed(monkeypatch, "")

    assert access_gate.recover_cli() == 2

    assert gate_file(golden_home).read_bytes() == before and pk.config_state() == "corrupt"
    assert "Nothing was changed" in capsys.readouterr().err


def test_a_wrong_password_rebuilds_nothing(golden_home, monkeypatch, capsys):
    before = gate_file(golden_home).read_bytes()
    feed(monkeypatch, "not the password")

    assert access_gate.recover_cli() == 2

    assert gate_file(golden_home).read_bytes() == before and pk.config_state() == "corrupt"
    assert "Nothing was changed" in capsys.readouterr().err


def test_recovery_needs_something_to_recover_and_a_vault_that_can_prove_the_owner(
        home, monkeypatch, capsys):
    feed(monkeypatch, "anything")
    assert access_gate.recover_cli() == 2
    assert "no access gate and no encrypted vault" in capsys.readouterr().err

    gate_file(home).write_text("{", encoding="utf-8")
    assert access_gate.recover_cli() == 2
    assert "no encrypted vault that can be read" in capsys.readouterr().err
    assert gate_file(home).read_text(encoding="utf-8") == "{"


def test_a_gate_that_is_set_and_readable_is_never_rebuilt(home, monkeypatch, capsys):
    shutil.copytree(GOLDEN / "data", home, dirs_exist_ok=True)
    before = gate_file(home).read_bytes()
    feed(monkeypatch, GOLDEN_PASSWORD)

    assert access_gate.recover_cli() == 2

    assert "nothing to recover" in capsys.readouterr().err
    assert gate_file(home).read_bytes() == before


@pytest.mark.parametrize("how", ["the gate file was deleted", "2.0.1 cleared the gate"])
def test_a_vault_left_with_no_gate_gets_one_back(golden_home, monkeypatch, how, capsys):
    # The state the old messages led to: a vault, no gate, and an app that will not start.
    if how == "the gate file was deleted":
        gate_file(golden_home).unlink()
    else:
        # What --clear-gate wrote up to 2.0.1: a gate with nothing in it, beside the vault.
        gate_file(golden_home).write_text(json.dumps(
            {"version": 1, "policy": "both", "password": None, "key": None}), encoding="utf-8")
    assert access_gate.enforce("console") is False
    assert "--recover-gate" in capsys.readouterr().err
    feed(monkeypatch, GOLDEN_PASSWORD)

    assert access_gate.recover_cli() == 0

    assert pk.config_state() == "configured"
    monkeypatch.setattr(access_gate, "_unlock_console", lambda: (
        pk.check_access(password=GOLDEN_PASSWORD, drives=[])[0], GOLDEN_PASSWORD))
    assert access_gate.enforce("console") is True
    assert access_gate.get_current_vault().get("node_keys") == {
        "node-1": "00112233445566778899aabbccddeeff"}


def test_no_vault_is_open_when_a_test_starts():
    # The test above passes the gate. What it unlocked is closed again before the next test
    # starts, here or in any other file (tests/conftest.py).
    assert access_gate.get_current_vault() is None
