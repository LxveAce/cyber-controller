import hashlib
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import jsonify, request

from src.core import log_files
from src.core.cross_comm import EventBus, EventHistory
from src.security import audit_trail
from src.ui.web import gate_api
from src.ui.web.app import create_app
from src.ui.web.workspace.kit.dispatch import OPEN
from tests.workspace.bench import Bench
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import INVOKE, bootstrap, factory, sign_in

HISTORY = "/work/reports/history"
OLD = "audit.1.jsonl"
APP = "cyber-controller-1.log"


def test_signed_in_history_has_a_production_page():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client, HISTORY)[1]
        assert "history" not in boot["legacyPages"]
        assert "history" not in boot["disconnected"]


@contextmanager
def opened(folder):
    bus = EventBus()
    hub = SimpleNamespace(events=EventHistory(lambda: 0))
    audit_trail.AuditTrail(folder / OLD).record("app_start")
    trail = audit_trail.AuditTrail(folder / "audit.jsonl")
    (folder / APP).write_bytes(b"older")
    (folder / log_files.NAME).write_bytes(b"active")

    def make(devices, flash, unused, pool, **kwargs):
        return create_app(devices, flash, bus, pool, audit=trail, **kwargs)

    with (patch.dict(os.environ, CC_WEB_USER="tester", CC_WEB_PASS="test-pass-123"),
          patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError),
          patch("tests.workspace.test_dispatch.create_app", make),
          patch.object(log_files, "folder", return_value=str(folder)),
          patch.object(log_files, "_writes_to",
                       side_effect=lambda _, p: Path(p).name == log_files.NAME),
          factory() as app):
        app.config.update(WORKSPACE_ENABLED=True, cc_hub=hub)
        client, headers = sign_in(app)
        field = app.extensions["cc_field"]
        field.limited = lambda: False
        yield SimpleNamespace(client=client, app=app, field=field, headers=headers, trail=trail,
                              folder=folder, bus=bus, hub=hub)


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as desk:
        desk.bench = Bench(desk.client, "history")
        yield desk


READS = {"refresh", "activity.refresh", "check", "session", "review", "logs.refresh"}
ACTS = {"download": ["SHARES"], "clear": ["ERASES", "ADMIN"],
        "delete": ["ERASES", "ADMIN"], "remove": ["ERASES"]}


def post(desk, name, data, decision=None, headers=None):
    b = desk.bench
    headers = desk.headers if headers is None else headers
    if decision:
        headers = {**headers, "X-Workspace-Confirm": "true", "X-Workspace-Decision": decision}
    event = dict(id="history." + name, registryRevision=b.snapshot()["revision"],
                 documentId=b.document, revision=b.boot["revision"], request=data)
    return desk.client.post(INVOKE, json=event, headers=headers)


def test_all_bindings_and_viewer_access(desk):
    commands = {row["id"][8:]: row for row in desk.bench.snapshot()["commands"]
                if row["page"] == "history"}
    assert commands.keys() == READS | ACTS.keys()
    for name, row in commands.items():
        assert row["context"] == ["document"] and row["handler"] == row["id"]
        assert row["hosts"] == ["browser", "webview", "qtwebengine"]
        assert row["dangerClass"] == ACTS.get(name, ["READ"])
        assert row["roles"] == (["operator"] if name in ACTS else ["operator", "viewer"])
        assert row["confirmation"] == ("required" if name in ACTS else "none")
    for name in ("clear", "delete"):
        needs = commands[name]["prerequisites"]
        assert {r["capability"] for r in needs} == {"madeHere", "localOnly"}
    with patch.object(gate_api, "allows_operator", return_value=False):
        for name in READS:
            assert desk.bench.send("history." + name).state == "done", name
        for name, data in [("remove", {"file": APP}), ("clear", {"current": ""}),
                           ("delete", {"file": OLD, "first": None, "current": ""}),
                           ("download", {"digest": "0" * 64})]:
            assert post(desk, name, data).status_code == 403


