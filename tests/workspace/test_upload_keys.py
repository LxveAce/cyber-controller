"""The upload key editor through the signed-in workspace and Share routes."""

import json
import logging
import sys
import threading
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.config import settings
from src.core import diagnostics, redaction
from src.core.storage import paths
from src.core.uploads import keys as store
from src.core.uploads import queue
from src.core.uploads.keys import FIELDS, SERVICES
from src.core.uploads.ledger import Ledger
from src.core.uploads.wardrift import WardriftProvider
from src.security import access_gate
from src.security.audit_trail import AuditTrail
from src.security.macro_storage_owner import storage_fence
from src.ui.web import gate_api
from tests.support.gate_home import GateHome
from tests.test_uploads_core import Service, queue_for, survey
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_wire_appearance import workspace

READ = "uploadKeys.read"
SAVE = "uploadKeys.save"
FORGET = "uploadKeys.forget"
MOVE = "uploadKeys.move"
AUTO = "uploadKeys.auto"
IN_FILE = "Key saved, in the settings file, not encrypted."
NO_VAULT = IN_FILE + " Set a password or key in Access to lock it."
SERVICE_LABELS = tuple(zip(SERVICES, ("WiGLE", "WDG Wars", "Wardrift"), strict=True))


def offline(*args, **kwargs):
    pytest.fail("Unexpected network contact")


@contextmanager
def editor(root):
    file = paths.file
    with (patch.object(paths, "file", lambda name: root / "settings.json"
                       if name == "settings" else file(name)),
          workspace(root) as (app, client, headers),
          patch("socket.socket.connect", offline),
          patch("socket.getaddrinfo", offline)):
        settings.patch_settings({"uploads": {"wardrift_sequence": 42,
                                             "wardrift_reporter": "reporter"}})
        field = app.extensions["cc_field"]
        providers = {name: queue.ServiceProvider(name, transport=offline)
                     for name in ("wigle", "wdgwars")}
        providers["wardrift"] = WardriftProvider(settings.load_settings, transport=offline)
        field._services["uploads"] = queue.UploadQueue(
            Ledger(root / "ledger.json"), settings.load_settings, field.audit, providers)
        yield Bench(client, "preferences"), field, headers


@pytest.fixture
def keys(tmp_path):
    with editor(tmp_path) as opened:
        yield opened


def rows(bench):
    reply = bench.send(READ)
    assert reply.state == "done"
    assert set(reply.result) == {*SERVICES, "automatic", "notes"}
    return [reply.result[name] for name in SERVICES]


@pytest.mark.parametrize("service,label", SERVICE_LABELS)
def test_save_and_replace_one_key(keys, service, label):
    bench, _, _ = keys
    listed = rows(bench)
    row = listed[SERVICES.index(service)]
    assert row["now"] == "No key."
    assert row["save"]["label"] == f"Save a {label} key"
    path = paths.file("settings")
    expected = json.loads(path.read_text())
    for value, act in [("a" * 4, "Save this"), ("b" * 200, "Replace the saved")]:
        before = path.read_bytes()
        pending = bench.send(row["save"], key="  " + value + " ", confirm=False)
        assert pending.status == 428 and f"{act} {label} key" in pending.review
        assert "at once if one is running" in pending.review
        assert "It goes into the settings file, not encrypted." in pending.review
        assert path.read_bytes() == before
        saved = bench.send(row["save"], key="  " + value + " ")
        assert saved.state == "done" and saved.result == "Saved."
        expected["uploads"][FIELDS[service]] = value
        assert json.loads(path.read_text()) == expected
        row = rows(Bench(bench.client, "preferences"))[SERVICES.index(service)]
        state = bench.client.get("/api/uploads/state").json
        assert state["services"][service]["configured"]
        assert row["now"] == NO_VAULT and row["move"] is None
        assert row["save"]["label"] == f"Replace the {label} key"


