"""The Macros page, from its request to the files in a temporary folder."""

import hashlib
import json
import re
from functools import partial
from unittest.mock import patch

import pytest

from src.core import macro_recorder
from src.core.macro_catalog import MAX_FILE_BYTES
from src.security import secure_store, win_acl
from src.ui.web import macro_api
from src.ui.web.workspace.handlers import macros
from tests.test_macro_catalog import FakeVault, macro
from tests.workspace import test_dispatch
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.test_filefield import STAGE, headers

CHANGED = "This macro was changed somewhere else after you opened it. Nothing was saved."
SECRET = "correct horse battery"


class Sink:
    """The one activity record the views and the workspace write to."""

    def __init__(self):
        self.wrote = []

    def record(self, action, details):
        self.wrote.append((action, details))

    def record_repeat(self, action, details, *, source):
        self.wrote.append((action, details))


class Page:
    def __init__(self, app, folder, sink):
        self.app = app
        self.folder = folder
        self.sink = sink
        self.audited = sink.wrote
        self.bench = signed_in(app, "macros")

    def send(self, *args, **fields):
        return self.bench.send(*args, **fields)

    def put(self, body, stem):
        text = json.dumps({**body, "created_at": "2026-01-02T00:00:00+00:00"})
        (self.folder / f"{stem}.json").write_text(text, encoding="utf-8")

    def rows(self):
        reply = self.send("macros.list")
        assert reply.state == "done", reply
        return {row["id"]: row for row in reply.result["macros"]["rows"]}

    def held(self, stem):
        data = json.loads((self.folder / f"{stem}.json").read_text(encoding="utf-8"))
        data.pop("created_at")
        return data

    def names(self):
        return sorted(path.name for path in self.folder.glob("*.json") if path.name != ".seeded.json")

    def pick(self, data, name="shared.json"):
        reply = self.bench.client.post(
            STAGE, headers=headers(self.bench, "macros.import", name), data=data,
            content_type="application/octet-stream")
        return reply


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path))
    folder = tmp_path / "macros"
    monkeypatch.setattr(secure_store, "enabled", lambda: False)
    owned = win_acl.Protection("", True, False)
    sink = Sink()
    monkeypatch.setattr(test_dispatch, "create_app", partial(test_dispatch.create_app, audit=sink))
    with workspace_app() as app, patch.object(win_acl, "secure_dir", return_value=owned):
        yield Page(app, folder, sink)


def draft(name="AP scan", commands=("scanall", "stopscan"), **fields):
    return macro(name, commands, **fields)


def saves(page):
    return [action for action, _ in page.audited if action.startswith("macro_")]


def said(page):
    return json.dumps(page.audited, default=str)


def test_the_page_is_this_one_and_every_command_of_it_answers(page):
    boot = page.bench.boot
    assert "macros" not in boot["legacyPages"]
    assert "macros" not in boot["disconnected"]
    snapshot = page.bench.snapshot()
    own = {item["id"] for item in snapshot["commands"] if item["page"] == "macros"
           and item["id"].startswith("macros.")}
    assert own == {"macros.list", "macros.open", "macros.import", "macros.save", "macros.copy",
                   "macros.delete", "macros.record", "macros.keep", "macros.stop", "macros.runs",
                   "macros.reading", "macros.play", "macros.playLab", "macros.playIllegal",
                   "macros.playChange"}
    # The runs stand in the history pane, and only there.
    assert own & snapshot["disabled"].keys() == {"macros.runs"}, snapshot["disabled"]


def test_the_list_names_each_macro_what_was_left_out_and_where_a_new_one_goes(page):
    page.put(draft(commands=("scanap", "join {{NET}}"), description="Find them"), "ap_scan")
    page.put(draft("Loud", ("attack -t deauth",)), "loud")
    (page.folder / "broken.json").write_text("{not json", encoding="utf-8")
    result = page.send("macros.list").result
    rows = {row["id"]: row for row in result["macros"]["rows"]}
    scan = rows["plain:ap_scan"]
    assert (scan["name"], scan["steps"], scan["firmware"], scan["description"]) == (
        "AP scan", 2, "ESP32 Marauder", "Find them")
    assert scan["inputs"] == ["NET"] and scan["store"] == "plain"
    assert "Transmits" not in scan["marks"] and "Transmits" in rows["plain:loud"]["marks"]
    assert scan["open"]["fixed"] == {"entry": "plain:ap_scan"}
    assert scan["delete"]["fixed"].keys() == {"entry", "revision"}
    assert result["skipped"] == ["broken.json: The file is not valid JSON."]
    assert "plain files" in result["store"]
    assert result["recording"] is None
    assert {"name": "marauder", "label": "ESP32 Marauder"} in result["firmwares"]