def test_records_show_only_display_fields_and_real_outcomes(desk):
    desk.trail.record("unknown_action", {"port": "Demo A", "repeats": 0, "command": "private"})
    activity = desk.bench.send("history.activity.refresh").result
    assert "private" not in json.dumps(activity) and "path" not in activity
    assert activity["records"][0] == dict(
        at=desk.trail.entries[-1].timestamp, action="unknown_action", words="", port="Demo A",
        repeats=0)
    assert [f["eligible"] for f in activity["files"]] == [True, False]
    outcomes = ["success", "sent", "failed", "partial", "unknown", "skipped", "held"]
    for value in outcomes:
        desk.bus.publish("action.executed", {"status": value, "action": "Read"})
    desk.hub.events.record("target.added", {"ssid": "<b>row</b>", "rssi": 0})
    answer = desk.bench.send("history.refresh").result
    assert [row["status"] for row in answer["actions"]["records"]] == outcomes
    assert answer["records"][0]["name"] == "<b>row</b>" and answer["records"][0]["rssi"] == 0


def test_activity_keeps_serial_port_names_without_exposing_other_paths(desk):
    ports = ["COM7", "/dev/ttyUSB0", "/dev/cu.usbserial-210", "/dev/tty.usbmodem01"]
    for port in [*ports, "/home/name/file", "/dev/../private", "/dev/ttyUSB0/extra"]:
        desk.trail.record("board_read", {"port": port})
    rows = desk.bench.send("history.activity.refresh").result["records"]
    assert [row["port"] for row in rows[:7]] == ["", "", "", *reversed(ports)]


def test_only_the_latest_export_of_this_document_can_be_saved(desk):
    b = desk.bench
    desk.trail.record("backup", {"command": "private", "records": 0})
    preview = b.send("history.review").result
    digest = hashlib.sha256(preview["text"].encode()).hexdigest()
    assert digest == preview["digest"] and "private" not in preview["text"]
    assert json.loads(preview["text"])["records"][-1]["action"] == "backup"
    assert b.send("history.download", digest="0" * 64).code == "stale"
    other = Bench(desk.client, "history")
    assert other.send("history.download", digest=digest).code == "stale"
    offer = post(desk, "download", {"digest": digest})
    assert offer.status_code == 428
    desk.trail.record("app_start")
    assert b.send("history.download", digest=digest).result == {"digest": digest}
    replacement = b.send("history.review").result["digest"]
    assert replacement != digest
    assert post(desk, "download", {"digest": digest}, offer.json["decision"]).status_code == 409
    assert b.send("history.download", digest=digest).code == "stale"
    with patch.dict(desk.app.view_functions, activity_log_export=lambda: jsonify({"secret": 0})):
        assert b.send("history.review").state == "refused"
    assert b.send("history.download", digest=replacement).code == "stale"
    for entry in desk.trail.entries:
        if entry.action.startswith("workspace"):
            assert preview["text"] not in str(entry.details)


def test_export_selections_end_with_the_document_and_sign_in(desk):
    pending = desk.app.extensions["cc_staged"].pending
    first = desk.bench
    assert first.send("history.review").state == "done"
    assert any(owner.document == first.document for owner in pending)
    for _ in range(OPEN):
        latest = Bench(desk.client, "history")
    assert not any(owner.document == first.document for owner in pending)
    assert latest.send("history.review").state == "done"
    with desk.client.session_transaction() as signed_in:
        signed_in.pop("desktop")
    assert desk.client.post("/api/sign-out", headers=desk.headers, json={}).status_code == 200
    assert not pending