@pytest.mark.parametrize("service,label", SERVICE_LABELS)
def test_forget_one_key(keys, service, label):
    bench, _, _ = keys
    assert rows(bench)[0]["forget"] is None
    missing = bench.send(FORGET, service=service)
    assert missing.code == "conflict" and f"There is no {label} key" in missing.reason
    settings.patch_settings({"uploads": dict.fromkeys(FIELDS.values(), OLD)})
    path = paths.file("settings")
    before = path.read_bytes()
    offer = rows(bench)[SERVICES.index(service)]["forget"]
    assert offer["label"] == f"Forget the {label} key"
    cancel = bench.send(offer, confirm=False)
    assert f"It stays valid at {label} until you revoke it there." in cancel.review
    assert "Files waiting to go there stay waiting." in cancel.review
    assert "damaged" not in cancel.review and path.read_bytes() == before
    kept = path.with_name("settings.unreadable-20000101_120000.json")
    kept.write_text(OTHER)
    result = bench.send(offer)
    assert result.state == "done"
    assert "A damaged settings file the app once set aside may still hold a key." in result.review
    assert kept.name not in result.review
    expected = json.loads(before)
    expected["uploads"][FIELDS[service]] = ""
    assert json.loads(path.read_text()) == expected
    assert rows(bench)[SERVICES.index(service)]["now"] == "No key."
    assert not bench.client.get("/api/uploads/state").json["services"][service]["configured"]


def event(bench, command, **fields):
    return dict(id=command, request=fields, documentId=bench.document,
                revision=bench.boot["revision"], registryRevision=bench.snapshot()["revision"])


def review(bench, headers, data):
    reply = bench.client.post(INVOKE, json=data, headers=headers)
    assert reply.status_code == 428
    return headers | {"X-Workspace-Decision": reply.json["decision"],
                      "X-Workspace-Confirm": "true"}


@pytest.mark.parametrize("value", ["", "   ", "abc", " a ", "x" * 201, "ab cd", "••••", "ab\ncd"])
def test_reject_invalid_keys(keys, value):
    bench, _, _ = keys
    path = paths.file("settings")
    before = path.read_bytes()
    answer = bench.send(SAVE, service="wigle", key=value)
    assert (answer.code, answer.field) == ("invalid", "key")
    if value:
        assert "4 to 200 characters" in answer.reason
    assert path.read_bytes() == before


def test_missing_key_and_unknown_service(keys):
    bench, _, headers = keys
    with patch.object(settings, "patch_settings", side_effect=offline):
        for fields in [dict(service="wigle"), dict(service="elsewhere", key="abcd")]:
            result = bench.client.post(INVOKE, json=event(bench, SAVE, **fields), headers=headers)
            assert result.status_code == (400 if "key" in fields else 409)
            assert result.json["refused"]


def test_unreadable_blank_and_refused(keys):
    bench, _, _ = keys
    settings.patch_settings({"uploads": {"wigle_token": 9, "wdgwars_token": "   "}})
    broken, blank, _ = rows(bench)
    assert broken["now"] == "The saved key could not be read."
    assert broken["save"]["label"] == "Replace the WiGLE key"
    assert broken["forget"]["label"] == "Forget the WiGLE key"
    assert blank["now"] == "No key."
    with patch("builtins.open", side_effect=PermissionError):
        for row in rows(bench):
            assert row["now"] == "Unknown. The settings file cannot be opened."
            assert row["save"] is None and row["forget"] is None
        assert bench.send(broken["save"], key="newkey").code == "unavailable"


