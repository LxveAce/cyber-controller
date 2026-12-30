"""The macro routes: the saved macros as a resource, recording, and running one by its id.

The device side is the rig of the send-gate tests: a real DeviceManager over a serial stand-in
that records what reaches the wire.
"""
from __future__ import annotations

import hashlib
import json
import time

import pytest

pytest.importorskip("flask")

from src.core import macro_recorder as recorder_module
from src.core.macro_recorder import MacroRecorder, ReplyReader
from src.security import access_gate, secure_store, web_lockout
from tests import test_web_send_gate as send_gate
from tests.test_fix_audit3_macro import CHECK_MET_WORDS
from tests.test_macro_catalog import FakeVault, macro

HDR = send_gate.HDR
# The rig's fixtures, which pytest finds here by name.
_creds, rig, settings, socket_handlers = (
    send_gate._creds, send_gate.rig, send_gate.settings, send_gate.socket_handlers)


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "macros"


@pytest.fixture
def recorder(folder, tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)
    return MacroRecorder(macros_dir=folder)


@pytest.fixture
def web(rig, recorder):
    """The app with a connected Marauder on COM7, signed in."""
    rig.open("COM7", firmware="marauder")
    rig.start(macro_recorder=recorder)
    return rig


def create(web, body=None):
    response = web.post("/api/macros", {"macro": body or macro()})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["entry"]


def put(web, entry_id, body, revision):
    return web.client.put(f"/api/macros/{entry_id}", json={"macro": body, "revision": revision},
                          headers=HDR)


def delete(web, entry_id, revision):
    return web.client.delete(f"/api/macros/{entry_id}", json={"revision": revision}, headers=HDR)


def events(web, monkeypatch, name):
    seen: list = []
    emit = web.sio.emit

    def capture(event, data=None, **kwargs):
        if event == name:
            seen.append(data)
        return emit(event, data, **kwargs)

    monkeypatch.setattr(web.sio, "emit", capture)
    return seen


def finished(done, count=1):
    deadline = time.monotonic() + 8
    while len(done) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(done) >= count, "playback did not finish"
    return done[count - 1]


ROUTES = [
    ("get", "/api/macros"), ("get", "/api/macros/plain:ap_scan"), ("post", "/api/macros"),
    ("put", "/api/macros/plain:ap_scan"), ("delete", "/api/macros/plain:ap_scan"),
    ("post", "/api/macros/record/start"), ("post", "/api/macros/record/stop"),
    ("post", "/api/macros/run"),
]


@pytest.mark.parametrize("method, path", ROUTES)
def test_every_route_refuses_a_client_that_is_not_signed_in(web, folder, method, path):
    create(web)
    stranger = web.app.test_client()

    response = getattr(stranger, method)(path, json={}, headers=HDR)

    assert response.status_code == 401
    assert [f.name for f in folder.glob("*")] == ["ap_scan.json"]


@pytest.mark.parametrize("method, path", [route for route in ROUTES if route[0] != "get"])
def test_every_changing_route_refuses_a_request_without_the_csrf_token(
        web, folder, recorder, method, path):
    entry = create(web)
    before = (folder / "ap_scan.json").read_bytes()

    response = getattr(web.client, method)(
        path, json={"macro": macro(name="Other"), "revision": entry["revision"], "port": "COM7"})

    assert response.status_code == 403
    assert (folder / "ap_scan.json").read_bytes() == before
    assert [f.name for f in folder.glob("*")] == ["ap_scan.json"]
    assert recorder.recording_status() is None


def test_the_list_is_one_catalog_with_the_files_it_left_out(web, folder, tmp_path):
    entry = create(web)
    (folder / "broken.json").write_text("{not json", encoding="utf-8")

    body = web.client.get("/api/macros").get_json()

    assert body["macros"] == [entry]
    assert entry == {
        "id": "plain:ap_scan", "store": "plain", "revision": entry["revision"],
        "name": "AP scan", "description": "", "device_protocol": "marauder", "steps": 2,
        "variables": [], "dangerous": False, "starter": False}
    assert len(entry["revision"]) == 64
    assert body["skipped"] == [{"file": "broken.json", "reason": "The file is not valid JSON."}]
    assert body["store"] == {"encrypting": False, "unlocked": False}
    assert body["recording"] is None
    assert {"name": "marauder", "label": "ESP32 Marauder"} in body["firmwares"]
    assert [f["name"] for f in body["firmwares"]].count("generic") == 1
    assert "raw" not in [f["name"] for f in body["firmwares"]]
    # No folder of this computer crosses the wire.
    assert str(tmp_path) not in json.dumps(body) and "macros\\\\" not in json.dumps(body)


