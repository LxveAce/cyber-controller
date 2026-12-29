"""The ``/api/gate`` routes: the access gate is set up, changed and removed from inside the app,
only at this computer, and a gate that is set is asked again first."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import access_gate, gate_admin, recovery_code, vault
from src.security import physical_key as pk
from src.security.macro_storage_owner import StorageUnavailable
from src.ui.web import app as webapp
from src.ui.web import gate_api
from tests.support.gate_home import NOTE, GateHome, assert_secret_absent, holds_the_note

HDR = {"X-CSRF-Token": "tok"}
CHANGES = {
    "/api/gate/password": {"new": "p-new"},
    "/api/gate/key": {"drive": "<the stick>"},
    "/api/gate/policy": {"policy": "either"},
    "/api/gate/duress": {"threshold": "5", "again": "5"},
    "/api/gate/recovery-code": {},
    "/api/gate/recovery-code/confirm": {"code": "0000-0000-0000-0000-0000-0000-0000"},
    "/api/gate/recovery-code/drop": {},
    "/api/gate/recovery-code/remove": {},
    "/api/gate/remove": {},
}


class Rig:
    def __init__(self, home, app, client):
        self.home, self.app, self.client = home, app, client

    def post(self, path, body=None, **how):
        body = dict(body or {})
        if body.get("drive") == "<the stick>":
            body["drive"] = str(self.home.stick)
        return self.client.post(path, json=body, headers={**HDR, **how.pop("headers", {})}, **how)

    def state(self):
        return self.client.get("/api/gate-status").get_json()

    def audited(self):
        return [action for action, _details in self.home.recorded()]


def app_for(home, monkeypatch, **how):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    bus = EventBus()
    how.setdefault("host_shell_loopback", True)
    app, _sio = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), **how)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return Rig(home, app, client)


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


@pytest.fixture
def rig(home, monkeypatch):
    made = app_for(home, monkeypatch)
    yield made
    made.app.extensions["cc_begin_close"]()


def unlocked(home, opened) -> None:
    """The running app is the session that unlocked *opened*."""
    access_gate._CURRENT_VAULT = opened


def counters(home) -> tuple[int, int]:
    cfg = json.loads(home.gate_file.read_text("utf-8"))
    return cfg.get("failed_attempts", 0), cfg.get("wipe_failures", 0)


def test_a_key_the_gate_has_not_taken_is_not_called_made(home, rig, monkeypatch):
    unlocked(home, home.with_password("p0"))

    def refused():
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "promote_key_verifier", refused)
        answer = rig.post("/api/gate/key", {"drive": "<the stick>", "current": "p0"})

    said = answer.get_json()
    (made, _), = pk.present_key_files()
    assert (said["ok"], said["key_id"]) == (False, made) and said["state"]["key_id"] != made
    assert said["message"].startswith(f"The key {made} is on the drive, but the last step at the gate was refused.")

    again = rig.post("/api/gate/key", {"drive": "<the stick>", "current": "p0"}).get_json()
    assert again["ok"] is True and again["state"]["key_id"] == again["key_id"] and "message" not in again


@pytest.mark.parametrize("path", CHANGES)
def test_no_change_of_the_gate_is_taken_from_another_computer(home, rig, path):
    opened = home.with_password("p0")
    unlocked(home, opened)
    before = home.everything()

    answer = rig.post(path, {**CHANGES[path], "current": "p0"},
                      environ_base={"REMOTE_ADDR": "192.168.1.50"})

    assert answer.status_code == 403 and answer.get_json()["error"] == "not_here"
    assert home.everything() == before and rig.audited() == []


@pytest.mark.parametrize("path", CHANGES)
def test_a_wrong_answer_from_another_computer_is_not_an_attempt_at_the_gate(home, rig, path):
    home.with_password("p0")

    for _ in range(3):
        rig.post(path, {**CHANGES[path], "current": "not the password"},
                 environ_base={"REMOTE_ADDR": "192.168.1.50"})

    assert counters(home) == (0, 0)


@pytest.mark.parametrize("header",
                         ["X-Forwarded-For", "X-Real-IP", "Forwarded", "X-Forwarded-Host"])
def test_a_request_that_was_passed_on_is_not_one_made_at_this_computer(home, rig, header):
    assert rig.post("/api/gate/password", {"new": "p0"},
                    headers={header: "203.0.113.9"}).status_code == 403
    assert not pk.is_configured()


@pytest.mark.parametrize("how", [{"host_shell_loopback": False},
                                 {"trusted_proxies": ["127.0.0.1"]}],
                         ids=["an app open to the network", "an app behind a proxy"])
def test_an_app_that_is_not_open_to_this_computer_alone_changes_no_gate(home, monkeypatch, how):
    remote = app_for(home, monkeypatch, **how)
    try:
        answer = remote.post("/api/gate/password", {"new": "p0"})
        assert answer.status_code == 403 and "only at this computer" in answer.get_json()["message"]
        assert remote.client.get("/api/gate/drives").status_code == 403
        assert not pk.is_configured()
        assert remote.state()["state"] == "unconfigured", "the state is still read"
    finally:
        remote.app.extensions["cc_begin_close"]()


def test_the_routes_need_a_signed_in_session_and_its_token(home, rig):
    assert rig.client.post("/api/gate/password", json={"new": "p0"}).status_code in (400, 403)
    assert rig.app.test_client().post("/api/gate/password", json={"new": "p0"},
                                      headers=HDR).status_code == 401
    assert not pk.is_configured()


def test_a_first_password_is_set_with_nothing_asked_and_the_app_holds_the_vault(home, rig):
    answer = rig.post("/api/gate/password", {"new": "p0"})

    assert answer.status_code == 200
    state = answer.get_json()["state"]
    assert state["state"] == "configured" and state["has_password"] and state["vault"] == "ok"
    assert pk.check_access(password="p0", drives=[])[0] is True
    assert access_gate.get_current_vault() is not None, "encrypted data needs a restart"
    access_gate.get_current_vault().set("note", NOTE)
    assert holds_the_note({"password": b"p0"})
    assert rig.audited() == ["access_gate_password_set"]


def test_a_first_key_is_made_on_a_drive_from_the_list(home, rig):
    drives = rig.client.get("/api/gate/drives").get_json()["drives"]
    assert drives == [str(home.stick)]

    answer = rig.post("/api/gate/key", {"drive": drives[0]})

    assert answer.status_code == 200
    reply = answer.get_json()
    assert reply["state"]["has_key"] and reply["key_id"] == reply["state"]["key_id"]
    assert pk.key_present(home.drives) and access_gate.get_current_vault() is not None
    assert rig.audited() == ["access_gate_key_made"]


@pytest.mark.parametrize("drive", ["C:\\", "", None, "..", 7])
def test_a_key_is_made_only_on_a_drive_that_is_in_the_list(home, rig, drive):
    answer = rig.post("/api/gate/key", {"drive": drive})

    assert answer.status_code == 400 and not pk.is_configured()
    assert list(home.stick.iterdir()) == []


@pytest.mark.parametrize("failure", [StorageUnavailable("busy"), OSError(5, "p0 on the stick")])
def test_a_password_that_was_changed_is_said_to_be_when_the_vault_does_not_open(
        home, rig, monkeypatch, caplog, failure):
    def busy(*_):
        raise failure
    monkeypatch.setattr(access_gate, "adopt_vault", busy)

    answer = rig.post("/api/gate/password", {"new": "p0"})

    assert answer.status_code == 200 and answer.get_json()["vault_open"] is False
    assert pk.verify_admin_password("p0")
    said = [record.getMessage() for record in caplog.records if record.name.endswith("gate_api")]
    assert len(said) == 1 and type(failure).__name__ in said[0] and str(failure) not in said[0]


def test_the_answer_to_a_new_password_or_key_says_that_the_vault_is_open(home, rig):
    assert rig.post("/api/gate/password", {"new": "p0"}).get_json()["vault_open"] is True
    rig.post("/api/gate/policy", {"policy": "either", "current": "p0"})
    made = rig.post("/api/gate/key", {"drive": str(home.stick), "current": "p0"}).get_json()
    assert made["vault_open"] is True


@pytest.mark.parametrize("failure, words", [
    (OSError(28, "No space left on device", "C:/Users/someone/access_gate.json"),
     "The key could not be written (No space left on device). Nothing was changed."),
    (OSError("C:/Users/someone/access_gate.json"),
     "The key could not be written. Nothing was changed.")])
def test_a_key_that_was_not_written_names_no_file(home, rig, monkeypatch, failure, words):
    def full(*_args, **_kwargs):
        raise failure
    monkeypatch.setattr(gate_admin, "enroll_key", full)

    answer = rig.post("/api/gate/key", {"drive": str(home.stick)})

    assert answer.status_code == 500
    assert answer.get_json() == {"error": "not_written", "message": words}


@pytest.mark.parametrize("body", [{}, {"new": ""}, {"new": None}, {"new": 7}, {"new": "p0", "x": 1},
                                  ["p0"], "p0"])
def test_a_password_request_that_is_not_one_sets_nothing(home, rig, body):
    answer = rig.client.post("/api/gate/password", json=body, headers=HDR)

    assert answer.status_code == 400 and not pk.is_configured()


@pytest.mark.parametrize("path", [p for p in CHANGES if not p.endswith("/confirm")])
def test_a_set_gate_is_not_changed_without_an_answer_and_none_is_counted(home, rig, path):
    opened = home.with_password("p0")
    unlocked(home, opened)
    before = home.everything()

    answer = rig.post(path, CHANGES[path])

    assert answer.status_code == 403 and answer.get_json()["error"] == "not_proved"
    assert "current admin password" in answer.get_json()["message"]
    assert home.everything() == before and counters(home) == (0, 0)


@pytest.mark.parametrize("path", [p for p in CHANGES if not p.endswith("/confirm")])
def test_a_wrong_answer_changes_nothing_and_counts_toward_the_cooldown_only(home, rig, path):
    opened = home.with_password("p0")
    unlocked(home, opened)
    pk.set_wipe_on_failures(3)

    for _ in range(4):
        answer = rig.post(path, {**CHANGES[path], "current": "not the password"})
        assert answer.status_code == 403 and answer.get_json()["error"] == "not_proved"

    assert counters(home) == (4, 0), "a wrong answer in an open session armed the duress wipe"
    assert pk.verify_admin_password("p0") and holds_the_note({"password": b"p0"})
    assert rig.audited() == ["access_gate_attempt_failed"] * 4, "each wrong answer, and no change"
    assert home.recorded()[-1][1] == {"why": "admin password required", "failed_attempts": 4,
                                      "in_session": True}
    assert "not the password" not in json.dumps(home.recorded())


def test_a_locked_gate_takes_no_answer(home, rig, monkeypatch):
    opened = home.with_password("p0")
    unlocked(home, opened)
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 2)
    for _ in range(2):
        rig.post("/api/gate/password", {"new": "p1", "current": "wrong"})

    answer = rig.post("/api/gate/password", {"new": "p1", "current": "p0"})

    assert answer.status_code == 403 and "locked" in answer.get_json()["message"]
    assert pk.verify_admin_password("p0")


def test_the_password_is_changed_with_the_current_one(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    assert rig.post("/api/gate/password", {"new": "p1", "current": "p0"}).status_code == 200

    assert pk.verify_admin_password("p1") and not pk.verify_admin_password("p0")
    assert holds_the_note({"password": b"p1"}) and vault.open_vault({"password": b"p0"}) is None


def test_the_key_in_its_drive_answers_for_a_gate_that_asks_for_the_key_alone(home, rig):
    opened = home.with_key()
    unlocked(home, opened)

    assert rig.post("/api/gate/password", {"new": "p1"}).status_code == 200

    assert pk.verify_admin_password("p1") and holds_the_note({"password": b"p1"})


def test_the_recovery_code_answers_where_the_password_is_forgotten(home, rig):
    opened = home.with_password("forgotten")
    code = gate_admin.make_recovery_code(opened)
    unlocked(home, opened)

    assert rig.post("/api/gate/password", {"new": "p1", "current": code}).status_code == 200

    assert pk.verify_admin_password("p1") and holds_the_note({"password": b"p1"})


def test_the_policy_is_changed_and_one_the_gate_cannot_meet_is_refused(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    refused = rig.post("/api/gate/policy", {"policy": "key", "current": "p0"})
    assert refused.status_code == 400 and "no physical key" in refused.get_json()["message"]
    assert rig.post("/api/gate/policy", {"policy": "nonsense", "current": "p0"}).status_code == 400

    assert rig.post("/api/gate/policy", {"policy": "password", "current": "p0"}).status_code == 200
    assert pk.get_policy() == "password" and rig.audited() == ["access_gate_policy_set"]


def test_a_recovery_code_is_made_shown_once_and_confirmed(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    made = rig.post("/api/gate/recovery-code", {"current": "p0"})

    assert made.status_code == 200 and made.headers["Cache-Control"] == "no-store"
    code = made.get_json()["code"]
    assert recovery_code.secret(code) is not None
    assert made.get_json()["state"]["recovery_unconfirmed"] is True
    assert_secret_absent(code, json.dumps(rig.state()), "web gate state")
    assert_secret_absent(code, json.dumps(home.recorded()), "activity records")

    confirmed = rig.post("/api/gate/recovery-code/confirm", {"code": code})

    assert confirmed.status_code == 200
    assert confirmed.get_json()["state"]["recovery_unconfirmed"] is False
    match_is_confirmed = pk.recovery_match(code) == ("recovery", recovery_code.secret(code))
    assert match_is_confirmed, "the shown code was not confirmed"
    assert rig.audited() == ["access_gate_recovery_code_made",
                             "access_gate_recovery_code_confirmed"]


def test_only_the_code_that_was_shown_confirms_it(home, rig):
    opened = home.with_password("p0")
    old = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(old, opened)
    unlocked(home, opened)
    rig.post("/api/gate/recovery-code", {"current": "p0"})

    for not_it in (old, recovery_code.new_code(), "", None):
        answer = rig.post("/api/gate/recovery-code/confirm", {"code": not_it})
        assert answer.status_code == 409 and "not the recovery code" in answer.get_json()["message"]

    assert pk.recovery_pending() and pk.recovery_match(old) is not None


def test_the_answer_to_a_change_says_whether_the_code_was_seen_to_open_this_vault(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    made = rig.post("/api/gate/recovery-code", {"current": "p0"}).get_json()

    assert made["state"]["has_recovery"] is True and made["state"]["recovery_proven"] is False

    confirmed = rig.post("/api/gate/recovery-code/confirm", {"code": made["code"]}).get_json()

    assert confirmed["state"]["recovery_confirmed"] is True
    assert confirmed["state"]["recovery_proven"] is True
    assert_secret_absent(made["code"], json.dumps(confirmed), "the answer to the confirmation")


def test_a_code_confirmed_with_no_open_vault_is_not_said_to_open_it(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)
    code = rig.post("/api/gate/recovery-code", {"current": "p0"}).get_json()["code"]
    access_gate.revoke_current_vault()

    confirmed = rig.post("/api/gate/recovery-code/confirm", {"code": code}).get_json()

    assert confirmed["state"]["recovery_confirmed"] is True
    assert confirmed["state"]["recovery_proven"] is None


def test_a_store_whose_lock_cannot_be_had_leaves_the_proof_unsaid(home, rig, monkeypatch):
    opened = home.with_password("p0")
    unlocked(home, opened)

    def held(_authority):
        raise StorageUnavailable("storage owner busy")

    monkeypatch.setattr(gate_admin, "way_out", held)

    answer = rig.post("/api/gate/duress", {"threshold": "0", "current": "p0"})

    assert answer.status_code == 200 and answer.get_json()["state"]["recovery_proven"] is None
    assert rig.state()["recovery_proven"] is None


def test_a_page_load_repeats_the_last_check_of_the_code_and_makes_none(home, rig, monkeypatch):
    opened = home.with_password("p0")
    unlocked(home, opened)
    assert rig.state()["recovery_proven"] is None, "nothing was checked yet"
    code = rig.post("/api/gate/recovery-code", {"current": "p0"}).get_json()["code"]
    assert rig.post("/api/gate/recovery-code/confirm", {"code": code}).status_code == 200

    def checked(_authority):
        raise AssertionError("a read of the state checked the vault")

    monkeypatch.setattr(gate_admin, "way_out", checked)

    assert rig.state()["recovery_proven"] is True

    access_gate.revoke_current_vault()
    assert rig.state()["recovery_proven"] is None, "this session holds no open vault"
    unlocked(home, opened)
    assert rig.state()["recovery_proven"] is True

    other = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(other, None)
    assert rig.state()["recovery_proven"] is None, "the gate takes another code than was checked"


def test_a_waiting_code_is_dropped_and_the_code_is_removed(home, rig):
    opened = home.with_password("p0")
    old = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(old, opened)
    unlocked(home, opened)
    new = rig.post("/api/gate/recovery-code", {"current": "p0"}).get_json()["code"]

    assert rig.post("/api/gate/recovery-code/drop", {"current": "p0"}).status_code == 200
    assert pk.recovery_match(new) is None and pk.recovery_match(old) is not None

    removed = rig.post("/api/gate/recovery-code/remove", {"current": "p0"})
    assert removed.status_code == 200 and removed.get_json()["state"]["has_recovery"] is False
    assert pk.recovery_match(old) is None and vault.factors() == ["password"]


def test_no_recovery_code_is_made_for_an_app_with_no_gate(home, rig):
    answer = rig.post("/api/gate/recovery-code", {})

    assert answer.status_code == 409 and "no access gate yet" in answer.get_json()["message"]


def test_the_gate_is_removed_and_the_vault_kept(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    answer = rig.post("/api/gate/remove", {"current": "p0"})

    assert answer.status_code == 200 and answer.get_json()["vault_kept"] is True
    state = answer.get_json()["state"]
    assert state["state"] == "unconfigured" and state["vault_kept_open"] is True
    assert access_gate.get_current_vault().get("note") == NOTE
    assert rig.audited() == ["access_gate_removed"]

    again = rig.post("/api/gate/password", {"new": "p1"})
    assert again.status_code == 200 and again.get_json()["state"]["vault_kept_open"] is False
    assert holds_the_note({"password": b"p1"}) and vault.factors() == ["password"]


def test_a_change_the_gate_refuses_is_answered_with_its_reason(home, rig):
    # The app passed the gate, and the vault was replaced under it by another copy of the app.
    opened = home.with_password("p0")
    unlocked(home, opened)
    home.header.unlink()
    (home.state / "vault.enc").unlink()
    vault.set_factor("password", b"another vault's password")

    answer = rig.post("/api/gate/password", {"new": "p1", "current": "p0"})

    assert answer.status_code == 409 and answer.get_json()["error"] == "refused"
    assert "Nothing was changed" in answer.get_json()["message"]
    assert pk.verify_admin_password("p0")


def test_a_gate_whose_settings_cannot_be_read_is_not_changed_from_the_app(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)
    home.gate_file.write_text("{", encoding="utf-8")

    answer = rig.post("/api/gate/password", {"new": "p1", "current": "p0"})

    assert answer.status_code == 409 and answer.get_json()["message"] == gate_api.UNREADABLE
    assert home.gate_file.read_text("utf-8") == "{"


def test_a_stick_that_cannot_be_written_is_reported_and_changes_nothing(home, rig, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(pk, "stage_key_file", full)

    answer = rig.post("/api/gate/key", {"drive": "<the stick>"})

    assert answer.status_code == 500 and "Nothing was changed" in answer.get_json()["message"]
    assert not pk.is_configured() and not vault.exists()


def test_the_card_is_given_what_the_wipe_destroys_and_leaves_in_the_wipe_s_own_words(home, rig):
    from src.security import duress_wipe

    shown = rig.client.get("/api/gate/duress")

    assert shown.status_code == 200
    assert shown.get_json() == {
        "threshold": 0, "floor": 3, "limit": 100,
        "destroys": [item.words for item in duress_wipe.WIPED],
        "keeps": [item.words for item in duress_wipe.KEPT]}
    assert rig.app.test_client().get("/api/gate/duress").status_code == 401


def test_the_duress_wipe_is_armed_changed_and_turned_off(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    armed = rig.post("/api/gate/duress", {"threshold": "5", "again": "5", "current": "p0"})
    assert armed.status_code == 200
    assert armed.get_json()["state"]["duress_threshold"] == 5
    assert armed.get_json()["duress"]["threshold"] == 5 and pk.wipe_threshold() == 5

    changed = rig.post("/api/gate/duress", {"threshold": "9", "again": "9", "current": "p0"})
    assert changed.status_code == 200 and pk.wipe_threshold() == 9

    off = rig.post("/api/gate/duress", {"threshold": "0", "current": "p0"})
    assert off.status_code == 200 and pk.wipe_threshold() == 0, "off asks for no second number"
    assert rig.audited() == ["access_gate_duress_wipe_set"] * 3
    assert [details for _action, details in home.recorded()] == [
        {"after_failures": 5}, {"after_failures": 9}, {"after_failures": 0}]


@pytest.mark.parametrize("body, said", [
    ({"threshold": "5"}, "second time"),
    ({"threshold": "5", "again": "6"}, "second time"),
    ({"threshold": "5", "again": "05"}, "second time"),
    ({"threshold": "1", "again": "1"}, "3 or more"),
    ({"threshold": "2", "again": "2"}, "3 or more"),
    ({"threshold": "101", "again": "101"}, "whole number from 0 to 100"),
    ({"threshold": "five", "again": "five"}, "whole number"),
    ({"threshold": "-3", "again": "-3"}, "whole number"),
    ({"threshold": "3.0", "again": "3.0"}, "whole number"),
    ({"threshold": " 5", "again": " 5"}, "whole number"),
    ({"threshold": "\u0665", "again": "\u0665"}, "whole number"),
    ({"threshold": "1000", "again": "1000"}, "whole number"),
    ({"threshold": "0000"}, "whole number"),
    ({"threshold": "9" * 5000, "again": "9" * 5000}, "whole number"),
    ({}, "whole number"),
], ids=["not typed twice", "two numbers", "the same number written another way", "one", "two",
        "beyond the limit", "a word", "below nought", "a fraction", "a space",
        "a digit of another script", "four digits", "nought in four digits",
        "more digits than can be read", "nothing"])
def test_a_number_the_wipe_does_not_take_arms_nothing(home, rig, body, said):
    opened = home.with_password("p0")
    unlocked(home, opened)

    answer = rig.post("/api/gate/duress", {**body, "current": "p0"})

    assert answer.status_code == 400 and answer.get_json()["error"] == "invalid"
    assert said in answer.get_json()["message"]
    assert pk.wipe_threshold() == 0 and rig.audited() == []


def test_a_number_that_is_not_text_is_refused(home, rig):
    opened = home.with_password("p0")
    unlocked(home, opened)

    answer = rig.post("/api/gate/duress", {"threshold": 5, "again": 5, "current": "p0"})

    assert answer.status_code == 400 and pk.wipe_threshold() == 0


def test_no_wipe_is_armed_on_a_copy_with_no_gate(home, rig):
    answer = rig.post("/api/gate/duress", {"threshold": "5", "again": "5"})

    assert answer.status_code == 409 and answer.get_json()["error"] == "refused"
    assert "Set a password or make a key first" in answer.get_json()["message"]
    assert not home.gate_file.exists()


def fixed_drive(home, monkeypatch):
    """A folder that stands for an external drive that Windows calls fixed."""
    ssd = home.root / "ssd"
    ssd.mkdir()
    monkeypatch.setattr(pk, "list_fixed_key_drives", lambda: [ssd])
    return ssd


def test_the_card_is_given_every_drive_a_key_can_be_on_and_which_report_as_built_in(
        home, rig, monkeypatch):
    ssd = fixed_drive(home, monkeypatch)

    listed = rig.client.get("/api/gate/drives")

    assert listed.status_code == 200
    assert listed.get_json() == {
        "drives": [str(home.stick), str(ssd)], "fixed": [str(ssd)],
        "fixed_mark": pk.FIXED_MARK, "fixed_note": pk.FIXED_NOTE}


def test_with_removable_drives_only_none_is_said_to_be_built_in(home, rig):
    listed = rig.client.get("/api/gate/drives").get_json()

    assert listed["drives"] == [str(home.stick)] and listed["fixed"] == []


def test_a_key_is_made_on_a_drive_that_reports_as_fixed(home, rig, monkeypatch):
    ssd = fixed_drive(home, monkeypatch)

    made = rig.post("/api/gate/key", {"drive": str(ssd)})

    assert made.status_code == 200 and made.get_json()["state"]["has_key"] is True
    assert (ssd / pk.KEY_FILENAME).exists() and list(home.stick.iterdir()) == []
    assert pk.present_key_drive() == pk.KeyDrive(ssd, False)
    assert rig.audited() == ["access_gate_key_made"]


def test_a_drive_that_is_not_listed_takes_no_key(home, rig):
    elsewhere = home.root / "elsewhere"
    elsewhere.mkdir()

    refused = rig.post("/api/gate/key", {"drive": str(elsewhere)})

    assert refused.status_code == 400 and refused.get_json()["error"] == "invalid"
    assert "drives that are listed now" in refused.get_json()["message"]
    assert list(elsewhere.iterdir()) == [] and not pk.is_configured()


def a_waiting_vault(home):
    """A password and a key under both, and a vault that still has a slot for each."""
    opened = home.with_password("p0")
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    access_gate.revoke_current_vault()
    granted, opened = home.unlock("p0")
    assert granted and vault_both_is("waiting")
    unlocked(home, opened)
    return opened


def vault_both_is(said):
    return access_gate.gate_state()["vault_both"] == said


def test_both_without_a_code_is_answered_with_the_price_and_changes_nothing(home, rig):
    a_waiting_vault(home)
    before = home.everything()

    asked = rig.post("/api/gate/policy", {"policy": "both", "current": "p0"})

    assert asked.status_code == 409 and asked.get_json() == {
        "error": "refused", "message": gate_admin.BOTH_WITHOUT_CODE}
    assert home.everything() == before


def test_the_route_refuses_the_yes_for_both(home, rig):
    a_waiting_vault(home)
    before = home.everything()

    refused = rig.post("/api/gate/policy", {"policy": "both", "current": "p0",
                                            "without_code": "yes"})

    assert refused.status_code == 409 and refused.get_json() == {
        "error": "refused", "message": gate_admin.price("both")}
    assert home.everything() == before and vault_both_is("waiting")


def test_the_way_the_refusal_of_both_names_leads_to_both(home, rig):
    from pathlib import Path

    from reform_views import template

    a_waiting_vault(home)
    said = rig.post("/api/gate/policy", {"policy": "both", "current": "p0"}).get_json()["message"]
    web = Path(__file__).parents[1] / "src/ui/web"
    page = template()
    card = (web / "static/gate_card.js").read_text("utf-8")
    settings = page.split('id="view-settings"')[1].split("</section>")[0]

    assert ("In Settings, Access Gate, make a recovery code, type its last four characters back "
            "to confirm it and choose 'both' again") in said
    assert '<span class="t">Access Gate</span>' in settings and "gate-card-root" in settings
    assert '"Make a recovery code"' in card
    assert '"Type its last four characters to confirm that you have it"' in card

    made = rig.post("/api/gate/recovery-code", {"current": "p0"})
    assert made.status_code == 200
    code = made.get_json()["code"]
    assert rig.post("/api/gate/recovery-code/confirm", {"code": code}).status_code == 200
    again = rig.post("/api/gate/policy", {"policy": "both", "current": "p0"})
    assert again.status_code == 200 and vault_both_is("done")


@pytest.mark.parametrize("answer", ["no", "YES", "", "true"])
def test_only_the_word_yes_is_an_answer(home, rig, answer):
    a_waiting_vault(home)

    asked = rig.post("/api/gate/policy", {"policy": "password", "current": "p0",
                                          "without_code": answer})

    assert asked.status_code == 409 and asked.get_json()["error"] == "needs_answer"


def test_the_state_the_card_reads_says_the_vault_waits(home, rig):
    a_waiting_vault(home)

    state = rig.state()

    assert state["vault_both"] == "waiting" and state["both_needs_answer"] is True


def test_a_new_key_for_a_joint_vault_is_paired_with_the_password_that_was_typed(home, rig):
    opened = a_waiting_vault(home)
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    rig.post("/api/gate/policy", {"policy": "both", "current": "p0"})

    made = rig.post("/api/gate/key", {"drive": "<the stick>", "current": "p0"})

    assert made.status_code == 200
    assert holds_the_note({"password": b"p0", "key": pk.present_key_secret(home.drives)})
    assert sorted(vault.factors()) == ["both", "recovery"]


def test_a_session_opened_by_the_code_sets_a_password_that_alone_opens_the_vault(home, rig):
    opened = a_waiting_vault(home)
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    rig.post("/api/gate/policy", {"policy": "both", "current": "p0"})
    assert sorted(vault.factors()) == ["both", "recovery"]
    (home.stick / pk.KEY_FILENAME).unlink()
    access_gate.revoke_current_vault()
    unlocked(home, home.unlock(code)[1])

    refused = rig.post("/api/gate/password", {"new": "p-new", "current": code})
    assert refused.status_code == 409 and "key" in refused.get_json()["message"]
    done = rig.post("/api/gate/password", {"new": "p-new", "current": code, "alone": "yes"})

    assert done.status_code == 200 and pk.get_policy() == "password"
    assert holds_the_note({"password": b"p-new"})


def test_removing_the_code_of_a_joint_vault_is_answered_with_the_price_first(home, rig):
    opened = a_waiting_vault(home)
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    rig.post("/api/gate/policy", {"policy": "both", "current": "p0"})

    asked = rig.post("/api/gate/recovery-code/remove", {"current": "p0"})
    assert asked.status_code == 409 and asked.get_json() == {
        "error": "needs_answer", "message": gate_admin.LAST_WAY_OUT}
    assert pk.has_recovery()
    done = rig.post("/api/gate/recovery-code/remove", {"current": "p0", "without_code": "yes"})

    assert done.status_code == 200 and not pk.has_recovery()


def test_removal_with_no_open_vault_offers_a_separate_gate_only_choice(
        home, rig, monkeypatch):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    before = home.everything()
    monkeypatch.setattr(access_gate, "open_vault_for_change", lambda _ask=None: None)

    asked = rig.post("/api/gate/recovery-code/remove", {"current": "p0"})
    assert asked.status_code == 409
    assert asked.get_json()["error"] == "needs_open_vault"
    assert home.everything() == before

    done = rig.post("/api/gate/recovery-code/remove",
                    {"current": "p0", "gate_only": "yes"})
    assert done.status_code == 200 and done.get_json()["gate_only"] is True
    assert not pk.has_recovery() and "recovery" in vault.factors()


def test_a_gate_only_retry_that_opens_the_vault_reports_complete_removal(
        home, rig, monkeypatch):
    opened = home.with_password("p0")
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    real = access_gate.open_vault_for_change
    first = True

    def vault_on_retry(ask=None):
        nonlocal first
        if first:
            first = False
            return None
        return real(ask)

    monkeypatch.setattr(access_gate, "open_vault_for_change", vault_on_retry)
    asked = rig.post("/api/gate/recovery-code/remove", {"current": "p0"})
    assert asked.get_json()["error"] == "needs_open_vault"

    done = rig.post("/api/gate/recovery-code/remove",
                    {"current": "p0", "gate_only": "yes"})
    assert done.status_code == 200 and done.get_json()["gate_only"] is False
    assert not pk.has_recovery() and "recovery" not in vault.factors()