@pytest.mark.parametrize("case", ["save", "replace", "clear", "other", "input", "role"])
def test_confirmation_binds_one_service_and_this_request(keys, case, monkeypatch):
    bench, field, headers = keys
    if case != "save":
        settings.patch_settings({"uploads": {"wigle_token": "earlier"}})
    data = event(bench, SAVE, service="wigle", key="proposed")
    confirm = review(bench, headers, data)
    if case == "role":
        monkeypatch.setattr(field, "local_only", False)
    elif case == "input":
        data["request"]["key"] = "different"
    elif case == "clear":
        assert bench.client.delete("/api/uploads/keys/wigle", headers=headers).status_code == 200
    else:
        name = "wardrift" if case == "other" else "wigle"
        reply = bench.client.post("/api/uploads/keys", headers=headers,
                                  json=dict(service=name, key="elsewhere"))
        assert reply.status_code == 200
    path = paths.file("settings")
    before = path.read_bytes()
    reply = bench.client.post(INVOKE, json=data, headers=confirm)
    if case == "other":
        assert reply.status_code == 200
        assert settings.load_settings()["uploads"]["wardrift_key"] == "elsewhere"
    else:
        assert reply.json["refused"] and path.read_bytes() == before


@pytest.mark.parametrize("case", ["viewer", "forwarded", "network", "csrf"])
def test_access(keys, case, monkeypatch):
    bench, field, headers = keys
    events = [event(bench, READ), event(bench, SAVE, service="wigle", key="newkey")]
    events.append(event(bench, FORGET, service="wigle"))
    if case == "viewer":
        monkeypatch.setattr(gate_api, "state", lambda: {"locked": True})
    elif case == "forwarded":
        headers = headers | {"X-Forwarded-For": "192.0.2.1"}
    elif case == "network":
        monkeypatch.setattr(field, "local_only", False)
    else:
        headers = {}
    for data in events:
        assert bench.client.post(INVOKE, json=data, headers=headers).status_code == 403


@pytest.mark.parametrize("change", ["editor", "older", "clear", "back"])
def test_old_forget_cannot_remove_a_replacement(keys, change):
    bench, _, headers = keys
    settings.patch_settings({"uploads": {"wigle_token": OLD}})
    data = event(bench, FORGET, service="wigle")
    confirm = review(bench, headers, data)
    second = Bench(bench.client, "preferences")
    if change == "clear":
        assert second.client.delete("/api/uploads/keys/wigle", headers=headers).status_code == 200
    elif change == "older":
        reply = second.client.post("/api/uploads/keys", headers=headers,
                                   json=dict(service="wigle", key=NEW))
        assert reply.status_code == 200
    else:
        assert second.send(SAVE, service="wigle", key=NEW).state == "done"
        if change == "back":
            assert second.send(SAVE, service="wigle", key=OLD).state == "done"
    path = paths.file("settings")
    before = path.read_bytes()
    reply = bench.client.post(INVOKE, json=data, headers=confirm)
    assert reply.json["refused"] and path.read_bytes() == before


def test_newer_key_at_the_last_check_wins(keys, monkeypatch):
    bench, field, headers = keys
    data = event(bench, SAVE, service="wigle", key="newkey")
    confirm = review(bench, headers, data)

    def change_at_start(action, **details):
        if action == "workspace_started":
            settings.patch_settings({"uploads": {"wigle_token": "later"}})

    monkeypatch.setattr(field, "audit", change_at_start)
    result = bench.client.post(INVOKE, json=data, headers=confirm)
    assert result.json["code"] == "stale"
    assert settings.load_settings()["uploads"]["wigle_token"] == "later"


@pytest.mark.parametrize("bad", [None, False, float("nan"), ["bad"], {"value": 3}])
def test_repair_rejected_field(keys, bad):
    bench, _, _ = keys
    settings.patch_settings({"uploads": {"wigle_token": bad}})
    broken = rows(bench)[0]
    assert broken["now"] == "The saved key could not be read."
    assert bench.send(broken["save"], key="repair").state == "done"
    assert settings.load_settings()["uploads"]["wigle_token"] == "repair"
    settings.patch_settings({"uploads": {"wigle_token": bad}})
    assert bench.send(broken["forget"]).state == "done"
    assert settings.load_settings()["uploads"]["wigle_token"] == ""


def test_write_held_in_memory(keys):
    bench, _, _ = keys
    write = settings.patch_settings

    def held(changes):
        with patch("builtins.open", side_effect=PermissionError):
            return write(changes)

    with patch.object(settings, "patch_settings", held):
        answer = bench.send(SAVE, service="wigle", key="proposed")
    assert answer.result == "Only until the app closes. The settings file cannot be written."
    assert rows(bench)[0]["save"] is None