def test_create_read_replace_and_delete(web, folder):
    entry = create(web, macro(commands=("scanall", "stopscan", "list -a")))

    read = web.client.get(f"/api/macros/{entry['id']}").get_json()
    assert read["entry"] == entry and read["created_at"]
    assert read["macro"] == macro(commands=("scanall", "stopscan", "list -a"))

    changed = dict(read["macro"], description="Three steps.")
    replaced = put(web, entry["id"], changed, entry["revision"])
    assert replaced.status_code == 200
    second = replaced.get_json()["entry"]
    assert second["revision"] != entry["revision"] and second["description"] == "Three steps."
    assert web.client.get(f"/api/macros/{entry['id']}").get_json()["created_at"] == read[
        "created_at"]

    gone = delete(web, entry["id"], second["revision"])
    assert gone.status_code == 204 and gone.data == b""
    assert list(folder.glob("*.json")) == []
    assert web.client.get("/api/macros").get_json()["macros"] == []
    assert [action for action in web.audit.actions() if action.startswith("macro_")] == [
        "macro_saved", "macro_saved", "macro_deleted"]


def test_a_new_name_answers_with_the_new_id(web, folder):
    entry = create(web)

    renamed = put(web, entry["id"], macro(name="Quick sweep"), entry["revision"]).get_json()

    assert renamed["entry"]["id"] == "plain:quick_sweep"
    assert web.client.get(f"/api/macros/{entry['id']}").status_code == 404
    assert [f.name for f in folder.glob("*.json")] == ["quick_sweep.json"]


def test_a_stale_revision_is_refused_as_changed_elsewhere_and_changes_nothing(web, folder):
    entry = create(web)
    newer = put(web, entry["id"], macro(commands=("scanall",)), entry["revision"]).get_json()
    before = (folder / "ap_scan.json").read_bytes()

    for response in (put(web, entry["id"], macro(commands=("reboot",)), entry["revision"]),
                     put(web, entry["id"], macro(commands=("reboot",)), None),
                     delete(web, entry["id"], entry["revision"]),
                     web.client.delete(f"/api/macros/{entry['id']}", headers=HDR)):
        assert response.status_code == 409
        body = response.get_json()
        assert body["error"] == "changed_elsewhere" and "Nothing was saved" in body["message"]
    assert (folder / "ap_scan.json").read_bytes() == before
    assert delete(web, entry["id"], newer["entry"]["revision"]).status_code == 204


def test_a_name_that_is_taken_is_refused_and_the_other_macro_is_untouched(web, folder):
    create(web)
    other = create(web, macro(name="Other"))
    before = (folder / "ap_scan.json").read_bytes()

    again = web.post("/api/macros", {"macro": macro(name="ap scan", commands=("reboot",))})
    onto = put(web, other["id"], macro(name="AP_Scan"), other["revision"])

    for response in (again, onto):
        assert response.status_code == 409
        assert response.get_json()["error"] == "name_taken"
        assert response.get_json()["field"] == "name"
    assert (folder / "ap_scan.json").read_bytes() == before
    assert sorted(f.name for f in folder.glob("*.json")) == ["ap_scan.json", "other.json"]


@pytest.mark.parametrize("body, field", [
    ({"macro": macro(name="")}, "name"),
    ({"macro": macro(commands=())}, "steps"),
    ({"macro": macro(commands=("scanall", "x" * 257))}, "steps[1].command"),
    ({"macro": dict(macro(), created_at="2026-01-01")}, "created_at"),
    ({"macro": "AP scan"}, "macro"),
    ({}, "macro"),
])
def test_a_macro_that_breaks_a_rule_is_refused_with_its_field(web, folder, body, field):
    entry = create(web, macro(name="Kept"))

    for response in (web.post("/api/macros", body),
                     web.client.put(f"/api/macros/{entry['id']}", headers=HDR,
                                    json=dict(body, revision=entry["revision"]))):
        assert response.status_code == 400
        answer = response.get_json()
        assert answer["error"] == "invalid" and answer["field"] == field and answer["message"]
    assert [f.name for f in folder.glob("*")] == ["kept.json"]


@pytest.mark.parametrize("entry_id", ["plain:missing", "plain:a.b", "nowhere", "run"])
def test_an_unknown_id_is_not_found(web, entry_id):
    create(web)

    assert web.client.get(f"/api/macros/{entry_id}").status_code == 404
    assert put(web, entry_id, macro(), "0" * 64).status_code == 404
    answer = delete(web, entry_id, "0" * 64)
    assert answer.status_code == 404 and answer.get_json()["error"] == "not_found"


