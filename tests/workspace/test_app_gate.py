"""The panels that set, change and remove the app's own gate, from the page's request to the gate
file, the vault and the stick. Every home is made up (tests/support/gate_home.py), and a test
that reaches a real drive fails."""

import contextlib
import json
import logging
import shutil
from itertools import cycle
from types import SimpleNamespace

import pytest

from src.core import diagnostics
from src.security import access_gate, audit_trail, gate_admin, recovery_code, vault
from src.security import physical_key as pk
from src.security.macro_storage_owner import StorageUnavailable
from src.ui.web.workspace.handlers import app_gate
from src.ui.web.workspace.kit import envelope
from tests.support.gate_home import NOTE, Died, GateHome, dies_at_write
from tests.workspace.bench import Bench, signed_in, workspace_app

HDR = "X-CSRF-Token"
STALE = ("Decision expired or changed.", "The selection changed.", app_gate.CHANGED)
LISTED = {"password", "alone", "remove"}


class Desk:
    """One made-up computer: the app, the page, the stick, and what its owner holds."""

    def __init__(self, app, home, monkeypatch):
        self.app, self.home, self.monkeypatch = app, home, monkeypatch
        self.field = app.extensions["cc_field"]
        self.password = self.code = None
        self.noted = False
        self.audited = []
        self.on = {}
        audit = self.field.audit

        def heard(action, **facts):
            self.audited.append((action, facts))
            audit(action, **facts)
            if action in self.on:
                self.on.pop(action)()
        self.field.audit = heard
        self.client = signed_in(app, "access").client
        self.wire = []
        straight = self.client.open

        def heard_back(*args, **more):
            reply = straight(*args, **more)
            path = reply.request.path
            # The older page shows a new code once, in the reply that makes it.
            if not path.startswith("/api/gate/"):
                self.wire.append((reply.status_code, str(reply.headers),
                                  reply.get_data(as_text=True)))
            return reply
        self.client.open = heard_back

    def page(self):
        return Bench(self.client, "access")

    def read(self):
        reply = self.page().send("gate.read")
        assert reply.state == "done", reply
        return reply.result

    def drives(self):
        reply = self.page().send("gate.drives")
        assert reply.state == "done", reply
        return reply.result

    def offers(self):
        """Every change the two panels offer now, by name."""
        found = {name: self.read()[name] for name in LISTED}
        for row in self.drives()["drives"]:
            found["key"] = row["make"]
        return {name: offer for name, offer in found.items() if offer and not offer["blocked"]}

    def answer(self):
        """What its owner gives before a change: nothing where the key in its drive answers."""
        state = access_gate.gate_state()
        alone = state["has_key"] and (state["policy"] == "key" or not state["has_password"])
        return "" if alone else self.password

    def press(self, name, *, new="p-next", **how):
        offer = self.offers()[name]
        given = {} if "current" in offer["fixed"] else {"current": how.pop("current", self.answer())}
        if name in ("password", "alone"):
            given |= {"new": new, "again": how.pop("again", new)}
        done = self.page().send(offer, **given, **how)
        if done.state == "done":
            if name in ("password", "alone"):
                self.password = new
            if name == "remove":
                self.password = self.code = None
        return done

    def route(self, path, **body):
        """A change made in the older page."""
        with self.client.session_transaction() as session:
            token = session["csrf"]
        answer = self.client.post("/api/gate/" + path, json=body, headers={HDR: token})
        assert answer.status_code == 200, answer.get_json()
        return answer.get_json()

    def make_code(self):
        self.code = self.route("recovery-code", current=self.answer())["code"]
        self.route("recovery-code/confirm", code=self.code)

    def keep_a_note(self):
        access_gate.get_current_vault().set("note", NOTE)
        self.noted = True

    def start(self, typed=None):
        """The app is closed and started again, and *typed* is given. True when it starts."""
        access_gate.revoke_current_vault()
        granted, opened = self.home.unlock(typed)
        access_gate._CURRENT_VAULT = opened
        access_gate._UNLOCKED_WITH_RECOVERY = granted and typed is not None and typed == self.code
        if opened is None:
            return granted and not vault.exists()
        return granted and (not self.noted or opened.get("note") == NOTE)

    def take_the_stick_out(self):
        self.monkeypatch.setattr(pk, "list_removable_drives", lambda: [])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", None)
    monkeypatch.setattr(access_gate, "_UNLOCKED_WITH_RECOVERY", False)
    return GateHome.make(tmp_path, monkeypatch)


@pytest.fixture
def desk(home, monkeypatch):
    with workspace_app() as app:
        yield Desk(app, home, monkeypatch)


def password(desk):
    assert desk.press("password", new="p-first").state == "done"
    desk.keep_a_note()


def key(desk):
    assert desk.press("key").state == "done"
    desk.keep_a_note()


def either(desk):
    password(desk)
    assert desk.press("key").state == "done"