OLD, NEW, OTHER, FAULT = "old-J7zP", "new-T9xW", "other-G4qN", "error-F2uR"


def clean(surface, control):
    assert control in surface
    for marker in (OLD, NEW, OTHER, FAULT):
        assert marker not in surface and marker[-4:] not in surface


@pytest.mark.parametrize("command", [SAVE, FORGET])
@pytest.mark.parametrize("whole", [False, True], ids=["field", "section"])
def test_rejected_value_changed_during_review(keys, caplog, monkeypatch, command, whole):
    bench, field, headers = keys
    trail = AuditTrail()
    monkeypatch.setattr(field, "audit", lambda action, **info: trail.record(action, info))
    path = paths.file("settings")

    def damage(marker):
        raw = json.loads(path.read_text())
        raw["uploads"] = [marker] if whole else {"wigle_token": [marker]}
        path.write_text(json.dumps(raw))
        reading = settings.read_settings()
        name = "uploads" if whole else "uploads.wigle_token"
        assert name in reading.rejected and reading.values["uploads"]["wigle_token"] == ""
        return reading.digests[name]

    first = damage(OLD)
    listed = rows(bench)
    for row in listed if whole else listed[:1]:
        assert row["now"] == "The saved key could not be read."
        assert row["save"]["label"].startswith("Replace the ")
        assert row["forget"]["label"].startswith("Forget the ")
    fields = {"key": NEW} if command == SAVE else {}
    data = event(bench, command, service="wigle", **fields)
    pending = bench.client.post(INVOKE, json=data, headers=headers)
    assert pending.status_code == 428
    action = "Replace the saved" if command == SAVE else "Forget the saved"
    assert action in pending.json["consequences"]
    second = damage(OTHER)
    before = path.read_bytes()
    confirm = headers | {"X-Workspace-Decision": pending.json["decision"],
                         "X-Workspace-Confirm": "true"}
    refused = bench.client.post(INVOKE, json=data, headers=confirm)
    assert refused.json["refused"] and path.read_bytes() == before
    assert bench.send(command, service="wigle", **fields).state == "done"
    assert settings.load_settings()["uploads"]["wigle_token"] == fields.get("key", "")
    surfaces = str((listed, pending.json, pending.headers, refused.json, refused.headers,
                    trail.entries, caplog.text, bench.unseen()))
    clean(surfaces, "workspace_started")
    for digest in (first, second):
        for form in (str(digest), digest.hex(), b64encode(digest).decode()):
            assert form not in surfaces


@pytest.mark.parametrize("ending", ["before", "after", "success"])
@pytest.mark.parametrize("command", [SAVE, FORGET])
def test_private_surfaces(keys, ending, command, monkeypatch, caplog):
    bench, field, _ = keys
    settings.patch_settings({"uploads": {"wigle_token": OLD, "wardrift_key": OTHER}})
    write = settings.patch_settings
    trail = AuditTrail()
    monkeypatch.setattr(field, "audit", lambda action, **info: trail.record(action, info))
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)
    replies = []
    open_request = bench.client.open

    def tracked(*args, **kwargs):
        reply = open_request(*args, **kwargs)
        replies.append(reply)
        return reply

    def fail(changes):
        if ending == "after":
            write(changes)
        raise OSError(FAULT + NEW)

    monkeypatch.setattr(bench.client, "open", tracked)
    if ending != "success":
        monkeypatch.setattr(settings, "patch_settings", fail)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        root.warning("editor checkpoint")
        row = rows(bench)[0]
        answer = (bench.send(row["save"], key="  " + NEW + "  ") if command == SAVE else
                  bench.send(row["forget"]))
        assert answer.state == {"before": "refused", "after": "unknown", "success": "done"}[ending]
        expected = OLD if ending == "before" else (NEW if command == SAVE else "")
        assert settings.load_settings()["uploads"]["wigle_token"] == expected
        if ending == "before":
            assert answer.code == "unavailable" and "earlier choice holds" in answer.reason
        clean(str(bench.unseen()), command)
    finally:
        root.removeHandler(handler)
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    clean(report.text, "editor checkpoint")
    clean(caplog.text, "editor checkpoint")
    clean(str(trail.entries), "workspace_started")
    assert any(r.status_code == 428 for r in replies)
    for reply in replies:
        clean(str(reply.headers), "Content-Type")
        clean(reply.get_data(as_text=True), "{")
    with pytest.raises(AssertionError):
        clean("control " + NEW[-4:], "control")