def test_an_id_with_a_path_in_it_reaches_no_file(web, folder):
    create(web)
    before = (folder / "ap_scan.json").read_bytes()

    for entry_id in ("plain:..%2Fap_scan", "plain:../ap_scan", "..%2F..%2Fsettings",
                     "plain:ap_scan%2F..%2Fap_scan"):
        assert web.client.get(f"/api/macros/{entry_id}").status_code == 404
        assert put(web, entry_id, macro(commands=("reboot",)), "0" * 64).status_code == 404
        assert delete(web, entry_id, "0" * 64).status_code == 404
    assert (folder / "ap_scan.json").read_bytes() == before


def test_with_encryption_on_and_the_gate_locked_a_save_is_refused_as_locked(
        web, folder, tmp_path, monkeypatch):
    monkeypatch.setattr(secure_store, "enabled", lambda: True)

    response = web.post("/api/macros", {"macro": macro()})

    assert response.status_code == 423
    assert response.get_json()["error"] == "locked"
    assert response.get_json()["message"] == (
        "Encrypted macros need an unlocked access gate. Unlock it, or set one up in Settings, "
        "Access. Where new macros are saved is chosen in Settings, Safety.")
    assert list(folder.glob("*")) == [] and not (tmp_path / "secure").exists()
    assert web.client.get("/api/macros").get_json()["store"] == {
        "encrypting": True, "unlocked": False}


@pytest.mark.parametrize("encrypt, store", [(True, "plain"), (False, "secure")])
def test_a_new_macro_goes_nowhere_when_the_store_is_not_the_one_named(
        web, folder, tmp_path, monkeypatch, encrypt, store):
    vault = FakeVault()
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)
    monkeypatch.setattr(secure_store, "enabled", lambda: encrypt)
    response = web.post("/api/macros", {"macro": macro(), "store": store})
    assert response.status_code == 409
    assert response.get_json() == {
        "error": "store_changed",
        "message": "Where new macros are kept has changed. Nothing was saved. Review the save again."}
    assert "macro_saved" not in web.audit.actions()
    assert not (folder / "ap_scan.json").exists()
    assert not list((tmp_path / "secure").glob("macros/*.enc"))

    kept = "secure" if encrypt else "plain"
    response = web.post("/api/macros", {"macro": macro(), "store": kept})
    assert response.status_code == 201 and response.get_json()["entry"]["store"] == kept
    assert create(web, macro("Second"))["store"] == kept


def test_with_encryption_on_and_the_gate_unlocked_a_save_is_an_encrypted_entry(
        web, folder, tmp_path, monkeypatch):
    vault = FakeVault()
    monkeypatch.setattr(secure_store, "enabled", lambda: True)
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)

    entry = create(web)

    assert entry["id"] == "secure:ap_scan" and entry["store"] == "secure"
    assert list(folder.glob("*")) == []
    assert b"scanall" not in (tmp_path / "secure" / "macros" / "ap_scan.enc").read_bytes()
    listed = web.client.get("/api/macros").get_json()
    assert listed["macros"] == [entry]
    assert listed["store"] == {"encrypting": True, "unlocked": True}
    # Locked again, the entry is out of reach and says why.
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)
    assert web.client.get(f"/api/macros/{entry['id']}").status_code == 423
    assert web.client.get("/api/macros").get_json()["macros"] == []


def test_the_switch_only_selects_the_store_for_new_macros(web, folder, tmp_path, monkeypatch):
    from src.config import settings as store

    monkeypatch.setattr(store, "load_settings", lambda: store.read_settings().values)
    vault = FakeVault()
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)
    create(web, macro("Plain"))

    def select(choice):
        store.patch_settings({"security": {"secure_container": choice}})
        assert secure_store.enabled() is choice

    def hashes():
        return {p: hashlib.sha256(p.read_bytes()).digest()
                for d in (folder, tmp_path / "secure" / "macros") for p in d.iterdir()}

    select(True)
    first, second = [create(web, macro(name)) for name in ("One", "Two")]
    before = hashes()
    for choice in (True, False, True, False):
        select(choice)
        listed = web.client.get("/api/macros").get_json()
        assert hashes() == before
        assert listed["store"] == {"encrypting": choice, "unlocked": True}
        assert {m["id"] for m in listed["macros"]} == {"plain:plain", "secure:one", "secure:two"}
    entry_id = first["id"]
    assert web.client.get(f"/api/macros/{entry_id}").get_json()["macro"] == macro("One")
    changed = put(web, entry_id, macro("One", ("help",)), first["revision"]).get_json()["entry"]
    assert changed["store"] == "secure"
    done = events(web, monkeypatch, "macro_done")
    assert web.post("/api/macros/run", {"id": entry_id, "port": "COM7"}).status_code == 202
    assert finished(done)["success"] and web.conns["COM7"].wire == ["help\n"]
    assert delete(web, entry_id, changed["revision"]).status_code == 204
    assert web.client.get(f"/api/macros/{second['id']}").get_json()["entry"] == second
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)
    refusal = web.post("/api/macros/run", {"id": second["id"], "port": "COM7"})
    assert refusal.status_code == 423
    assert refusal.get_json()["error"] == web.client.get(
        f"/api/macros/{second['id']}").get_json()["message"]


