"""Drive through a signed-in workspace, with a local store and an in-memory board feed."""

import json
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.config import settings
from src.core.drive import service
from src.core.drive.board_feed import BoardSource
from src.core.drive.store import SessionStore
from src.core.field.geo import Fix
from src.core.uploads import keys
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import KEPT_HERE, LATER, ServiceProvider, UploadQueue
from src.security import access_gate
from src.security.macro_storage_owner import storage_fence
from src.ui.web import gate_api
from tests.support.gate_home import GateHome
from tests.test_board_road import BoardInput
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/capture/drive"


def AUTOMATIC():  # noqa: N802
    return {"uploads": {"auto_upload": True}}


@contextmanager
def opened(root):
    with (
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        field.health = lambda: {}
        ingestor = BoardInput()
        # Three callers of opened still check registration counts under the old names.
        ingestor.add_event_observer = ingestor.feed.on = Mock(wraps=ingestor.feed.on)
        ingestor.remove_event_observer = ingestor.feed._close = Mock(wraps=ingestor.feed._close)
        field._services.update(
            boards=BoardSource(ingestor, field.hub, field.device_manager),
            drive_store=SessionStore(root),
            position=SimpleNamespace(
                status=lambda: dict(usable=True, sure=True, age_seconds=1.25),
                nearest=lambda at: Fix(at, 1.5, 2.5, None, None, None, None, 3, "3d", 5,
                                       "manual", True),
            ),
            alert_watch=SimpleNamespace(start=lambda *_: None, stop=lambda: None),
            drive=service.build(field),
        )
        client, headers = sign_in(app)
        yield client, headers, field, ingestor


@pytest.fixture
def workspace(tmp_path):
    with opened(tmp_path) as (client, headers, field, ingestor):
        boot = bootstrap(client, PAGE)[1]

        def send(command, data=None, decision=None, *, forwarded=False, **changes):
            origin = {"Forwarded": "for=192.0.2.1"} if forwarded else {}
            event = dict(id=command, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=client.get(COMMANDS, headers=origin).json["revision"],
                         request=data or {})
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": "true"} if decision else {}
            return client.post(INVOKE, headers=headers | extra | origin, json=event | changes)

        yield send, field, ingestor, boot


def preflight(send):
    response = send("drive.preflight", {"board": "USB-A"})
    assert response.status_code == 200, response.json
    check = response.json["result"]
    assert check["ok"], check
    return {"board": "USB-A", "check": check["check"]}


def start(send):
    data = preflight(send)
    review = send("drive.begin", data)
    assert review.status_code == 428, review.json
    started = send("drive.begin", data, review.json["decision"])
    assert started.status_code == 200, started.json
    return started.json["result"]["record"]


def observe(ingestor):
    ingestor.publish("ap_found", dict(bssid="02:00:00:00:00:01", ssid="password=private",
                                      rssi=-45, channel=1), "USB-A", wall=time())


def test_passive_observations_stop_save_and_report(workspace):
    send, field, ingestor, _ = workspace
    record = start(send)
    observe(ingestor)
    query = {"record": record, "cursor": 0}
    status = send("drive.monitor", query).json["result"]
    assert status["record"] == record
    assert status["position"] == {"usable": True, "sure": True, "age_seconds": 1.25}
    assert status["sources"][0]["wifi"] == 1
    assert status["rows"][0]["source"] == "USB-A"
    assert "private" not in str(status) and "02:00" not in str(status)
    query["cursor"] = status["next_cursor"]
    assert not send("drive.monitor", query).json["result"]["rows"]
    assert send("drive.finish", {"record": "wrong"}).status_code == 409
    assert field.service("drive").state()["active"]
    saved = send("drive.finish", {"record": record})
    assert saved.json["result"]["state"] == "stopped"
    assert not ingestor.feed.handlers()
    summary = send("drive.summary", {"record": record}).json["result"]
    assert summary["overview"]["wifi"] == 1 and summary["state"] == "ok"
    assert send("drive.summary", {"record": "../unlisted"}).status_code == 404


def test_review_binds_board_preferences_and_revision(workspace):
    send, field, ingestor, boot = workspace
    data = preflight(send)
    assert send("drive.begin", data, revision=boot["revision"] + 1).status_code == 409
    assert send("drive.begin", data | {"board": "USB-B"}).status_code == 409
    assert send("drive.begin", data | {"check": ""}).status_code == 409
    decision = send("drive.begin", data).json["decision"]
    field.load_settings = lambda: {"drive": {"row_policy": "full"}}
    assert send("drive.begin", data, decision).status_code == 409
    field.load_settings = lambda: {}
    data = preflight(send)
    decision = send("drive.begin", data).json["decision"]
    field.load_settings = AUTOMATIC
    assert send("drive.preflight", {"board": "USB-A"}).json["result"]["ok"]
    assert send("drive.begin", data, decision).status_code == 409
    field.device_manager.get_device("USB-A").connected = False
    check = send("drive.preflight", {"board": "USB-A"}).json["result"]
    assert not check["ok"] and not check["boards"] and check["reason"]
    ingestor.feed.on.assert_not_called()


def test_emergency_stop_keeps_drive_local(workspace):
    send, field, ingestor, _ = workspace
    record = start(send)
    observe(ingestor)
    field.load_settings = AUTOMATIC
    assert send("drive.halt").status_code == 200
    assert not field.service("drive").state()["active"]
    assert field.service("drive_store").load(record).state == "stopped"


@pytest.mark.parametrize("forwarded", [True, False])
@pytest.mark.parametrize("command", ["drive.finish", "drive.finishUpload", "drive.halt"])
def test_stops_remain_available_after_access_changes(workspace, forwarded, command):
    send, field, ingestor, _ = workspace
    uploads = field._services["uploads"] = Mock()
    uploads.offer.return_value = {}
    record = start(send)
    observe(ingestor)
    if not forwarded:
        field.local_only = False
    assert send("drive.preflight", {"board": "USB-A"}, forwarded=forwarded).status_code == 403
    denied = send("drive.begin", {"board": "USB-A", "check": ""}, forwarded=forwarded)
    assert denied.status_code == 403
    request = {"record": record}
    field.load_settings = AUTOMATIC
    if command == "drive.halt":
        request = {}
    stopped = send(command, request, forwarded=forwarded)
    assert stopped.status_code == 200, stopped.json
    assert not field.service("drive").state()["active"]
    assert field.service("drive_store").load(record).state == "stopped"
    assert not ingestor.feed.handlers()
    assert uploads.offer.called is (command != "drive.halt")


@pytest.fixture
def uploading(workspace):
    """The drive page with the switch on and two services that hold a key."""
    send, field, ingestor, _ = workspace
    field.load_settings = AUTOMATIC
    uploads = field._services["uploads"] = Mock()
    uploads.ready.return_value = ["WiGLE", "Wardrift"]
    uploads.offer.return_value = {"queued": 2, "said": "Queued 1 file for WiGLE and Wardrift."}
    return send, field, ingestor, uploads


def test_the_review_names_the_services_and_a_stop_makes_one_offer(uploading):
    send, field, ingestor, uploads = uploading
    words = send("drive.begin", preflight(send)).json["consequences"]
    assert ("Upload on its own is on. Ending this drive with Stop, save and upload sends its "
            "finished files to WiGLE and Wardrift. Stop and save, End drive locally and STOP ALL "
            "keep them here.") in words
    record = start(send)
    observe(ingestor)
    assert send("drive.monitor", {"record": record, "cursor": 0}).json["result"]["auto"]
    uploads.offer.assert_not_called()
    ended = send("drive.finishUpload", {"record": record}).json["result"]
    assert ended["said"] == "Queued 1 file for WiGLE and Wardrift."
    uploads.offer.assert_called_once()
    assert not uploads.offer.call_args.kwargs["imported"]


def test_only_a_page_that_lists_the_drive_says_what_its_upload_came_to(uploading):
    send, field, ingestor, uploads = uploading
    record = start(send)
    observe(ingestor)
    send("drive.finishUpload", {"record": record})
    ask = {"record": "", "cursor": 0}
    said = uploads.offer.return_value["said"]
    assert send("drive.monitor", ask).json["result"]["said"] == said
    field.service("drive")._uploads.session_id = "a drive this page does not list"
    assert send("drive.monitor", ask).json["result"]["said"] == ""


def test_a_key_saved_after_the_check_makes_the_start_stale(uploading):
    send, _, _, uploads = uploading
    data = preflight(send)
    decision = send("drive.begin", data).json["decision"]
    uploads.ready.return_value = ["WiGLE", "WDG Wars", "Wardrift"]
    assert send("drive.begin", data, decision).status_code == 409


def test_without_a_key_the_review_says_nothing_is_sent(uploading):
    send, field, _, uploads = uploading
    uploads.ready.return_value = []
    words = send("drive.begin", preflight(send)).json["consequences"]
    assert "Upload on its own is on. No service has a usable key" in words
    field.load_settings = lambda: {}
    words = send("drive.begin", preflight(send)).json["consequences"]
    assert "Upload on its own" not in words


@pytest.mark.parametrize("case", ["operator", "viewer", "Stop and save", "switched off",
                                  "STOP ALL first"])
def test_only_an_operator_who_asks_for_the_upload_sends(uploading, tmp_path, monkeypatch, case):
    send, field, ingestor, _ = uploading
    provider = Mock(spec=["describe", "eligible", "send"])
    provider.describe.return_value = {"label": "WiGLE", "configured": True}
    provider.eligible.return_value = {"eligible": True, "reason": ""}
    provider.send.return_value = {"ok": False, "state": "rejected", "detail": ""}
    queue = field._services["uploads"] = UploadQueue(
        Ledger(tmp_path / "ledger.json"), lambda: field.load_settings(), None, {"wigle": provider})
    if case == "switched off":
        field.load_settings = lambda: {}
    record = start(send)
    observe(ingestor)
    drive = field.service("drive")
    if case == "viewer":
        monkeypatch.setattr(gate_api, "allows_operator", lambda vault: False)
    elif case == "STOP ALL first":
        fetch, told = field.service, []

        def service(name):
            if name == "drive" and not told:
                # The order STOP ALL tells them in, once the request is here.
                told.append(name)
                field._order.ask()
                queue.cancel_all()
            return fetch(name)

        monkeypatch.setattr(field, "service", service)
    reply = send("drive.finish" if case == "Stop and save" else "drive.finishUpload",
                 {"record": record})
    assert reply.status_code == 200, reply.json
    queue.wait_idle(10)
    assert not drive.state()["active"]
    assert field.service("drive_store").load(record).state == "stopped"
    assert provider.send.called is (case == "operator")
    assert reply.json["result"]["said"] == {
        "operator": "Queued 1 file for WiGLE.",
        "STOP ALL first": "STOP ALL came first. Nothing was queued.",
        "Stop and save": "",
    }.get(case, "Saved on this computer. Nothing was queued.")


@pytest.mark.parametrize("holds", ["the settings", "the settings as they are read", "the queue"])
@pytest.mark.parametrize("command", ["drive.finish", "drive.finishUpload", "drive.halt"])
def test_a_stop_is_answered_whatever_holds_the_upload_up(uploading, tmp_path, command, holds):
    send, field, ingestor, _ = uploading
    record = start(send)
    observe(ingestor)

    def load():
        if holds == "the settings as they are read" and not holder.ident:
            holder.start()
            assert held.wait(10)
        with settings._WRITE_LOCK:
            return AUTOMATIC()

    provider = Mock(spec=["describe", "eligible", "send"])
    provider.describe.return_value = {"label": "WiGLE", "configured": True}
    provider.eligible.return_value = {"eligible": True, "reason": ""}
    provider.send.return_value = {"ok": False, "state": "rejected", "detail": ""}
    field.load_settings = load
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), load, None, {"wigle": provider})
    drive = field.service("drive")
    drive._uploads.queue = field._services["uploads"] = queue
    held, let_go, replies = threading.Event(), threading.Event(), []

    def hold():
        with queue._lock if holds == "the queue" else settings._WRITE_LOCK:
            held.set()
            let_go.wait(30)

    holder = threading.Thread(target=hold)
    asks = threading.Thread(target=lambda: replies.append(
        send(command, {} if command == "drive.halt" else {"record": record})))
    try:
        if holds != "the settings as they are read":
            holder.start()
            assert held.wait(10)
        asks.start()
        asks.join(10)
        assert replies and replies[0].status_code == 200
        assert not drive.running()
        assert field.service("drive_store").load(record).state == "stopped"
    finally:
        let_go.set()
        if holder.ident:
            holder.join()
        asks.join()
    uploads = command == "drive.finishUpload"
    if uploads:
        assert replies[0].json["result"]["said"] == (
            "The drive is saved. Its files are still being made ready. They are queued when that "
            "is done, if uploads are on.")
    said = {"drive.finishUpload": "Queued 1 file for WiGLE.",
            "drive.finish": "Saved on this computer. Nothing was queued."}.get(command, "")
    for _ in range(40):
        status = send("drive.monitor", {"record": "", "cursor": 0}).json["result"]
        if status["said"] == said:
            break
        sleep(0.25)
    assert (status["state"], status["said"]) == ("stopped", said)
    assert queue.wait_idle(10) and provider.send.called is uploads