@pytest.fixture
def locked(keys, tmp_path, monkeypatch):
    """The same desk on a computer with a gate and an open vault."""
    monkeypatch.setattr(store, "_opened", None)
    (tmp_path / "gate").mkdir()
    home = GateHome.make(tmp_path / "gate", monkeypatch)
    handle = home.with_password()
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", handle)
    yield (*keys, home, handle)
    access_gate.revoke_current_vault()


def traces(folder, *markers):
    """The files of this computer that hold a marker or its end."""
    return [path.name for path in folder.rglob("*") if path.is_file()
            and any(marker[-4:].encode() in path.read_bytes() for marker in markers)]


@pytest.mark.parametrize("service,label", SERVICE_LABELS)
def test_a_key_goes_into_locked_storage_and_leaves_no_trace(
        locked, tmp_path, service, label, caplog, monkeypatch):
    bench, field, _, _, _ = locked
    trail = AuditTrail()
    monkeypatch.setattr(field, "audit", lambda action, **info: trail.record(action, info))
    place = SERVICES.index(service)
    settings.patch_settings({"uploads": {FIELDS[service]: OLD}})
    row = rows(bench)[place]
    assert row["now"] == IN_FILE and traces(tmp_path, OLD) == ["settings.json"]
    assert row["move"]["label"] == f"Move the {label} key"
    pending = bench.send(row["move"], confirm=False)
    assert (
        f"Move the saved {label} key into locked storage. Uploads then need the app unlocked. "
        "A wipe after wrong passwords destroys the key with the vault, and so does losing every "
        f"way to open the gate. It stays valid at {label}.") in pending.review
    moved = bench.send(row["move"])
    assert moved.state == "done"
    row = rows(bench)[place]
    assert row["now"] == "Key saved, in locked storage." and row["move"] is None
    assert traces(tmp_path, OLD) == []
    replaced = bench.send(row["save"], key=NEW)
    assert replaced.state == "done" and "It goes into locked storage." in replaced.review
    assert store.key(service) == NEW
    assert traces(tmp_path, OLD, NEW) == []
    assert bench.client.get("/api/uploads/state").json["services"][service]["configured"]
    assert bench.send(rows(bench)[place]["forget"]).state == "done"
    assert rows(bench)[place]["now"] == "No key." and store.key(service) == ""
    clean(str((pending.review, moved.result, replaced.review, trail.entries, caplog.text,
               bench.unseen())), "workspace_started")