def either_from_the_key(desk):
    key(desk)
    assert desk.press("password", new="p-first").state == "done"


def asks(policy):
    def build(desk):
        either(desk)
        desk.make_code()
        desk.route("policy", policy=policy, current=desk.password)
    return build


def together_without_a_code(desk):
    asks("both")(desk)
    desk.route("recovery-code/remove", current=desk.password, without_code="yes")
    desk.code = None


def removed(desk):
    password(desk)
    assert desk.press("remove").state == "done"


def with_a_code(desk):
    password(desk)
    desk.make_code()


def after_a_start_with_the_code(desk):
    asks("both")(desk)
    desk.take_the_stick_out()
    assert desk.start(desk.code)


PERMISSIONS = "Kept, and the app opens it by itself. Only this account's file permissions protect it."
OFF = "Off. The app starts without asking."
STATES = {
    "nothing set": (lambda desk: None, OFF,
                    "None yet. The first password or key makes it.", {"password", "key"}),
    "gate removed": (removed, OFF, PERMISSIONS, {"password", "key"}),
    "password": (password, "On. A start asks for the password.", "Opens with the password.",
                 {"password", "key", "remove"}),
    "password and code": (with_a_code, "On. A start asks for the password.",
                          "Opens with the password, or with the recovery code.",
                          {"password", "key", "remove"}),
    "key": (key, "On. A start asks for the key {key}.", "Opens with the key.",
            {"password", "key", "remove"}),
    "either": (either, "On. A start asks for the password or the key {key}.", "Opens with either.",
               {"password", "key", "remove"}),
    "either, the key first": (either_from_the_key,
                              "On. A start asks for the password or the key {key}.",
                              "Opens with either.", {"password", "key", "remove"}),
    "password asked": (asks("password"), "On. A start asks for the password.",
                       "Opens with the password, or with the recovery code.",
                       {"password", "key", "remove"}),
    "key asked": (asks("key"), "On. A start asks for the key {key}.",
                  "Opens with the key, or with the recovery code.", {"password", "key", "remove"}),
    "together": (asks("both"), "On. A start asks for the password and the key {key} together.",
                 "Opens only with both together, or with the recovery code.",
                 {"password", "key", "remove"}),
    "together, no code": (
        together_without_a_code, "On. A start asks for the password and the key {key} together.",
        "Opens only with both together. There is no recovery code: lose the password or the key and "
        "everything in it is gone for good.", {"password", "key", "remove"}),
}
CHANGES = [(state, name) for state, (_, _, _, offers) in STATES.items() for name in sorted(offers)]


@pytest.mark.parametrize("name", STATES)
def test_each_state_has_its_words_and_exactly_its_offers(desk, name):
    build, gate, kept, offers = STATES[name]
    build(desk)
    shown = desk.read()
    assert shown["gate"] == gate.format(key=access_gate.gate_state()["key_id"])
    assert shown["vault"] == kept
    assert set(desk.offers()) == offers and shown["notes"] == []
    assert bool(shown["proof"]) == ("remove" in offers)
    drives = desk.drives()
    assert drives["notes"] == [] and [row["drive"] for row in drives["drives"]] == ["stick"]


def test_offers_name_what_they_do(desk):
    assert (desk.offers()["password"]["label"], desk.offers()["key"]["label"]) == (
        "Set a password", "Make a key")
    assert desk.offers()["password"]["fixed"] == {"act": "set", "current": ""}
    either(desk)
    assert (desk.offers()["password"]["label"], desk.offers()["key"]["label"]) == (
        "Change the password", "Make a new key")
    assert desk.offers()["password"]["fixed"] == {"act": "set"}


@pytest.mark.parametrize("state, name", CHANGES)
def test_every_offer_is_taken_and_its_owner_still_gets_in(desk, state, name):
    """The state a change leaves is a state of the table again, so this covers any sequence."""
    STATES[state][0](desk)
    done = desk.press(name)
    assert done.state == "done", done
    assert "Nothing was changed" not in done.result["words"]

    words = desk.read()
    assert words["gate"].startswith("Off." if name == "remove" else "On."), words
    code, typed = desk.code, None if name == "remove" else desk.answer() or None
    if not desk.noted:
        desk.keep_a_note()
    assert desk.start(typed), "what its owner holds no longer opens the app and the vault"
    if code:
        assert desk.start(code), "the code no longer opens the app and the vault"


@pytest.mark.parametrize("build, second", [(password, "key"), (key, "password")])
def test_a_second_factor_leaves_either_one_enough(desk, build, second):
    build(desk)
    done = desk.press(second)
    assert "After this: A start asks for the password or the" in done.review
    assert desk.start(desk.password), "the password alone no longer opens the app"
    desk.password = "p-next" if second == "password" else desk.password
    assert desk.start(None), "the key alone no longer opens the app"
    desk.take_the_stick_out()
    assert desk.start(desk.password), "a lost stick shuts its owner out"