def test_the_list_says_what_is_being_recorded(page, monkeypatch):
    monkeypatch.setattr(macro_recorder.MacroRecorder, "recording_status",
                        lambda self: {"port": "COM7", "steps": 1, "dropped": 2})
    assert page.send("macros.list").result["recording"] == "COM7, 1 step so far. 2 lines were left out."


def test_open_save_save_as_new_and_delete_keep_the_files_in_step(page):
    page.put(draft(), "ap_scan")
    opened = page.send(page.rows()["plain:ap_scan"]["open"]).result["macro"]
    assert opened["steps"] == draft()["steps"] and opened["entry"] == "plain:ap_scan"

    changed = draft(commands=("scanap", "stopscan", "list -a"))
    saved = page.send("macros.save", entry=opened["entry"], revision=opened["revision"], macro=changed)
    assert saved.state == "done", saved
    assert page.held("ap_scan") == changed
    assert "AP scan" in saved.review and "3 steps" in saved.review and "plain file" in saved.review
    assert saved.result["entry"] == "plain:ap_scan"
    assert saved.result["revision"] == page.send(
        "macros.open", entry="plain:ap_scan").result["macro"]["revision"]

    renamed = page.send("macros.save", entry="plain:ap_scan", revision=saved.result["revision"],
                        macro=draft("Evening"))
    assert renamed.result["entry"] == "plain:evening" and page.names() == ["evening.json"]

    copied = page.send("macros.copy", macro=draft("Second"))
    assert copied.state == "done" and "Second" in copied.review and "2 steps" in copied.review
    assert page.names() == ["evening.json", "second.json"]

    gone = page.send(page.rows()["plain:second"]["delete"])
    assert gone.state == "done", gone
    assert gone.result == {"entry": "plain:second"}
    assert "Second" in gone.review and "2 steps" in gone.review
    assert page.names() == ["evening.json"]
    assert saves(page) == ["macro_saved"] * 3 + ["macro_deleted"]


def test_only_the_read_a_save_offers_is_marked_as_its_stored_copy(page):
    page.put(draft(), "ap_scan")
    offer = page.rows()["plain:ap_scan"]["open"]
    opened = page.send(offer).result["macro"]
    assert offer["fixed"] == {"entry": "plain:ap_scan"} and opened["reading"] is False
    saved = page.send("macros.save", entry=opened["entry"], revision=opened["revision"],
                      macro=draft(commands=("scanap",)))
    copied = page.send("macros.copy", macro=draft("Second"))
    for reply in (saved, copied):
        offer, revision = reply.result["open"], reply.result["revision"]
        assert offer["fixed"] == {"entry": reply.result["entry"], "saved": revision}
        stored = page.send(offer).result["macro"]
        assert (stored["reading"], stored["revision"]) == (True, revision)
    picked = page.pick(json.dumps(draft("Shared")).encode())
    assert page.send("macros.import", file=picked.json["key"]).result["macro"]["reading"] is False


def test_an_empty_field_of_the_form_is_saved_as_empty_text(page):
    body = draft()
    body["description"] = None
    body["steps"][0]["expected_response"] = None
    assert page.send("macros.copy", macro=body).state == "done"
    assert page.held("ap_scan") == draft()


def test_a_macro_changed_meanwhile_is_neither_saved_over_nor_deleted(page):
    page.put(draft(), "ap_scan")
    row = page.rows()["plain:ap_scan"]
    old = page.send(row["open"]).result["macro"]["revision"]
    page.put(draft(commands=("list -a",)), "ap_scan")
    before = page.held("ap_scan")
    for reply in (page.send("macros.save", entry="plain:ap_scan", revision=old, macro=draft("Mine")),
                  page.send(row["delete"])):
        assert reply.state == "refused" and reply.code == "conflict"
        assert reply.reason.startswith(CHANGED)
    assert page.held("ap_scan") == before and page.names() == ["ap_scan.json"]
    assert saves(page) == []


def test_a_refusal_is_the_views_own_and_names_the_field(page):
    page.put(draft(), "ap_scan")
    taken = page.send("macros.copy", macro=draft())
    assert (taken.state, taken.code, taken.field) == ("refused", "conflict", "macro.name")
    assert taken.reason == "Another macro already uses this name. Choose a different one."
    body = draft("Other")
    body["steps"][1]["expected_response"] = "(" + SECRET
    pattern = page.send("macros.copy", macro=body)
    assert (pattern.state, pattern.field) == ("refused", "macro.steps.1.expected_response")
    assert pattern.reason.startswith("Step 2: ") and SECRET not in pattern.reason
    missing = page.send("macros.open", entry="plain:nothing")
    assert (missing.state, missing.code) == ("refused", "missing")
    assert missing.reason == "That macro no longer exists."
    assert page.send("macros.open", entry="plain:../secret").code == "invalid"
    assert page.names() == ["ap_scan.json"]