def test_every_other_state_of_a_key_is_said(locked, monkeypatch):
    bench, _, _, _, handle = locked
    settings.patch_settings({"uploads": {"wigle_token": OLD}})
    with patch.object(settings, "patch_settings", side_effect=OSError(FAULT)):
        assert bench.send(MOVE, service="wigle").result == (
            "Saved. A copy is still in the settings file, which could not be written.")
    row = rows(bench)[0]
    assert row["now"] == ("Key saved, in locked storage. A copy is still in the settings file, "
                          "which could not be written.")
    assert bench.send(row["move"]).result == "Saved."
    settings.patch_settings({"uploads": {"wigle_token": OTHER}})
    row = rows(bench)[0]
    assert row["now"] == ("Key saved, in locked storage. The settings file still holds a different "
                          "WiGLE key, not encrypted and not used. Move the key to remove it.")
    removed = bench.send(row["move"])
    assert ("Remove the different WiGLE key from the settings file. The app keeps no copy of it. "
            "The key in locked storage stays in use. The removed key stays valid at WiGLE until "
            "you revoke it there.") in removed.review
    assert removed.result == "Saved." and store.key("wigle") == OLD
    assert rows(bench)[0]["now"] == "Key saved, in locked storage."
    with patch.object(store.physical_key, "is_configured", lambda: False):
        settings.patch_settings({"uploads": {"wdgwars_token": OLD}})
        words = bench.send(MOVE, confirm=False, service="wdgwars").review
        assert "into the app's encrypted storage. No password or key guards it now." in words
        assert "locked storage" not in words
        assert rows(bench)[0]["now"] == ("Key saved, in the app's encrypted storage. No password "
                                         "or key guards it now.")
        assert "No password or key guards it now." in bench.send(
            SAVE, confirm=False, service="wigle", key=NEW).review
    handle.set(store.ENTRY, ["bad"])
    assert rows(bench)[0]["now"] == "The saved key could not be read."
    settings.patch_settings({"uploads": {"wardrift_key": OLD}})
    access_gate.revoke_current_vault()
    # A locked gate refuses this read outright. The rows speak when the gate lets a person in
    # and the vault did not open with it.
    monkeypatch.setattr(gate_api, "allows_operator", lambda vault: True)
    wigle, _, wardrift = rows(bench)
    assert wigle["now"] == "Locked. Unlock the app to see or change this key."
    assert wardrift["now"] == IN_FILE + " Unlock the app to change it."
    for row in (wigle, wardrift):
        assert row["save"] is row["forget"] is row["move"] is None
    answer = bench.send(SAVE, service="wigle", key=NEW)
    assert answer.code == "unavailable" and answer.reason.startswith("Locked.")


def test_a_damaged_settings_file_that_may_hold_a_key_is_named(locked, tmp_path):
    bench, _, _, _, _ = locked
    aside = "A damaged settings file the app once set aside may still hold a key."
    assert bench.send(READ).result["notes"] == []
    assert aside not in bench.send(SAVE, confirm=False, service="wigle", key=NEW).review
    (tmp_path / "settings.json").write_text('{"uploads":{"wigle_token":"' + OLD + '"}')
    assert bench.send(READ).result["notes"] == [
        "A damaged settings file the app once set aside may still hold a key, not encrypted. It "
        "lies beside the settings file and its name begins with settings.unreadable. Delete "
        "it there once you have what you need from it."]
    saved = bench.send(SAVE, service="wigle", key=NEW)
    assert aside in saved.review and saved.result == f"Saved. {aside}"
    assert store.kept("wigle") == store.Held("set", "locked")
    assert traces(tmp_path, OLD) == [path.name for path in tmp_path.glob("settings.unreadable-*")]
    replaced = bench.send(SAVE, service="wigle", key=OTHER)
    assert aside in replaced.review and replaced.result == f"Saved. {aside}"
    assert bench.send(FORGET, service="wigle").result == f"Saved. {aside}"


def test_a_file_damaged_while_a_key_is_saved_is_named_in_the_answer(locked, tmp_path, monkeypatch):
    bench, _, _, _, _ = locked
    put = store._put

    def damaged(*args):
        put(*args)
        (tmp_path / "settings.json").write_text('{"uploads":{"wigle_token":"' + OLD + '"}')

    monkeypatch.setattr(store, "_put", damaged)
    assert bench.send(SAVE, service="wigle", key=NEW).result == (
        "Saved. A damaged settings file the app once set aside may still hold a key.")


def test_a_held_storage_lock_refuses_at_once(locked):
    bench, _, _, _, _ = locked
    held, let_go = threading.Event(), threading.Event()

    def hold():
        with storage_fence():
            held.set()
            let_go.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        answer = bench.send(SAVE, service="wigle", key=NEW)
        assert answer.state == "refused"
        assert answer.reason == "The app's storage is in use. Nothing was changed. Try again."
    finally:
        let_go.set()
        holder.join()
    assert rows(bench)[0]["now"] == "No key."