def test_after_a_start_with_the_code_the_password_can_be_the_only_thing_asked(desk):
    after_a_start_with_the_code(desk)
    shown = desk.read()
    assert shown["notes"] == [
        "This start was opened with the recovery code. If you have not set a new password or made a "
        "new key since, do it now."]
    refused = desk.press("password", current=desk.code)
    assert (refused.code, refused.reason) == ("invalid", app_gate.NEEDS_KEY)

    done = desk.press("alone", current=desk.code)
    assert done.state == "done", done
    assert "After this: A start asks for the password.\n" in done.review
    assert "The key no longer opens the app or the vault. The recovery code still does." in done.review
    assert desk.start(desk.password) and desk.start(desk.code)
    assert "alone" not in desk.offers()


# What a review and a result say.

def notes_of(review):
    return review.split("\n\n", 1)[1].split("\n")


def test_the_reviews_say_what_could_be_lost(desk):
    lost = "Lose the {} without a recovery code or a {}, and everything in the vault is gone for good."
    first = desk.press("password", new="p-first")
    assert notes_of(first.review) == [
        "After this: A start asks for the password.",
        "It makes the vault. " + lost.format("password", "key"),
        "It is short. Whoever has a copy of the app's files can try short passwords without waiting."]
    assert first.result["words"] == "The password is set."
    desk.keep_a_note()
    assert notes_of(desk.press("password", new="long enough").review) == [
        "After this: A start asks for the password.",
        "The old password stops working. A copy of the app's files made before still opens with it."]

    made = desk.press("key")
    old = access_gate.gate_state()["key_id"]
    writes = ("Writes a key file to stick. Whoever has the file or a copy of it has the key. A copy "
              "on a second stick is a spare.")
    assert notes_of(made.review) == [
        "After this: A start asks for the password or the new key.", writes]
    assert made.result["words"] == (
        f"The key {old} is on stick. Take it out and keep it apart from this computer.")
    assert notes_of(desk.press("key").review)[-1] == f"The key {old} and every copy of it stop working."

    gone = desk.press("remove")
    assert notes_of(gone.review) == [
        "Removes the password, the key, the recovery code and the wipe. A start asks for nothing. The "
        "vault is kept and the app opens it by itself, so whoever can read this account's files can "
        "read what it holds."]
    assert gone.result["words"] == "The gate is removed."
    assert notes_of(desk.press("password", new="long enough").review)[1] == (
        "The app no longer opens the vault by itself. " + lost.format("password", "key"))


def test_a_new_password_beside_the_key_alone_says_that_a_start_asks_for_the_key(desk):
    asks("key")(desk)
    done = desk.press("password", new="long enough")
    assert notes_of(done.review)[0] == (
        f"After this: A start asks for the key {access_gate.gate_state()['key_id']}.")
    assert desk.read()["vault"].endswith("It still opens with the password alone too.")


@pytest.mark.parametrize("build, wanted", [
    (password, "Type the current password."),
    (with_a_code, "Type the current password or the recovery code."),
    (key, "Put the key in its drive and leave the field empty."),
    (either, "Type the current password. Or put the key in its drive and leave the field empty."),
    (asks("password"), "Type the current password or the recovery code."),
    (asks("key"), "Put the key in its drive and leave the field empty. Or type the recovery code."),
    (asks("both"), "Type the current password with the key in its drive. Or type the recovery "
                   "code.")])
def test_the_proof_that_is_asked_is_the_one_the_gate_takes(desk, build, wanted):
    build(desk)
    proof = desk.read()["proof"]
    assert " ".join(proof).startswith(wanted + " A wrong answer counts: after five in a row")
    assert ("A new password also needs the key" in proof[-1]) == (
        access_gate.gate_state()["vault_factors"].count("both") == 1)


# What a mistake costs.

def test_a_mistake_in_a_field_is_no_attempt(desk):
    asks("both")(desk)
    before = desk.home.everything()
    slip = desk.press("password", again="p-nxet")
    assert (slip.code, slip.field, slip.reason) == (
        "invalid", "again", "The two passwords are not the same.")
    empty = desk.press("key", current="")
    assert (empty.code, empty.field, empty.reason) == ("invalid", "current", app_gate.NEEDS_PASSWORD)
    desk.take_the_stick_out()
    out = desk.press("password", current=desk.password)
    assert (out.code, out.reason) == ("invalid", app_gate.NEEDS_KEY)
    assert slip.review == empty.review == out.review == ""
    assert desk.home.everything() == before


def test_a_wrong_answer_counts_once_also_where_two_changes_are_made(desk):
    password(desk)
    for name in ("key", "password", "remove"):
        before = json.loads(desk.home.gate_file.read_text("utf-8")).get("failed_attempts", 0)
        wrong = desk.press(name, current="not it")
        assert (wrong.code, wrong.field, wrong.reason) == (
            "denied", "current", "That did not pass the gate. Nothing was changed.")
        held = json.loads(desk.home.gate_file.read_text("utf-8"))
        assert held["failed_attempts"] == before + 1 and not held.get("wipe_failures")
    nothing = desk.press("remove", current="")
    assert nothing.reason == "Type the current admin password."
    assert json.loads(desk.home.gate_file.read_text("utf-8"))["failed_attempts"] == before + 1
    assert desk.start("p-first")