def test_stale_changed_current_and_unlisted_files_never_reach_delete(desk):
    b = desk.bench
    first = desk.trail.described_files()[0]["first"]
    delete = dict(file=OLD, first=first, current="")
    with (patch.object(desk.trail, "delete_oldest") as deleted,
          patch.object(log_files, "delete") as removed):
        assert post(desk, "delete", dict(file=OLD, current="")).status_code == 409
        assert post(desk, "delete", dict(delete, extra=0)).status_code == 409
        for field in ("../hidden", "CON.log", "unknown.log", log_files.NAME):
            assert b.send("history.remove", file=field).state == "refused"
        for fields in (dict(delete, first=None), dict(delete, file="audit.jsonl")):
            assert post(desk, "delete", fields).status_code == 409
        for name, fields in [("delete", delete), ("remove", {"file": APP})]:
            token = post(desk, name, fields).json["decision"]
            with (desk.folder / fields["file"]).open("ab") as stream:
                stream.write(b"changed\n")
            assert post(desk, name, fields, token).status_code in (403, 409)
        deleted.assert_not_called()
        removed.assert_not_called()


@pytest.mark.parametrize("command", ["delete", "remove"])
def test_file_changes_after_dispatchers_last_check_before_the_view(desk, command):
    activity = command == "delete"
    data = {"file": OLD if activity else APP}
    if activity:
        data.update(first=desk.trail.described_files()[0]["first"], current="")
    path = desk.folder / data["file"]
    audit = desk.field.audit

    def change_on_start(action, **facts):
        audit(action, **facts)
        if action == "workspace_started":
            with path.open("ab") as stream:
                stream.write(b"changed\n")

    endpoint = "activity_log_file_delete" if activity else "api_log_delete"
    view = Mock(side_effect=AssertionError)
    with (patch.object(desk.field, "audit", change_on_start),
          patch.dict(desk.app.view_functions, {endpoint: view})):
        result = desk.bench.send("history." + command, **data)
    assert path.read_bytes().endswith(b"changed\n")
    view.assert_not_called()
    assert result.code == "stale" and "file changed" in result.reason


@pytest.mark.parametrize("command", ["delete", "remove"])
def test_decorated_delete_preserves_auth_token_headers_arguments_and_audit(desk, command):
    activity = command == "delete"
    endpoint = "activity_log_file_delete" if activity else "api_log_delete"
    data = {"file": OLD if activity else APP}
    if activity:
        (desk.folder / OLD).write_bytes(b"unreadable\n")
        data.update(first=None, current="word-in-test")
    view = desk.app.view_functions[endpoint]
    seen = []

    def watch(**given):
        seen.append((given, request.method, request.get_json(), request.host,
                     request.headers.get("X-CSRF-Token")))
        return view(**given)

    assert post(desk, command, data, headers={}).status_code == 403
    event = {"id": "history." + command, "request": data}
    assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
    if activity:
        for key in ("Forwarded", "X-Forwarded-For", "X-Real-IP"):
            headers = desk.headers | {key: "192.0.2.1"}
            assert post(desk, command, data, headers=headers).status_code == 403
        assert post(desk, "clear", {"current": ""},
                    headers=desk.headers | {"Forwarded": "for=192.0.2.1"}).status_code == 403
    with patch.dict(desk.app.view_functions, {endpoint: watch}):
        assert desk.bench.send("history." + command, confirm=False, **data).status == 428
        assert not seen
        sent = desk.bench.send("history." + command, **data)
    assert sent.state == "done", sent
    body = {k: v for k, v in data.items() if k != "file"}
    assert seen == [({"name": data["file"]}, "POST", body, "localhost", desk.bench.csrf)]
    assert not (desk.folder / data["file"]).exists()
    if activity:
        assert sent.result["lines"] == 1 and sent.result["removed"] == 0
        assert sent.result["recorded"] == "written"
    actions = [entry.action for entry in desk.trail.entries]
    assert ("activity_log_file_deleted" if activity else "log_file_delete") in actions
    assert {"workspace_review", "workspace_accepted", "workspace_started"} <= set(actions)
    assert "word-in-test" not in str(desk.trail.entries) + sent.review + str(sent.result)