def test_a_vault_that_opened_during_the_review_makes_it_stale(keys, tmp_path, monkeypatch):
    bench, _, headers = keys
    data = event(bench, SAVE, service="wigle", key=NEW)
    confirm = review(bench, headers, data)
    monkeypatch.setattr(store, "_opened", None)
    (tmp_path / "gate").mkdir()
    handle = GateHome.make(tmp_path / "gate", monkeypatch).with_password()
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", handle)
    reply = bench.client.post(INVOKE, json=data, headers=confirm)
    assert reply.json["refused"] and store.kept("wigle").state == "none"
    access_gate.revoke_current_vault()


def switch(bench):
    return bench.send(READ).result["automatic"]


def recording(field, name="Night drive"):
    session = SimpleNamespace(id="20260101T000000Z-abcd", name=name)
    field._services["drive"] = SimpleNamespace(
        _active=SimpleNamespace(recorder=SimpleNamespace(session=session)) if name else None,
        cancel_all=lambda: None, running=lambda: bool(name))


def test_the_switch_says_where_ended_drives_go(keys):
    bench, field, _ = keys
    recording(field, "")
    choice = switch(bench)
    assert (choice["now"], choice["off"]) == ("Off.", None)
    assert choice["means"] == "Files are sent only when you queue them."
    words = bench.send(choice["on"], confirm=False).review
    assert "No service has a usable key now, so nothing is sent until you save one." in words
    assert "is recording" not in words
    for service in ("wigle", "wardrift"):
        assert bench.send(SAVE, service=service, key="abcd").state == "done"
    recording(field)
    choice = switch(bench)
    words = bench.send(choice["on"], confirm=False).review
    for said in (
            "Upload on its own. When you end a drive with Stop and save on the older Drive page, "
            "its finished files go to WiGLE and Wardrift, without asking again. A key saved later "
            "adds its service.",
            "These files hold the places you surveyed and what was heard there.",
            "This app cannot take an upload back.",
            "Imported recordings are never sent on their own. STOP ALL and ending a drive in this "
            "workspace keep the files here.",
            "Drive Night drive (20260101T000000Z-abcd) is recording and will upload when you end "
            "it that way."):
        assert said in words
    assert settings.load_settings()["uploads"]["auto_upload"] is False
    assert bench.send(choice["on"]).result == "Saved."
    assert settings.load_settings()["uploads"]["auto_upload"] is True
    choice = switch(bench)
    assert choice["now"] == "On, for WiGLE and Wardrift." and choice["on"] is None
    assert choice["means"] == (
        "A drive you end with Stop and save on the older Drive page sends its finished files, "
        "without asking again. Ending one in this workspace keeps them here.")
    assert bench.client.get("/api/uploads/state").json["mode"] == "auto"
    words = bench.send(SAVE, confirm=False, service="wdgwars", key="abcd").review
    assert ("Upload on its own is on: drives you end with Stop and save on the older Drive page "
            "will go to WDG Wars.") in words
    off = bench.send(choice["off"])
    assert "Files already queued still go out; STOP ALL holds them." in off.review
    assert settings.load_settings()["uploads"]["auto_upload"] is False
    assert bench.send(AUTO, choice="off").code == "conflict"


@pytest.mark.parametrize("change", ["key", "replaced", "forgotten and saved", "drive", "switch",
                                    "nothing"])