def test_a_cancelled_review_changes_and_counts_nothing(desk):
    password(desk)
    before = desk.home.everything()
    assert desk.press("password", current="not it", confirm=False).review
    assert desk.home.everything() == before


# Who may change it, and what a person is told who cannot.

def test_a_cooldown_only_shows_and_says_when_it_ends(desk, monkeypatch):
    password(desk)
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 5)
    for _ in range(4):
        assert desk.press("remove", current="not it").reason.startswith("That did not pass")
    fifth = desk.press("remove", current="not it")
    assert fifth.code == "denied" and fifth.reason in (
        "No answer is taken for 30 more seconds. Nothing was changed.",
        "No answer is taken for 29 more seconds. Nothing was changed.")

    shown, drives = desk.read(), desk.drives()
    assert desk.offers() == {} and shown["proof"] == []
    assert shown["gate"] == "On. A start asks for the password."
    for notes in (shown["notes"], drives["notes"]):
        assert len(notes) == 1 and notes[0].startswith("No answer is taken for ")
        assert notes[0].endswith("The rest comes back by itself.")

    later = pk._now() + 31
    monkeypatch.setattr(pk, "_now", lambda: later)
    assert set(desk.offers()) == {"password", "key", "remove"} and desk.read()["notes"] == []


def test_a_vault_that_is_closed_in_this_run_only_shows_and_names_both_ways_on(desk):
    password(desk)
    access_gate.revoke_current_vault()
    shown, drives = desk.read(), desk.drives()
    assert desk.offers() == {}
    assert shown["notes"] == drives["notes"] == [
        "The vault is not open in this run, so the workspace only shows, and starts nothing. STOP ALL "
        "still works. Close the app and start it again with what the vault opens with. "
        "The older Settings page can still change or remove the gate, under Access Gate."]
    # The older way that is named does work.
    desk.route("remove", current="p-first")
    assert set(desk.offers()) == {"password", "key"}


def test_a_first_password_where_no_vault_can_be_made_leaves_a_way_back(desk, monkeypatch):
    def none(*_args, **_kwargs):
        raise StorageUnavailable("no lock here")
    monkeypatch.setattr(vault, "set_factor", none)
    done = desk.press("password", new="p-first")
    assert done.state == "done" and done.result["words"] == (
        "The password is set. The vault could not be opened now. It opens at the next start.")
    shown = desk.read()
    assert shown["vault"] == "None so far. A start tries to make it." and desk.offers() == {}
    assert shown["notes"][0].startswith("There is no vault, so the workspace only shows")
    desk.route("remove", current="p-first")
    assert set(desk.offers()) == {"password", "key"}


def test_a_gate_whose_vault_is_kept_shut_warns_and_still_offers(desk):
    removed(desk)
    access_gate.revoke_current_vault()
    assert desk.read()["notes"] == [
        "The vault is not open in this run. A change tries to open it with what you give. If that "
        "fails, nothing is changed."]
    assert desk.press("password", new="p-again").state == "done"
    assert desk.start("p-again")


@pytest.mark.parametrize("how", ["another computer", "forwarded", "a foreign Host"])
def test_another_computer_sees_the_state_and_no_offer_and_no_drive(desk, how):
    password(desk)
    offer, path = desk.offers()["password"], str(desk.home.stick)
    before = desk.home.everything()
    if how == "another computer":
        desk.client.environ_base["REMOTE_ADDR"] = "192.168.1.50"
    elif how == "forwarded":
        desk.client.environ_base["HTTP_X_FORWARDED_FOR"] = "203.0.113.9"
    else:
        for cookie in list(desk.client._cookies.values()):
            desk.client.set_cookie(cookie.key, cookie.value, domain="gate.example")
        straight = desk.client.open
        desk.client.open = lambda *args, **more: straight(
            *args, **more, base_url="http://gate.example")
    shown = desk.read()
    assert shown["gate"] == "On. A start asks for the password." and shown["proof"] == []
    assert {shown[name] for name in LISTED} == {None}
    assert shown["notes"][0].startswith("The access gate is changed only at this computer")
    drives = desk.page().send("gate.drives")
    assert (drives.state, drives.code) == ("refused", "denied") and path not in json.dumps(
        drives.reason)
    sent = desk.page().send(offer, new="p-next", again="p-next", current="not it")
    assert sent.state == "refused" and desk.home.everything() == before


def test_an_app_open_to_the_network_offers_nothing(desk):
    desk.field.local_only = False
    assert desk.read()["notes"][0].startswith("The access gate is changed only at this computer")
    assert {desk.read()[name] for name in LISTED} == {None}