def test_a_name_outside_ascii_opens(page):
    page.put(draft("夜の調査"), "夜の調査")
    (row,) = page.rows().values()
    assert page.send(row["open"]).result["macro"]["name"] == "夜の調査"


def test_a_locked_encrypted_store_says_so_and_saves_nothing(page, monkeypatch):
    monkeypatch.setattr(secure_store, "enabled", lambda: True)
    monkeypatch.setattr(secure_store, "opened", lambda: False)
    assert page.send("macros.list").result["store"] == macro_api.LOCKED
    for id, fields in (("macros.copy", {"macro": draft()}),
                       ("macros.save", {"entry": "secure:ap_scan", "revision": "0" * 64,
                                        "macro": draft()}),
                       ("macros.open", {"entry": "secure:ap_scan"})):
        reply = page.send(id, **fields)
        assert (reply.state, reply.reason) == ("refused", macro_api.LOCKED), id
    assert page.names() == [] and saves(page) == []


def test_an_encrypted_macro_says_where_it_is_kept(page, monkeypatch):
    vault = FakeVault()
    monkeypatch.setattr(secure_store, "enabled", lambda: True)
    monkeypatch.setattr("src.security.access_gate.get_current_vault", lambda: vault)
    saved = page.send("macros.copy", macro=draft())
    assert saved.state == "done" and saved.result["entry"] == "secure:ap_scan"
    assert "encrypted" in saved.review and "plain" not in saved.review
    row = page.rows()["secure:ap_scan"]
    assert row["store"] == "secure"
    assert "encrypted" in page.send(row["delete"]).review
    assert page.rows() == {} and page.names() == []


def test_every_field_of_a_step_reaches_the_editor(page):
    body = draft("Timed", ("scanap", "stopscan"))
    body["steps"][0].update(delay_ms=1500, expected_response="^OK$")
    page.put(body, "timed")
    opened = page.send("macros.open", entry="plain:timed").result["macro"]
    picked = page.pick(json.dumps(body).encode())
    imported = page.send("macros.import", file=picked.json["key"]).result["macro"]
    assert opened["steps"] == imported["steps"] == body["steps"]


def switched_off(page, monkeypatch, when):
    """Encryption is on for the review. It goes off once the review is answered, or once the
    confirmed save is written to the record as started."""
    on = [True]
    vault = FakeVault()
    monkeypatch.setattr(secure_store, "enabled", lambda: on[0])
    monkeypatch.setattr("src.security.access_gate.get_current_vault", lambda: vault)
    write, post = page.sink.record, page.bench.client.post

    def record(action, details):
        write(action, details)
        if action == when:
            on[0] = False

    def answered(*args, **options):
        reply = post(*args, **options)
        if when == "reviewed" and reply.status_code == 428:
            on[0] = False
        return reply
    monkeypatch.setattr(page.sink, "record", record)
    monkeypatch.setattr(page.bench.client, "post", answered)


@pytest.mark.parametrize("when", ["reviewed", "workspace_started"])
def test_a_save_reviewed_as_encrypted_never_becomes_a_plain_file(page, monkeypatch, when):
    switched_off(page, monkeypatch, when)
    reply = page.send("macros.copy", macro=draft())
    assert "encrypted" in reply.review
    assert (reply.state, page.names(), saves(page)) == ("refused", [], []), reply


@pytest.mark.parametrize("bound", [True, False])
def test_the_review_names_the_store_the_decision_was_made_for(page, monkeypatch, bound):
    """The setting flips once the review's subject is chosen, and back once it is answered."""
    on = [bound]
    vault = FakeVault()
    monkeypatch.setattr(secure_store, "enabled", lambda: on[0])
    monkeypatch.setattr("src.security.access_gate.get_current_vault", lambda: vault)
    write, post = page.sink.record, page.bench.client.post

    def record(action, details):
        write(action, details)
        if action == "workspace_review":
            on[0] = not bound

    def answered(*args, **options):
        reply = post(*args, **options)
        if reply.status_code == 428:
            on[0] = bound
        return reply
    monkeypatch.setattr(page.sink, "record", record)
    monkeypatch.setattr(page.bench.client, "post", answered)
    reply = page.send("macros.copy", macro=draft())
    assert reply.state == "done", reply
    assert ("encrypted" in reply.review) is bound
    assert reply.result["entry"] == ("secure:ap_scan" if bound else "plain:ap_scan")
    assert page.names() == ([] if bound else ["ap_scan.json"])