def test_proof_is_bound_and_never_replaces_the_routes_own_words(desk):
    with patch.object(desk.trail, "clear", side_effect=audit_trail.NotCleared("held")) as clear:
        with patch.object(gate_api.access_gate, "prove", return_value=(False, "Proof refused.")):
            assert desk.bench.send("history.clear", current="wrong").reason == "Proof refused."
        token = post(desk, "clear", {"current": "one"}).json["decision"]
        assert post(desk, "clear", {"current": "two"}, token).status_code == 403
        clear.assert_not_called()
        result = desk.bench.send("history.clear", current="activity")
        assert result.state == "refused"
        assert "The activity log could not be cleared. The system said: held." in result.reason
        clear.assert_called_once()
    with patch.object(desk.trail, "clear", side_effect=audit_trail.LogBusy):
        assert "Nothing was removed" in desk.bench.send("history.clear", current="").reason
    with patch.object(desk.trail, "clear", side_effect=audit_trail.NotRecorded("held")):
        partial = desk.bench.send("history.clear", current="").result
        assert partial["partial"] and "only in part" in partial["message"]
    with patch.object(desk.trail, "copies", return_value=["mend.log"]):
        result = desk.bench.send("history.clear", current="")
        assert result.result["removed"] > 1 and "mend.log" in result.result["message"]
        assert "before confirmation" in result.review
        assert desk.trail.entries[0].action == "log_cleared"


def tell(desk, action):
    trail, events = desk.trail, desk.hub.events
    if action == "seed":
        for index in range(12):
            events.record("target.added", {"ssid": f"<b>Tree {index}</b>", "rssi": 0})
            desk.bus.publish("action.executed", {"action": f"Read {index}", "status": "sent"})
        with patch.object(trail, "_now", return_value="2026-01-01T12:00:00+00:00"):
            for port in ("Demo A", "Demo AB", "/dev/ttyUSB0", "/dev/cu.usbmodem01"):
                trail.record("board_read", {"port": port, "repeats": 0, "command": "private-line"})
            trail.record("backup", {"port": "Demo A"})
        for _ in range(11):
            trail.record("board_read", {"port": "Demo A"})
    elif action == "arrive":
        events.record("route.fired", {"words": "New arrival"})
        desk.bus.publish("action.executed", {"action": "Later", "status": "partial"})
        trail.record("device_connect")
    elif action == "rollback":
        desk.hub.events = EventHistory(lambda: 0)
        desk.hub.events.record("target.cleared", {"count": 0})
    elif action in ("connect", "disconnect"):
        desk.field.device_manager.get_device("USB-B").connected = action == "connect"
    elif action == "check failed":
        trail.verify_integrity = Mock(side_effect=OSError)
    elif action == "broken":
        trail.verify_integrity = lambda: (False, 1)
    elif action == "incomplete":
        trail.verify_integrity = lambda: (True, -1)
        trail.unread = trail.unchecked = lambda: 1
    elif action == "restore":
        for method in ("verify_integrity", "unread", "unchecked", "not_written", "clear"):
            vars(trail).pop(method, None)
    elif action == "missing":
        trail.not_written = lambda: {"records": None}
    elif action == "busy":
        trail.clear = Mock(side_effect=audit_trail.LogBusy())
    elif action == "partial":
        trail.clear = Mock(side_effect=audit_trail.NotRecorded("held"))
    elif action == "change log":
        (desk.folder / APP).write_bytes(b"replacement")
    elif action == "session loss":
        desk.app.view_functions["session_activity"] = lambda: (jsonify(error="Unavailable"), 503)
    elif action == "unavailable":
        desk.app.view_functions["activity_log"] = lambda: (jsonify(error="Unavailable"), 503)
    else:
        raise ValueError(action)
    return True


def serve():
    with TemporaryDirectory() as folder, opened(Path(folder)) as desk:
        tell(desk, "seed")
        script = SimpleNamespace(stdout=sys.stdin, kill=lambda: None)
        for line in lines_of(script):
            message = json.loads(line)
            if "tell" in message:
                answer = tell(desk, message["tell"])
            else:
                with desk.client.open(message["path"], method=message["method"],
                                      headers=message["headers"], data=message["body"]) as response:
                    answer = dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))
            print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