def test_a_switch_reviewed_before_a_change_is_stale(keys, change):
    bench, field, headers = keys
    recording(field, "")
    if change in ("replaced", "forgotten and saved"):
        assert bench.send(SAVE, service="wigle", key=OLD).state == "done"
    data = event(bench, AUTO, choice="on")
    confirm = review(bench, headers, data)
    if change == "replaced":
        assert bench.send(SAVE, service="wigle", key=NEW).state == "done"
    elif change == "forgotten and saved":
        assert bench.send(FORGET, service="wigle").state == "done"
        assert bench.send(SAVE, service="wigle", key=OLD).state == "done"
    elif change == "key":
        assert bench.client.post("/api/uploads/keys", headers=headers,
                                 json=dict(service="wigle", key="abcd")).status_code == 200
    elif change == "drive":
        recording(field)
    elif change == "switch":
        settings.patch_settings({"uploads": {"auto_upload": True}})
    before = settings.load_settings()["uploads"]
    reply = bench.client.post(INVOKE, json=data, headers=confirm)
    if change == "nothing":
        assert reply.status_code == 200
    else:
        assert reply.json["refused"] and settings.load_settings()["uploads"] == before


def test_the_switch_is_for_the_operator_at_this_computer(keys, monkeypatch):
    bench, field, headers = keys
    data = event(bench, AUTO, choice="on")
    monkeypatch.setattr(gate_api, "allows_operator", lambda vault: False)
    assert bench.client.post(INVOKE, json=data, headers=headers).status_code == 403
    assert settings.load_settings()["uploads"]["auto_upload"] is False


def test_a_switch_that_cannot_be_read_offers_both_choices(keys):
    bench, field, _ = keys
    recording(field, "")
    settings.patch_settings({"uploads": {"auto_upload": "yes"}})
    choice = switch(bench)
    assert choice["now"] == "Unknown. Treated as off until you choose."
    assert choice["on"] and choice["off"]
    assert bench.send(choice["off"]).state == "done"
    assert switch(bench)["now"] == "Off."


def test_save_does_not_start_a_pass_but_a_running_pass_sees_the_key(keys, tmp_path):
    bench, field, _ = keys
    settings.patch_settings({"uploads": {"wdgwars_token": "oldkey", "wigle_token": "testkey"}})
    transport = Service((401, {}), (200, {"success": True}), (200, {"ok": True}))

    def sending(*args):
        if len(transport.asked) == 1:
            assert bench.send(SAVE, service="wdgwars", key="during").state == "done"
        return transport(*args)

    work = queue_for(tmp_path, sending, load=settings.load_settings)
    field._services["uploads"] = work
    path = survey(tmp_path)
    work.enqueue([path], ["wdgwars"], user="operator", confirmed=True)
    assert work.wait_idle(10) and work.state()["services"]["wdgwars"]["blocked"]
    with patch.object(work, "_wake", side_effect=offline):
        assert bench.send(SAVE, service="wdgwars", key="first").state == "done"
        assert len(transport.asked) == 1
        assert bench.send(SAVE, service="wdgwars", key="oldkey").state == "done"
    work.enqueue([path], ["wigle"], user="operator", confirmed=True)
    assert work.wait_idle(10) and len(transport.asked) == 3
    assert "during" in transport.asked[-1][2].values()


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    def failed_write(changes):
        raise OSError(FAULT + changes["uploads"]["wigle_token"])

    with (TemporaryDirectory() as folder, editor(Path(folder)) as (bench, _, _),
          pytest.MonkeyPatch.context() as changes, ExitStack() as stack):
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("tell") == "damaged":
                settings.patch_settings({"uploads": {"wdgwars_token": [OTHER]}})
                answer = True
            elif request.get("tell") == "locked":
                settings.patch_settings({"uploads": {"wigle_token": OLD}})
                (Path(folder) / "gate").mkdir()
                handle = GateHome.make(Path(folder) / "gate", changes).with_password()
                changes.setattr(access_gate, "_CURRENT_VAULT", handle)
                answer = True
            elif request.get("tell") == "trace":
                answer = bool(traces(Path(folder), OLD, NEW))
            elif request.get("tell") == "fail":
                settings.patch_settings({"uploads": {"wigle_token": OLD, "wardrift_key": OTHER}})
                stack.enter_context(patch.object(settings, "patch_settings", failed_write))
                answer = True
            else:
                answer = respond(bench.client, request)
            print(json.dumps(answer), flush=True)