def test_the_last_encrypted_file_going_does_not_turn_an_encrypted_save_plain(page, monkeypatch):
    vault = FakeVault()
    monkeypatch.setattr("src.security.access_gate.get_current_vault", lambda: vault)
    monkeypatch.setattr(secure_store, "enabled", lambda: True)
    page.send("macros.copy", macro=draft("Only"))
    # With no saved choice, the encrypted files there are decide it.
    monkeypatch.setattr(secure_store, "enabled", lambda: secure_store.policy() != "off")
    write = page.sink.record

    def record(action, details):
        write(action, details)
        if action == "workspace_started":
            secure_store.entry_path("macros", "only").unlink()
    monkeypatch.setattr(page.sink, "record", record)
    reply = page.send("macros.copy", macro=draft())
    assert "encrypted" in reply.review
    assert (reply.state, reply.code) == ("refused", "conflict"), reply
    assert reply.reason == ("Where new macros are kept has changed. Nothing was saved. "
                            "Review the save again.")
    assert page.names() == [] and saves(page) == ["macro_saved"]


def test_a_file_comes_into_the_editor_and_is_not_saved(page):
    picked = page.pick(json.dumps(draft("Shared", ("attack -t deauth",))).encode())
    reply = page.send("macros.import", file=picked.json["key"])
    assert reply.state == "done", reply
    got = reply.result["macro"]
    assert (got["name"], got["entry"], got["revision"]) == ("Shared", None, None)
    assert got["steps"][0]["command"] == "attack -t deauth"
    assert any("transmit" in note for note in got["notes"])
    assert page.names() == [] and saves(page) == []


@pytest.mark.parametrize("body, words", [
    (draft(description=f"password={SECRET}"),
     "Remove credentials from the macro details before importing it."),
    (draft(commands=(f"join -a 0 -p {SECRET}",)),
     "Replace credentials with {{NAME}} placeholders in the file before importing it."),
    ("not a macro", "The macro must be an object."),
])
def test_a_file_the_app_will_not_take_is_refused_in_its_words(page, body, words):
    picked = page.pick(json.dumps(body).encode())
    reply = page.send("macros.import", file=picked.json["key"])
    assert (reply.state, reply.reason, reply.field) == ("refused", words, "file")
    assert SECRET not in json.dumps([reply.reason, page.audited], default=str)


def test_a_file_too_large_to_be_a_macro_is_not_taken(page):
    reply = page.pick(b" " * (MAX_FILE_BYTES + 1))
    assert reply.status_code == 413 and reply.json["error"] == "Choose a file up to 0.25 MiB."


def test_no_review_reply_or_record_repeats_a_step(page):
    page.put(draft(), "ap_scan")
    body = draft("Joined", (f"join -a 0 -p {SECRET}",))
    copied = page.send("macros.copy", macro=body)
    saved = page.send("macros.save", entry=copied.result["entry"],
                      revision=copied.result["revision"], macro=body)
    gone = page.send("macros.delete", entry=saved.result["entry"], revision=saved.result["revision"])
    for reply in (copied, saved, gone):
        assert reply.state == "done", reply
        assert SECRET not in json.dumps([reply.review, reply.result])
    assert SECRET not in said(page)
    (mark,) = set(re.findall(r"macro-draft:([0-9a-f]{64})", said(page)))
    # The record is read by people who may guess at the draft. They must not be able to test a guess.
    for guess in (json.dumps(body, sort_keys=True), json.dumps(body)):
        assert mark != hashlib.sha256(guess.encode()).hexdigest()
    # A revision is the plain digest of the file, so it would test a guess as well.
    for reply in (copied, saved):
        assert reply.result["revision"] not in said(page)
    # The page leaves out of the review it draws every request field the reply withholds.
    items = {item["id"]: item for item in page.bench.snapshot()["commands"]}
    for id in ("macros.save", "macros.copy"):
        assert items[id]["outputs"][0]["redact"] == ["macro"]


def test_an_answer_that_cannot_be_read_is_not_called_a_refusal(page, monkeypatch):
    monkeypatch.setitem(page.app.view_functions, "api_macro_create", lambda: ("gone", 200))
    assert page.send("macros.copy", macro=draft()).state == "unknown"
    monkeypatch.setitem(page.app.view_functions, "api_macro_create",
                        lambda: ({"error": "storage", "message": "Held."}, 500))
    assert page.send("macros.copy", macro=draft()).state == "unknown"
    monkeypatch.setitem(page.app.view_functions, "api_macros",
                        lambda: ({"error": "internal", "message": "The macros could not be read."}, 500))
    reply = page.send("macros.list")
    assert (reply.state, reply.reason) == ("refused", "The macros could not be read.")


def test_the_words_of_every_store_are_known():
    assert set(macros.KEPT) == {"plain", "secure"}