def test_a_request_with_no_token_changes_nothing(desk):
    page = desk.page()
    page.csrf = "wrong"
    done = page.send({"$offer": "gate.password", "fixed": {"act": "set", "current": ""}},
                     new="p-first", again="p-first")
    assert done.state != "done" and not pk.is_configured()


# States nobody can change from here.

def test_settings_that_cannot_be_read_offer_nothing(desk):
    password(desk)
    desk.home.gate_file.write_text("{", encoding="utf-8")
    shown, drives = desk.read(), desk.drives()
    assert shown["gate"] == app_gate.UNREADABLE and shown["vault"] is None and desk.offers() == {}
    assert drives["notes"] == [app_gate.UNREADABLE]


@pytest.mark.parametrize("build", [password, removed])
def test_a_damaged_vault_says_on_both_panels_why_nothing_starts_and_what_helps(desk, build):
    build(desk)
    vault._hdr_path().write_text("{", encoding="utf-8")
    shown, drives = desk.read(), desk.drives()
    assert shown["vault"] is None and desk.offers() == {}
    assert shown["notes"] == drives["notes"] == [
        "The vault cannot be read, so the workspace only shows, and starts nothing. STOP ALL still "
        "works. The app keeps no repair copy. If you have a matching backup of the vault's header "
        "and data, close the app and put them back."]


def test_a_vault_that_nothing_opens_offers_nothing(desk):
    password(desk)
    desk.home.gate_file.unlink()
    shown = desk.read()
    assert shown["gate"] == ("Off, but the next start will be refused. Close the app and start it "
                             "with --recover-gate.")
    assert shown["vault"] == "Closed." and desk.offers() == {} and shown["notes"] == []
    sent = desk.page().send({"$offer": "gate.password", "fixed": {"act": "set", "current": ""}},
                            new="p-next", again="p-next")
    assert sent.code == "conflict" and sent.reason.endswith("Nothing was changed.")


def test_a_wiped_copy_says_so_in_the_words_a_start_uses(desk):
    password(desk)
    pk.set_wipe_on_failures(3)
    for _ in range(3):
        assert not desk.home.unlock("not it")[0]
    access_gate.revoke_current_vault()
    shown = desk.read()
    assert shown["gate"] == access_gate.after_a_wipe() != "" and desk.offers() == {}
    assert desk.drives()["notes"] == [access_gate.after_a_wipe()]


def test_a_change_that_was_cut_short_is_said(desk):
    password(desk)
    vault.current = access_gate.get_current_vault()
    access_gate.get_current_vault().stage("password", b"p-next")
    assert desk.read()["notes"] == [
        "A change was cut short. The next start finishes or undoes it."]


# The drives.

def test_what_each_drive_is_and_a_file_of_another_gate_is_not_written_over(desk, tmp_path,
                                                                          monkeypatch):
    empty, other, inside = (tmp_path / name for name in ("empty", "other", "inside"))
    for folder in (empty, other, inside):
        folder.mkdir()
    key(desk)
    (other / pk.KEY_FILENAME).write_text(json.dumps({"secret": "ab" * 32}), encoding="utf-8")
    kept = (other / pk.KEY_FILENAME).read_bytes()
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [desk.home.stick, empty, other])
    monkeypatch.setattr(pk, "list_fixed_key_drives", lambda: [inside])

    shown = desk.drives()
    rows = {row["drive"]: row for row in shown["drives"]}
    assert {name: row["holds"] for name, row in rows.items()} == {
        "stick": "Holds this gate's key", "empty": "Removable", "other": "Holds another key file",
        "inside": "Reports as built in"}
    assert shown["says"] == f"The key {access_gate.gate_state()['key_id']} is in stick."
    assert shown["notes"] == [pk.FIXED_NOTE]
    assert rows["other"]["make"]["blocked"] == app_gate.FOREIGN
    sent = desk.page().send(rows["other"]["make"], current="")
    assert (sent.code, sent.reason) == ("conflict", app_gate.FOREIGN)
    assert (other / pk.KEY_FILENAME).read_bytes() == kept
    review = desk.page().send(rows["inside"]["make"], current="", confirm=False).review
    assert notes_of(review)[-1] == pk.FIXED_NOTE


def test_no_drive_and_a_drive_that_is_gone(desk):
    offer = desk.offers()["key"]
    desk.take_the_stick_out()
    gone = desk.page().send(offer)
    assert gone.code == "missing" and "Nothing was changed" in gone.reason
    assert desk.drives() == {"says": "No key is made.", "drives": [], "notes": []}
    key_id = "The key {} is not in."
    desk.monkeypatch.setattr(pk, "list_removable_drives", lambda: [desk.home.stick])
    key(desk)
    desk.take_the_stick_out()
    assert desk.drives()["says"] == key_id.format(access_gate.gate_state()["key_id"])


# What a failed write is called.