def test_a_file_that_cannot_be_written_is_answered_in_words(web, folder, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise PermissionError("held open")
    monkeypatch.setattr("src.core.macro_catalog.os.replace", refuse)

    response = web.post("/api/macros", {"macro": macro()})

    assert response.status_code == 500
    assert response.get_json()["error"] == "storage"
    assert list(folder.glob("*")) == []


def send(web, command, port="COM7", **extra):
    return web.post("/api/command", {"port": port, "command": command, **extra})


def test_commands_sent_while_recording_become_the_steps_in_order(web, monkeypatch):
    recorded = events(web, monkeypatch, "macro_recording")
    conn = web.conns["COM7"]

    started = web.post("/api/macros/record/start", {"port": "COM7"})
    assert started.status_code == 200
    assert started.get_json() == {"recording": {"port": "COM7", "steps": 0, "dropped": 0}}
    for command in ("scanall", "stopscan", "list -a"):
        assert send(web, command).status_code == 200
    assert web.client.get("/api/macros").get_json()["recording"] == {
        "port": "COM7", "steps": 3, "dropped": 0}

    stopped = web.post("/api/macros/record/stop", {})

    assert stopped.status_code == 200
    body = stopped.get_json()
    assert body["dropped"] == 0
    assert body["macro"]["name"] == "" and body["macro"]["device_protocol"] == "marauder"
    assert [step["command"] for step in body["macro"]["steps"]] == [
        "scanall", "stopscan", "list -a"]
    assert body["macro"]["steps"][0] == {
        "command": "scanall", "delay_ms": 0, "expected_response": ""}
    assert all(set(step) == {"command", "delay_ms", "expected_response"}
               for step in body["macro"]["steps"])
    assert conn.wire == ["scanall\n", "stopscan\n", "list -a\n"]
    # Every open tab hears the start, each step and the stop.
    assert [event and event["steps"] for event in recorded] == [0, 1, 2, 3, None]
    # What came back is a macro the create route accepts once it has a name.
    assert web.post("/api/macros", {"macro": dict(body["macro"], name="Recorded")}
                    ).status_code == 201


def test_a_command_that_was_refused_is_not_recorded(web, monkeypatch):
    conn = web.conns["COM7"]
    write = conn.write

    def strict(text):
        # The real serial layer refuses a control character. The stand-in has to be told to.
        if "\r" in text:
            raise ValueError("control character")
        write(text)
    monkeypatch.setattr(conn, "write", strict)
    web.post("/api/macros/record/start", {"port": "COM7"})

    assert send(web, "attack -t deauth").status_code == 403   # asks for a confirmation
    assert send(web, "scan\rreboot").status_code == 400       # a control character
    assert send(web, "attack -t deauth", confirm=True).status_code == 200

    steps = web.post("/api/macros/record/stop", {}).get_json()["macro"]["steps"]
    assert [step["command"] for step in steps] == ["attack -t deauth"]
    assert web.conns["COM7"].wire == ["attack -t deauth\n"]


def test_a_fault_in_recording_does_not_report_a_sent_command_as_unsent(
        web, recorder, monkeypatch):
    def broken(command, port=None):
        raise RuntimeError("the recording broke")
    monkeypatch.setattr(recorder, "record_command", broken)

    response = send(web, "scanall")

    assert response.status_code == 200 and response.get_json()["status"] == "sent"
    assert web.conns["COM7"].wire == ["scanall\n"]


def test_only_the_recorded_port_is_recorded_whatever_way_the_command_was_sent(
        socket_handlers, web, monkeypatch):
    web.open("COM8", firmware="marauder")
    web.post("/api/macros/record/start", {"port": "COM7"})

    assert send(web, "sysinfo", port="COM8").status_code == 200
    assert web.post("/api/broadcast", {"command": "scanall", "ports": ["COM7", "COM8"]}
                    ).status_code == 200
    web.socket(socket_handlers["send_command"], {"port": "COM7", "command": "stopscan"},
               monkeypatch)
    web.socket(socket_handlers["send_command"], {"port": "COM8", "command": "reboot",
                                                "confirm": True}, monkeypatch)

    steps = web.post("/api/macros/record/stop", {}).get_json()["macro"]["steps"]
    assert [step["command"] for step in steps] == ["scanall", "stopscan"]
    assert web.conns["COM8"].wire == ["sysinfo\n", "scanall\n", "reboot\n"]


def test_the_steps_of_a_macro_that_plays_are_not_recorded(web, folder, monkeypatch):
    done = events(web, monkeypatch, "macro_done")
    entry = create(web, macro(commands=("scanall", "stopscan")))
    web.post("/api/macros/record/start", {"port": "COM7"})

    assert web.post("/api/macros/run", {"id": entry["id"], "port": "COM7"}).status_code == 202
    assert finished(done)["success"] is True
    send(web, "list -a")

    steps = web.post("/api/macros/record/stop", {}).get_json()["macro"]["steps"]
    assert [step["command"] for step in steps] == ["list -a"]


def test_recording_starts_only_on_a_connected_port_and_only_once(web, recorder):
    web.dm.add_device(recorder_module_device("COM9"))

    for port in ("", "COM99", "COM9", None, 7):
        response = web.post("/api/macros/record/start", {"port": port})
        assert response.status_code == 400
        assert response.get_json()["error"] == "invalid"
        assert response.get_json()["field"] == "port"
    assert recorder.recording_status() is None

    assert web.post("/api/macros/record/start", {"port": "COM7"}).status_code == 200
    again = web.post("/api/macros/record/start", {"port": "COM7"})
    assert again.status_code == 409 and again.get_json()["error"] == "recording"
    assert again.get_json()["recording"]["port"] == "COM7"


def test_stopping_when_nothing_is_recording_is_refused(web):
    response = web.post("/api/macros/record/stop", {})

    assert response.status_code == 409
    assert response.get_json()["error"] == "not_recording"


def recorder_module_device(port):
    from src.models.device import Device

    return Device(port=port, firmware="marauder")


def twins(folder):
    for stem, command in (("first", "scanall"), ("second", "stopscan")):
        (folder / f"{stem}.json").write_text(
            json.dumps(macro(name="Same name", commands=(command,))), encoding="utf-8")


@pytest.mark.parametrize("key", ["name", "id"])
@pytest.mark.parametrize("command,kind", [
    ("settings -r", "reset"), ("update -s", "update"), ("reboot", "restart"),
])
def test_saved_changes_ask_like_typed_lines(web, recorder, key, command, kind):
    entry = create(web, macro(commands=(command,)))
    typed = send(web, command)
    assert typed.status_code == 403 and typed.json["change"] == kind
    reply = web.post("/api/macros/run", {key: entry[key], "port": "COM7"})
    assert reply.status_code == 403
    assert reply.json["changes"] == [{"n": 1, "change": kind}]
    assert not web.conns["COM7"].wire and not recorder.runs()
    assert "macro_run" not in web.audit.actions()


@pytest.mark.parametrize("consent", [False, True])
def test_play_asks_once_before_even_the_safe_prefix(
        web, recorder, monkeypatch, caplog, consent):
    from tests.test_macro_progress_shows_no_password import finished_on_its_own_thread

    finished_on_its_own_thread(monkeypatch)
    conn = web.conns["COM7"]
    conn._reply = ["ready to continue"]
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    body = macro(commands=("help", "{{CMD}}", "join -a 0 -p {{PASSWORD}}", "reboot"))
    body["steps"][0]["expected_response"] = "ready to continue"
    entry = create(web, body)
    run = {"id": entry["id"], "port": "COM7", "consent": consent,
           "variables": {"CMD": "settings -r", "PASSWORD": "sample-value"}}
    reply = web.post("/api/macros/run", run)
    assert reply.status_code == 403
    assert reply.json == {
        "error": "Confirm the changes to the board.", "needs_confirm": True, "danger": "",
        "changes": [{"n": 2, "change": "reset"}, {"n": 3, "change": "join"},
                    {"n": 4, "change": "restart"}],
        "label": "Step 2. This line resets the board's saved settings.\n"
                 "Step 3. This line joins the board to a network.\n"
                 "Step 4. This line restarts the board. What it was doing ends.",
    }
    assert not conn.wire and not listeners(conn) and not recorder.runs()
    assert not progress and not done and "macro_run" not in web.audit.actions()
    assert "sample-value" not in repr((web.audit.records, caplog.text))

    assert web.post("/api/macros/stop", {}).status_code == 200
    started = web.post("/api/macros/run", dict(run, confirm=True, changes=reply.json["changes"]))
    assert started.status_code == 202 and started.json["offensive"] is False
    assert conn.wire == ["help\n", "settings -r\n", "join -a 0 -p sample-value\n", "reboot\n"]
    assert len(done) == 1 and done[0]["success"]
    assert len(recorder.runs()) == web.audit.actions().count("macro_run") == 1


def test_only_literal_approval_and_the_exact_changes_count(web):
    entry = create(web, macro(commands=("reboot",)))
    run = {"id": entry["id"], "port": "COM7", "consent": True}
    changes = [{"n": 1, "change": "restart"}]
    for confirm in (None, False, 1, "true"):
        reply = web.post("/api/macros/run", dict(run, confirm=confirm, changes=changes))
        assert reply.status_code == 403 and reply.json["changes"] == changes
    wrong_numbers = [[{"n": n, "change": "restart"}] for n in (True, 1.0, "1", 2)]
    for wrong in (None, {}, [], changes * 2, [{"n": 1, "change": "join"}], *wrong_numbers):
        reply = web.post("/api/macros/run", dict(run, confirm=True, changes=wrong))
        assert reply.status_code == 403 and reply.json["changes"] == changes
    assert not web.conns["COM7"].wire


def test_play_checks_the_current_file_even_with_warnings_off(web, settings):
    entry = create(web, macro(commands=("reboot",)))
    run = {"id": entry["id"], "port": "COM7"}
    asked = web.post("/api/macros/run", run)
    assert asked.status_code == 403
    changed = macro(commands=("help", "settings -r"))
    assert put(web, entry["id"], changed, entry["revision"]).status_code == 200
    settings(confirm=False)
    reply = web.post("/api/macros/run", dict(run, confirm=True, changes=asked.json["changes"]))
    assert reply.status_code == 403 and reply.json["changes"] == [{"n": 2, "change": "reset"}]
    assert not web.conns["COM7"].wire


@pytest.mark.parametrize("firmware,relayed", [("", ""), ("lxvenode", "ghost-esp")])
def test_play_rechecks_the_board_even_if_the_line_no_longer_changes_it(
        web, firmware, relayed):
    entry = create(web, macro(commands=("connect lab",)))
    web.dm.set_firmware("COM7", firmware)
    web.dm.get_device("COM7").relayed_firmware = relayed
    run = {"id": entry["id"], "port": "COM7"}
    asked = web.post("/api/macros/run", run)
    assert asked.status_code == 403 and asked.json["changes"] == [{"n": 1, "change": "join"}]
    web.dm.set_firmware("COM7", "marauder", forced=True)
    reply = web.post("/api/macros/run", dict(run, confirm=True, changes=asked.json["changes"]))
    assert reply.status_code == 403 and reply.json["changes"] == [] and reply.json["label"] == ""
    assert not web.conns["COM7"].wire


def test_confirming_a_restart_does_not_allow_a_transmission_added_later(web, recorder):
    entry = create(web, macro(commands=("reboot", "help")))
    run = {"id": entry["id"], "port": "COM7", "consent": False}
    asked = web.post("/api/macros/run", run)
    assert asked.status_code == 403 and asked.json["danger"] == ""
    assert asked.json["changes"] == [{"n": 1, "change": "restart"}]

    changed = macro(commands=("reboot", "attack -t deauth"))
    assert put(web, entry["id"], changed, entry["revision"]).status_code == 200
    plain = web.post("/api/macros/run", run)
    assert plain.status_code == 403 and plain.json["danger"] == "lab-only"
    assert "changes" not in plain.json
    reply = web.post("/api/macros/run", dict(run, confirm=True, changes=asked.json["changes"]))
    assert reply.status_code == 403 and reply.data == plain.data
    assert not web.conns["COM7"].wire and not recorder.runs()
    assert "macro_run" not in web.audit.actions()


def test_a_transmission_asks_first_and_only_a_separate_change_asks_again(web, monkeypatch):
    from tests.test_macro_progress_shows_no_password import finished_on_its_own_thread

    finished_on_its_own_thread(monkeypatch)
    entry = create(web, macro(commands=("join -s", "reboot")))
    run = {"id": entry["id"], "port": "COM7"}
    tx = web.post("/api/macros/run", run)
    assert tx.status_code == 403 and tx.json["danger"] == "lab-only"
    assert "changes" not in tx.json
    change = web.post("/api/macros/run", dict(run, consent=True))
    assert change.status_code == 403 and change.json["danger"] == "lab-only"
    assert change.json["changes"] == [{"n": 2, "change": "restart"}]
    confirmed = dict(run, confirm=True, changes=change.json["changes"])
    for body in (confirmed, dict(confirmed, consent=1), dict(confirmed, consent="true")):
        reply = web.post("/api/macros/run", body)
        assert reply.status_code == 403 and reply.data == tx.data
    assert not web.conns["COM7"].wire
    started = web.post("/api/macros/run", dict(confirmed, consent=True))
    assert started.status_code == 202 and started.json["offensive"] is True
    assert web.conns["COM7"].wire == ["join -s\n", "reboot\n"]


def test_direct_confirmation_still_covers_a_mixed_run(web, monkeypatch):
    from tests.test_macro_progress_shows_no_password import finished_on_its_own_thread

    finished_on_its_own_thread(monkeypatch)
    entry = create(web, macro(commands=("join -s", "reboot")))
    run = {"id": entry["id"], "port": "COM7", "confirm": True}
    reply = web.post("/api/macros/run", run)
    assert reply.status_code == 202 and reply.json["offensive"] is True
    assert web.conns["COM7"].wire == ["join -s\n", "reboot\n"]


def test_a_stop_during_confirmation_prevents_the_start(web, recorder, monkeypatch):
    entry = create(web, macro(commands=("reboot",)))
    run = {"id": entry["id"], "port": "COM7"}
    asked = web.post("/api/macros/run", run)
    assert asked.status_code == 403
    resolve = recorder_module.resolve_macro

    def stop_while_resolving(*args):
        recorder.stop_playback()
        return resolve(*args)

    monkeypatch.setattr(recorder_module, "resolve_macro", stop_while_resolving)
    reply = web.post("/api/macros/run", dict(run, confirm=True, changes=asked.json["changes"]))
    assert reply.status_code == 409 and reply.json["error"] == recorder_module.STOPPED_BEFORE_START
    assert not web.conns["COM7"].wire and not recorder.runs()


def test_a_locked_out_client_cannot_confirm_play(web, monkeypatch):
    entry = create(web, macro(commands=("reboot",)))
    monkeypatch.setattr(web_lockout, "status",
                        lambda ip: {"locked": True, "remaining_secs": 30})
    reply = web.app.test_client().post("/api/macros/run", headers=HDR, json={
        "id": entry["id"], "port": "COM7", "confirm": True})
    assert reply.status_code == 429 and not web.conns["COM7"].wire


def test_run_by_id_runs_that_file_when_another_macro_has_the_same_name(
        web, folder, monkeypatch):
    done = events(web, monkeypatch, "macro_done")
    twins(folder)

    response = web.post("/api/macros/run", {"id": "plain:second", "port": "COM7"})

    assert response.status_code == 202
    assert response.get_json() == {"status": "started", "macro": "Same name", "offensive": False}
    assert finished(done) == {"macro": "Same name", "success": True,
                              "message": "Playback complete"}
    assert web.conns["COM7"].wire == ["stopscan\n"]


def test_the_id_wins_over_the_name_and_the_name_alone_still_runs(web, folder, monkeypatch):
    done = events(web, monkeypatch, "macro_done")
    twins(folder)
    create(web, macro(name="Third", commands=("list -a",)))

    assert web.post("/api/macros/run", {"id": "plain:second", "name": "Third", "port": "COM7"}
                    ).status_code == 202
    finished(done, 1)
    assert web.post("/api/macros/run", {"name": "Third", "port": "COM7"}).status_code == 202
    finished(done, 2)

    assert web.conns["COM7"].wire == ["stopscan\n", "list -a\n"]


def test_run_by_an_id_that_names_no_macro_sends_nothing(web, folder):
    twins(folder)
    (folder / "long.json").write_text(
        json.dumps(macro(name="Long", commands=("x" * 300,))), encoding="utf-8")

    for entry_id, status in (("plain:missing", 404), ("plain:../first", 404), (5, 404),
                             ("plain:long", 400), ("secure:first", 423)):
        response = web.post("/api/macros/run", {"id": entry_id, "port": "COM7"})
        assert response.status_code == status, entry_id
        assert isinstance(response.get_json()["error"], str)
    assert web.post("/api/macros/run", {"port": "COM7"}).status_code == 400
    assert web.conns["COM7"].wire == []


def test_run_by_id_keeps_the_placeholder_and_confirmation_rules(web, folder, monkeypatch):
    done = events(web, monkeypatch, "macro_done")
    entry = create(web, macro(name="Deauth one", commands=("attack -t deauth -c {{CHANNEL}}",)))
    assert entry["dangerous"] is True and entry["variables"] == ["CHANNEL"]
    run = {"id": entry["id"], "port": "COM7"}

    missing = web.post("/api/macros/run", run)
    assert missing.status_code == 400 and missing.get_json()["missing"] == ["CHANNEL"]
    unconfirmed = web.post("/api/macros/run", dict(run, variables={"CHANNEL": "6"}))
    assert unconfirmed.status_code == 403 and unconfirmed.get_json()["needs_confirm"] is True
    assert web.conns["COM7"].wire == []

    started = web.post("/api/macros/run", dict(run, variables={"CHANNEL": "6"}, confirm=True))
    assert started.status_code == 202 and started.get_json()["offensive"] is True
    assert finished(done)["success"] is True
    assert web.conns["COM7"].wire == ["attack -t deauth -c 6\n"]


def checked(expected):
    body = macro(name="Checked", commands=("scanall", "stopscan"))
    body["steps"][0]["expected_response"] = expected
    return body


def reply_rig(rig, recorder, reply):
    conn = rig.open("COM7", firmware="marauder", reply=reply)
    rig.start(macro_recorder=recorder)
    return conn


def listeners(conn):
    return [cb for cb in conn._cbs if isinstance(getattr(cb, "__self__", None), ReplyReader)]


def test_a_step_whose_reply_matches_lets_the_macro_go_on(rig, recorder, monkeypatch):
    conn = reply_rig(rig, recorder, ("Starting AP scan", "Stop with stopscan"))
    done = events(rig, monkeypatch, "macro_done")
    entry = create(rig, checked("Starting (AP|station) scan"))

    assert rig.post("/api/macros/run", {"id": entry["id"], "port": "COM7"}).status_code == 202

    assert finished(done) == {"macro": "Checked", "success": True,
                              "message": CHECK_MET_WORDS}
    assert conn.wire == ["scanall\n", "stopscan\n"]
    assert listeners(conn) == []


def test_a_step_whose_reply_does_not_match_stops_the_macro_there(rig, recorder, monkeypatch):
    conn = reply_rig(rig, recorder, ("ERROR: unknown command",))
    done = events(rig, monkeypatch, "macro_done")
    entry = create(rig, checked("Starting AP scan"))

    assert rig.post("/api/macros/run", {"id": entry["id"], "port": "COM7"}).status_code == 202

    result = finished(done)
    assert result["success"] is False and "the reply did not match" in result["message"]
    # The macro's own stop still goes to the board, and its end says so.
    assert conn.wire == ["scanall\n", "stopscan\n"]
    assert "Stop step 2 was sent." in result["message"]
    assert listeners(conn) == []


def test_a_board_that_says_nothing_fails_the_check(rig, recorder, monkeypatch):
    monkeypatch.setattr(recorder_module, "_RESPONSE_TIMEOUT_S", 0.2)
    conn = reply_rig(rig, recorder, ())
    done = events(rig, monkeypatch, "macro_done")
    entry = create(rig, checked("Starting AP scan"))

    assert rig.post("/api/macros/run", {"id": entry["id"], "port": "COM7"}).status_code == 202

    assert finished(done)["success"] is False
    assert conn.wire == ["scanall\n", "stopscan\n"]


def test_the_reply_to_one_step_is_not_read_as_the_reply_to_the_next(rig, recorder, monkeypatch):
    # The board answers "ok" to everything. The second step expects text only the first could
    # have matched, so it must fail on its own reply.
    monkeypatch.setattr(ReplyReader, "QUIET_SECONDS", 0.05)
    conn = reply_rig(rig, recorder, ("ok",))
    done = events(rig, monkeypatch, "macro_done")
    body = macro(name="Two checks", commands=("first", "second"))
    body["steps"][0]["expected_response"] = "ok"
    body["steps"][1]["expected_response"] = "ok\\nok"
    entry = create(rig, body)

    assert rig.post("/api/macros/run", {"id": entry["id"], "port": "COM7"}).status_code == 202

    result = finished(done)
    assert result["success"] is False and "Step 2 of 2" in result["message"]
    assert conn.wire == ["first\n", "second\n"]


def test_a_macro_without_a_check_listens_to_nothing(rig, recorder, monkeypatch):
    conn = reply_rig(rig, recorder, ("ok",))
    done = events(rig, monkeypatch, "macro_done")
    entry = create(rig, macro())
    before = list(conn._cbs)

    assert rig.post("/api/macros/run", {"id": entry["id"], "port": "COM7"}).status_code == 202

    assert finished(done)["success"] is True
    assert conn._cbs == before