@pytest.mark.parametrize("held", ["closed vault", "held fence"])
def test_a_stop_never_waits_for_a_key(uploading, tmp_path, monkeypatch, held):
    send, field, ingestor, _ = uploading
    record = start(send)
    observe(ingestor)
    (tmp_path / "gate").mkdir()
    handle = GateHome.make(tmp_path / "gate", monkeypatch).with_password()
    field._services["uploads"] = None
    monkeypatch.setattr(keys, "_opened", None)
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), AUTOMATIC, None,
                        {"wigle": ServiceProvider("wigle", transport=Mock(side_effect=AssertionError))})
    field.service("drive")._uploads.queue = queue
    asked, let_go = threading.Event(), threading.Event()

    def hold():
        with storage_fence():
            asked.set()
            let_go.wait(30)

    holder = threading.Thread(target=hold)
    if held == "held fence":
        monkeypatch.setattr(access_gate, "_CURRENT_VAULT", handle)
        holder.start()
        assert asked.wait(10)
    began = monotonic()
    try:
        reply = field.service("drive").stop(record, keep=True)
        assert reply.state == "stopped" and monotonic() - began < 10
    finally:
        let_go.set()
        if holder.ident:
            holder.join()
        access_gate.revoke_current_vault()
    assert field.service("drive")._uploads.result["said"] == (
        "No service has a usable key. Nothing was queued.")