@pytest.mark.parametrize("name", ["password", "key"])
def test_a_gate_file_that_cannot_be_written_changes_nothing_and_says_so(desk, monkeypatch, name):
    def refused(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", str(desk.home.gate_file))
    monkeypatch.setattr(pk, "save_config", refused)
    done = desk.press(name)
    assert (done.state, done.code) == ("refused", "unavailable")
    assert done.reason == "It could not be written. Nothing was changed." + (
        " Look at the stick: it may be out, full or read-only." if name == "key" else "")
    assert not pk.is_configured() and list(desk.home.stick.iterdir()) == []


def test_a_change_whose_end_is_not_known_is_not_called_a_failure(desk, monkeypatch):
    password(desk)
    note = audit_trail.note

    def lost(action, *args, **kwargs):
        note(action, *args, **kwargs)
        if action == "access_gate_password_set":
            raise OSError("the log is full")
    monkeypatch.setattr(audit_trail, "note", lost)
    done = desk.press("password")
    assert done.state == "unknown" and "Nothing was changed" not in done.reason
    assert desk.start("p-next")


def test_a_change_the_vault_has_yet_to_follow_is_a_result(desk, monkeypatch):
    password(desk)

    def busy(*_args, **_kwargs):
        raise StorageUnavailable("busy")
    monkeypatch.setattr(gate_admin, "_finish", busy)
    done = desk.press("password")
    assert done.state == "done" and done.result["words"].startswith("The gate has the new password.")
    monkeypatch.undo()


def standing(desk):
    """The factors the gate takes and every key file on the stick. The policy is left out: while
    a gate has one factor its policy asks for nothing else, and it is written before a second."""
    cfg = pk.load_config()
    return ({name: cfg.get(name) for name in ("password", "key", "key_next", "recovery", "open")},
            {path.name: path.read_bytes() for path in desk.home.stick.iterdir()})


NOT_TAKEN = "but the last step at the gate was refused."


def assert_the_key_is_as_said(said, stood):
    """A key that is said to be made is the gate's, its file is on the stick, and the old one is
    out. A key the gate has not taken is said to be that."""
    cfg = pk.load_config()
    (made, secret), = pk.present_key_files()
    assert made in said
    if (cfg.get("key") or {}).get("key_id") != made:
        assert NOT_TAKEN in said, said
        return
    assert NOT_TAKEN not in said and pk._check_verifier(secret, cfg["key"]), said
    old = json.loads(stood[1].get(pk.KEY_FILENAME, b"{}")).get("secret")
    if old:
        assert not any(pk._check_verifier(bytes.fromhex(old), cfg[slot])
                       for slot in ("key", "key_next") if cfg.get(slot))


def assert_reply_is_true(desk, name, told, had, stood):
    """What the page was told of a change, held against what stands and opens the app now.
    *stood* is :func:`standing` from just before it."""
    said = told.result["words"] if told.state == "done" else told.reason
    if told.state == "unknown":
        assert "Nothing was changed" not in said
        assert any(desk.start(way) for way in (None, had, "p-next"))
    elif told.state == "done":
        assert "Nothing was changed" not in said
        if name == "key":
            assert_the_key_is_as_said(said, stood)
        # A vault behind a gate that asks for nothing: the app does not start.
        shut = not pk.is_configured() and vault.exists() and pk.open_secret() is None
        assert shut == ("the next start will be refused" in said), said
        way = {"password": "p-next", "remove": None}.get(name, had)
        assert desk.start(way), said
        assert pk.is_configured() == (name != "remove"), said
    else:
        # The second is the older route's: a slot of the vault may wait, and the gate is as it was.
        assert "Nothing was changed" in said or "still has its prior policy" in said, said
        assert standing(desk) == stood, said
        assert desk.start(had) or not vault.exists(), said


@contextlib.contextmanager
def refused_at_write(number, monkeypatch):
    """The *number*-th write of the gate, the vault or the stick is refused, as when the stick
    is pulled or another program holds the file. The ones after it go through. Yields how many
    were asked for."""
    asked = [0]

    def counted(real):
        def write(*args, **kwargs):
            asked[0] += 1
            if asked[0] == number:
                raise PermissionError(13, "Permission denied")
            return real(*args, **kwargs)
        return write
    with monkeypatch.context() as patch:
        for owner, writer in ((pk, "save_config"), (vault, "_save_hdr"),
                              (pk, "stage_key_file"), (pk, "commit_key_file")):
            patch.setattr(owner, writer, counted(getattr(owner, writer)))
        yield asked


CUT = [(lambda desk: None, "password"), (lambda desk: None, "key"), (password, "password"),
       (password, "key"), (key, "key"), (key, "password"), (password, "remove"),
       (asks("both"), "key")]


@pytest.mark.parametrize("build, name", CUT)
def test_the_reply_to_a_change_refused_at_any_write_is_true(desk, monkeypatch, tmp_path, build,
                                                            name):
    build(desk)
    desk.field.limited = lambda: False
    had, code = desk.password, desk.code
    before = tmp_path / "before"
    for folder in ("state", "stick"):
        shutil.copytree(tmp_path / folder, before / folder)
    for write in range(1, 40):
        put_back(desk, tmp_path, before)
        desk.password, desk.code = had, code
        assert desk.start(had) or not vault.exists()
        stood = standing(desk)
        with refused_at_write(write, monkeypatch) as asked:
            told = desk.press(name)
        assert_reply_is_true(desk, name, told, had, stood)
        if asked[0] < write:
            break
    else:
        raise AssertionError("the change never ended")
    assert write > 1


@pytest.mark.parametrize("build, way_on", [
    (lambda desk: None, "Off, but the next start will be refused. Close the app and start it with "
                        "--recover-gate."),
    (password, "Until it is taken, a start asks for what it asked before. Make a new key again."),
    (key, "Until it is taken, a start asks for what it asked before. Make a new key again."),
    (removed, "Until it is taken, a start asks for what it asked before. Make a new key again.")])
def test_a_key_the_gate_has_not_taken_is_not_called_made(desk, monkeypatch, build, way_on):
    build(desk)

    def refused():
        raise PermissionError(13, "Permission denied")
    with monkeypatch.context() as patch:
        patch.setattr(pk, "promote_key_verifier", refused)
        told = desk.press("key")
    (made, _), = pk.present_key_files()
    assert told.state == "done"
    assert told.result["words"] == f"The key {made} is on stick, {NOT_TAKEN} {way_on}"
    if "recover-gate" in way_on:
        assert desk.offers() == {} and way_on in desk.read()["gate"]
        assert not access_gate.enforce(None) and "--recover-gate" in access_gate.why_refused()
        return
    again = desk.press("key")
    assert NOT_TAKEN not in again.result["words"]
    assert access_gate.gate_state()["key_id"] in again.result["words"]


def put_back(desk, tmp_path, before):
    """The gate, the vault and the stick as they were copied to *before*."""
    for folder in ("state", "stick"):
        shutil.copytree(before / folder, tmp_path / folder, dirs_exist_ok=True)
        for path in (tmp_path / folder).iterdir():
            if not (before / folder / path.name).exists():
                path.unlink()


@pytest.mark.parametrize("build, name", CUT)
def test_a_change_that_is_cut_off_at_any_write_leaves_a_way_in(desk, monkeypatch, tmp_path, build,
                                                              name):
    build(desk)
    # The presses of many days, in a second.
    desk.field.limited = lambda: False
    had, code = desk.password, desk.code
    before = tmp_path / "before"
    for folder in ("state", "stick"):
        shutil.copytree(tmp_path / folder, before / folder)
    for write in range(1, 40):
        put_back(desk, tmp_path, before)
        desk.password, desk.code = had, code
        assert desk.start(had) or not vault.exists()
        told, stood = None, standing(desk)
        with dies_at_write(write, monkeypatch) as made, contextlib.suppress(Died):
            told = desk.press(name)
        if told is None:
            last = desk.page().unseen()[-1]
            assert (last["state"], last["reason"]) == ("unknown", envelope.UNKNOWN)
        else:
            assert_reply_is_true(desk, name, told, had, stood)
        ways = [None, had, "p-next", code]
        assert any(desk.start(way) for way in ways), f"cut off before write {write}: nobody gets in"
        if made[0] < write - 1:
            break
    else:
        raise AssertionError("the change never ended")
    assert write > 1


# Two windows, and what is kept.

@pytest.mark.parametrize("name, late", [
    ("password", {"new": "p-older"}), ("remove", {"new": "p-older"}), ("key", {"new": "p-older"})])
def test_a_change_in_the_older_page_ends_the_review(desk, name, late):
    password(desk)
    desk.on["workspace_review"] = lambda: desk.route("password", current="p-first", **late)
    done = desk.press(name)
    assert done.review and done.state == "refused" and done.reason in STALE
    assert desk.start("p-older")


def other_code(code):
    """The code with a slip in it: two neighbours that differ changed places."""
    at = next(i for i in range(len(code) - 1)
              if code[i] != code[i + 1] and "-" not in code[i:i + 2])
    return code[:at] + code[at + 1] + code[at] + code[at + 2:]


@pytest.fixture
def surfaces(desk, caplog):
    """Everything the server says or keeps, by the place it is in."""
    caplog.set_level(logging.DEBUG)
    diagnostics.install_ring_handler().clear()
    desk.wire.clear()

    def read():
        with desk.client.session_transaction() as session:
            token = session["csrf"]
        inbox = json.dumps(desk.page().unseen())
        made = desk.client.post("/api/diagnostics", json={"note": "", "logs": "this_run"},
                                headers={HDR: token})
        assert made.status_code == 200, made.get_json()
        wire = list(desk.wire)
        lines = logging.Formatter("%(name)s %(levelname)s %(message)s")
        return {"replies": "\n".join(body for _, _, body in wire),
                "headers": "\n".join(headers for _, headers, _ in wire),
                "reviews": "\n".join(body for status, _, body in wire if status == 428),
                "errors": "\n".join(body for status, _, body in wire
                                    if status >= 400 and status != 428),
                "app log": "\n".join(lines.format(record) for record in caplog.records),
                "activity record": json.dumps([desk.audited, desk.home.recorded()], default=str),
                "diagnostic report": made.get_json()["text"], "outcome inbox": inbox}
    yield read
    ring = diagnostics.get_ring_handler()
    ring.clear()
    logging.getLogger().removeHandler(ring)


def holding(places, *words):
    return {place for place, text in places.items() if any(word in text for word in words)}


CONTROLS = {"replies": "The password is set.", "headers": "application/json",
            "reviews": "After this: ", "errors": "That did not pass the gate.",
            "app log": "The gate's route failed.", "activity record": "access_gate_password_set",
            "diagnostic report": "The gate's route failed.", "outcome inbox": "gate.password"}


def test_no_secret_is_in_anything_the_server_says_or_keeps(desk, surfaces, monkeypatch):
    # Every group holds a letter that no number, digest or name of this app can hold.
    letters = cycle("QZ7X4VWK")
    monkeypatch.setattr(recovery_code, "secrets", SimpleNamespace(choice=lambda _: next(letters)))
    old, new = "marker-old-password-1", "marker-new-password-2"
    first = desk.press("password", new=old)
    desk.keep_a_note()
    desk.make_code()
    sends = [first, desk.press("remove", current=other_code(desk.code)),
             desk.press("password", new=new, current="marker-wrong-password"),
             desk.press("password", new=new, again="marker-other-password"),
             desk.press("password", new=new, current=desk.code), desk.press("key")]

    def broken(*_args, **_kwargs):
        raise OSError(f"{old} {new} marker-in-the-error")
    with monkeypatch.context() as patch:
        patch.setattr(gate_admin, "change_password", broken)
        sends.append(desk.press("password", new="marker-late-password", current=new))
        patch.setattr(gate_admin, "enroll_key", broken)
        sends.append(desk.press("key", current=new))
    assert [send.state for send in sends] == [
        "done", *["refused"] * 3, "done", "done", "refused", "refused"]

    secret = json.loads((desk.home.stick / pk.KEY_FILENAME).read_text("utf-8"))["secret"]
    words = ("marker", desk.code, desk.code.replace("-", ""), secret, *desk.code.split("-"))
    places = surfaces()
    for word in words:
        assert holding(places, word) == set(), f"a secret of {len(word)} characters was said"
    assert {place for place, control in CONTROLS.items() if control in places[place]} == set(places)


def _in_a_header(desk, patch, word):
    def add(reply):
        reply.headers["X-Planted"] = word
        return reply
    patch.setitem(desk.app.after_request_funcs, None,
                  [*desk.app.after_request_funcs.get(None, []), add])


def _in_a_traceback(desk, patch, word):
    try:
        raise OSError(word)
    except OSError:
        app_gate.log.exception("planted")


def _refused_with(name):
    def plant(desk, patch, word):
        def refuse(*_args, **_kwargs):
            raise app_gate.Refused("conflict", word)
        patch.setattr(app_gate, name, refuse)
    return plant


PLANTS = {
    "replies": lambda desk, patch, word: patch.setattr(
        app_gate, "_said", lambda *_: app_gate.Said(word)),
    "headers": _in_a_header,
    "reviews": lambda desk, patch, word: patch.setattr(app_gate, "_after", lambda *_, **__: word),
    "errors": _refused_with("_now"),
    "app log": _in_a_traceback,
    "activity record": lambda desk, patch, word: desk.field.audit("planted", words=word),
    "diagnostic report": _in_a_traceback,
    "outcome inbox": _refused_with("_send"),
}


@pytest.mark.parametrize("place", CONTROLS)
def test_the_search_finds_a_secret_put_into_each_place(desk, surfaces, monkeypatch, place):
    offer = desk.offers()["password"]
    PLANTS[place](desk, monkeypatch, "marker-planted")
    desk.page().send(offer, new="p-first", again="p-first")
    assert place in holding(surfaces(), "marker")


@pytest.mark.parametrize("typed, other", [("a", "z"), ("password", "qqqqqqqq"), ("invalid", "zzzzzzz")])
def test_a_password_that_is_a_word_of_the_page_changes_no_text(desk, typed, other):
    password(desk)
    texts = []
    for word in (typed, other):
        taken = desk.press("password", new=word)
        wrong = desk.press("password", current=word + "?", new=word)
        slip = desk.press("password", new=word, again=word + "?")
        texts.append([taken.review, taken.result, wrong.review, wrong.reason, slip.reason])
    assert texts[0] == texts[1]