def test_only_a_local_unfiltered_document_can_start(tmp_path):
    with opened(tmp_path) as (client, headers, field, ingestor):
        saved = field.service("drive_store").create("live", "Earlier")
        boot = bootstrap(client, PAGE + "?run=" + saved.id)[1]
        event = dict(id="drive.preflight", documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=client.get(COMMANDS).json["revision"],
                     request={"board": "USB-A"})
        assert client.post(INVOKE, json=event).status_code == 403
        remote = headers | {"Forwarded": "for=192.0.2.1"}
        assert client.post(INVOKE, json=event, headers=remote).status_code == 403
        result = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert not result["ok"] and "saved session" in result["reason"]
        ingestor.feed.on.assert_not_called()


@pytest.mark.parametrize(("status", "message"), [
    (409, "Drive could not start. A recording was kept. Check saved drives."),
    (503, "Drive could not start. Recording or input status is uncertain. "
          "Check saved drives and inputs before retrying."),
])
def test_refused_drive_reports_what_was_kept(workspace, monkeypatch, status, message):
    send, field, _, _ = workspace
    data = preflight(send)
    token = send("drive.begin", data).json["decision"]
    watch = field.service("alert_watch")
    source = field.service("boards")
    stop = source.stop

    def close():
        stop()
        return {"lost": 1, "ok": status != 503}

    monkeypatch.setattr(source, "stop", close)
    monkeypatch.setattr(watch, "start", lambda *_: {"ok": False, "reason": "private refusal"})
    reply = send("drive.begin", data, token)
    assert reply.status_code == status, reply.json
    assert reply.json["error"] == message
    assert "private refusal" not in reply.get_data(as_text=True)


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    # What the upload queue came to, which a test changes after the stop was answered.
    offered = {"said": LATER}
    with TemporaryDirectory() as folder, opened(Path(folder)) as (client, _, field, ingestor):
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("tell") == "queued":
                offered["said"] = "Queued 1 file for WiGLE and Wardrift."
                print("true", flush=True)
                continue
            if "tell" in message:
                load = field.load_settings
                field.load_settings = lambda: {**load(), **AUTOMATIC()}
                uploads = field._services["uploads"] = Mock()
                uploads.ready.return_value = ["WiGLE", "Wardrift"]
                uploads.admit.return_value = 0
                uploads.offer = lambda files, imported, asked_at: (
                    {"said": KEPT_HERE} if asked_at < 0 else offered)
                print("true", flush=True)
                continue
            if "body" in message:
                # panel-page.cjs keeps its own watch on what leaves the page.
                answer = respond(client, message)
                if message["path"] == INVOKE and json.loads(answer["body"]).get("id") == "drive.begin":
                    if answer["status"] == 200:
                        observe(ingestor)
                print(json.dumps(answer), flush=True)
                continue
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {
                PAGE, COMMANDS, INVOKE, "/api/work/query", "/api/broadcast/intent", "/api/drive/warnings",
            }
            if path == "/api/broadcast/intent":
                assert json.loads(message["data"]) == {"verb": "stop_all"}
                assert not client.application.config.get("cc_hub")
            reply = client.open(**message)
            if path == INVOKE and reply.status_code == 200 and reply.json["id"] == "drive.begin":
                observe(ingestor)
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
