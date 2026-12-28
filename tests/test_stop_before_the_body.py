"""A STOP ALL that lands while a request is still being sent keeps its scan or macro from starting.

Each body here asks for STOP ALL the first time it is read, at the app's own door and with a
second client of the same person, and gives its bytes once that was answered. The scans run on
stand-in engines and loopback transports, the macro on a stand-in port.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from io import BytesIO
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from flask import current_app, request, session

from src.core import safety
from src.core.macro_recorder import STOPPED_BEFORE_START, Macro, MacroRecorder, MacroStep
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService, ReconStopped
from src.ui.web.field_wiring import FieldContext, upload_stop_count
from src.ui.web.workspace.kit import bindings
from tests.test_web_broadcast_intents import ws  # noqa: F401
from tests.test_web_recon_api import BUILTIN, rig, settings  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_registry import command
from tests.workspace.test_wire_scan_run import QUIET, hosts, wire  # noqa: F401

SCANS, MACROS, INTENT = "/api/recon/scans", "/api/macros/run", "/api/broadcast/intent"
NMAP_SCAN = {"engine": "nmap", "targets": "127.0.0.1"}
#: The most a test waits for another thread. No test is paced by it.
WAIT = 60


class Body:
    """The bytes of a request. *first* runs before any of them is given, and *readers* then
    names the functions that were waiting for them."""

    def __init__(self, data: bytes, first=None):
        self._data, self._first, self.readers = BytesIO(data), first, None

    def read(self, size=-1):
        if self.readers is None:
            self.readers, frame = set(), sys._getframe(1)
            while frame is not None:
                self.readers.add(frame.f_code.co_name)
                frame = frame.f_back
            if self._first is not None:
                self._first()
        return self._data.read(size)


def second_client(app, client):
    """Another window of the person who is signed in on *client*."""
    other = app.test_client()
    with client.session_transaction() as signed:
        identity = dict(signed)
    with other.session_transaction() as signed:
        signed.update(identity)
    return other, {"X-CSRF-Token": identity["csrf"]}


class Sender:
    """Sends a request whose body, when *stopped*, asks for STOP ALL as it is first read."""

    def __init__(self, app, client):
        self.client, self.answers = client, []
        self.other, self.headers = second_client(app, client)

    def _stop_all(self):
        def ask():
            self.answers.append(self.other.post(INTENT, json={"verb": "stop_all"},
                                                headers=self.headers))
        stop = threading.Thread(target=ask)
        stop.start()
        stop.join(WAIT)
        assert not stop.is_alive()

    def __call__(self, path, fields, *, stopped, token="header", headers=None):
        fields = dict(fields)
        headers = dict(headers or {})
        if token == "header":
            headers.update(self.headers)
        else:
            fields["_csrf"] = self.headers["X-CSRF-Token"]
        data = json.dumps(fields).encode()
        self.body = Body(data, self._stop_all if stopped else None)
        answer = self.client.post(path, data=data, content_type="application/json",
                                  headers=headers, environ_overrides={"wsgi.input": self.body})
        assert len(self.answers) == stopped
        return answer


def soon(true):
    deadline = time.monotonic() + WAIT
    while not true():
        assert time.monotonic() < deadline
        time.sleep(0.01)


# A scan asked for at the Recon address.

@pytest.mark.parametrize("scan", [BUILTIN, NMAP_SCAN], ids=["builtin", "nmap"])
@pytest.mark.parametrize("token", ["header", "body"])
def test_a_scan_whose_body_arrives_during_stop_all_is_not_started(rig, token, scan):  # noqa: F811
    send = Sender(rig.app, rig.client)

    answer = send(SCANS, scan, stopped=True, token=token)

    assert ("recon_start" in send.body.readers) is (token == "header")
    assert answer.status_code == 409
    assert answer.get_json() == {"error": "busy", "message": str(ReconStopped())}
    assert rig.service.list() == [] and rig.engine.calls == []
    assert "recon_start" not in rig.audit.actions()


@pytest.mark.parametrize("scan", [BUILTIN, NMAP_SCAN], ids=["builtin", "nmap"])
@pytest.mark.parametrize("token", ["header", "body"])
def test_the_same_scan_without_a_stop_all_starts(rig, token, scan):  # noqa: F811
    answer = Sender(rig.app, rig.client)(SCANS, scan, stopped=False, token=token)

    assert answer.status_code == 202, answer.get_json()
    assert rig.first_call()
    assert [found.id for found in rig.service.list()] == [answer.get_json()["scan"]["id"]]


def test_a_scan_asked_for_after_two_stop_alls_starts(rig):  # noqa: F811
    send = Sender(rig.app, rig.client)
    for _ in range(2):
        send.other.post(INTENT, json={"verb": "stop_all"}, headers=send.headers)

    assert send(SCANS, BUILTIN, stopped=False).status_code == 202


def test_a_scan_view_entered_without_its_address_starts_no_network_scan(rig):  # noqa: F811
    _, headers = second_client(rig.app, rig.client)
    with rig.client.session_transaction() as signed:
        identity = dict(signed)
    with rig.app.test_request_context(SCANS, method="POST", json=BUILTIN, headers=headers):
        session.update(identity)
        answer = rig.app.make_response(rig.app.view_functions["recon_start"]())

    assert answer.status_code == 409 and answer.get_json()["message"] == str(ReconStopped())
    assert rig.service.list() == [] and rig.engine.calls == []


# A macro.

@pytest.fixture
def macro(ws, tmp_path):  # noqa: F811
    """The app with a board on a stand-in port and one saved macro of one line."""
    board = ws.board("COM7", "marauder")
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.save_macro(Macro("one", steps=[MacroStep("scanap")]))
    ws.start(macro_recorder=recorder)
    return SimpleNamespace(board=board, recorder=recorder, run={"name": "one", "port": "COM7"},
                           send=Sender(ws.app, ws.client))


@pytest.mark.parametrize("token", ["header", "body"])
def test_a_macro_whose_body_arrives_during_stop_all_is_not_played(macro, token):
    answer = macro.send(MACROS, macro.run, stopped=True, token=token)

    assert ("api_macros_run" in macro.send.body.readers) is (token == "header")
    assert macro.send.answers[0].status_code == 200
    assert answer.status_code == 409
    assert answer.get_json() == {"error": STOPPED_BEFORE_START}
    assert not macro.recorder.is_playing and macro.board.wire == ["stopscan\n"]


@pytest.mark.parametrize("token", ["header", "body"])
def test_the_same_macro_without_a_stop_all_is_played(macro, token):
    answer = macro.send(MACROS, macro.run, stopped=False, token=token)

    assert answer.status_code == 202, answer.get_json()
    soon(lambda: macro.board.wire == ["scanap\n"])


def test_a_macro_asked_for_while_the_recorder_is_busy_is_not_played_after_a_stop_all(macro):
    lock, stop_all, answers = macro.recorder._lock, macro.send._stop_all, []

    def free_the_recorder_then_stop():
        lock.release()
        stop_all()
    macro.send._stop_all = free_the_recorder_then_stop
    asking = threading.Thread(
        target=lambda: answers.append(macro.send(MACROS, macro.run, stopped=True)))
    lock.acquire()
    asking.start()
    asking.join(5)
    if asking.is_alive():
        lock.release()
        pytest.fail("the request waited for the recorder before its stop count was taken")

    assert answers[0].status_code == 409
    assert answers[0].get_json() == {"error": STOPPED_BEFORE_START}
    assert not macro.recorder.is_playing and macro.board.wire == ["stopscan\n"]


def test_a_macro_whose_body_arrives_during_a_stop_for_its_board_is_not_played(macro):
    def checked():
        macro.send.answers.append(macro.send.other.post(
            INTENT, json={"verb": "stop_all", "ports": [macro.run["port"]]},
            headers=macro.send.headers))
    macro.send._stop_all = checked
    answer = macro.send(MACROS, macro.run, stopped=True)

    assert macro.send.answers[0].status_code == 200
    assert (answer.status_code, answer.get_json()) == (
        409, {"error": safety.STOPPED_BOARD.format(macro.run["port"], "macro")})
    assert not macro.recorder.is_playing and macro.board.wire == ["stopscan\n"]


def test_a_macro_asked_for_after_a_stop_all_is_played(macro):
    assert macro.send.other.post(
        INTENT, json={"verb": "stop_all"}, headers=macro.send.headers).status_code == 200

    assert macro.send(MACROS, macro.run, stopped=False).status_code == 202
    soon(lambda: macro.board.wire == ["stopscan\n", "scanap\n"])


# A reviewed scan of the workspace.

@pytest.fixture
def online_map(monkeypatch):
    """The installed catalogue with a command that allows an online map. The kit serves one,
    and no handler of this build asks for it."""
    allow = command(id="streets.start", handler="streets.start", page="map", prerequisites=[],
                    dangerClass=["SHARES", "WRITES"], requestSchema={}, shortcut=None)
    catalogue, registry, bind = bindings.catalogue, bindings.Registry, bindings.Catalogue.bind

    def with_allow(bundles, **names):
        names["handlers"] = names["handlers"] | {allow["handler"]}
        return registry([*bundles, {"version": 1, "commands": [allow]}], **names)

    def installed(root, **options):
        book = catalogue(root, **options)
        book.owners[allow["id"]] = "map-files"
        return book

    def granted(call):
        return current_app.extensions["cc_places"].grant(
            call, active=lambda *_: True, tile=pytest.fail, ttl=300, requests=1, byte_limit=1)

    granted.subjects = lambda call: ("approved-source",)
    monkeypatch.setattr(bindings, "Registry", with_allow)
    monkeypatch.setattr(bindings, "catalogue", installed)
    monkeypatch.setattr(bindings.Catalogue, "bind",
                        lambda self, services: bind(self, services) | {allow["id"]: granted})
    return allow["id"]


@pytest.fixture
def desk(online_map, request):
    """The workspace with its Hosts page open, made once the catalogue has the online map."""
    page = request.getfixturevalue("hosts")
    page.wire.held.add("127.0.0.1")
    page.app.extensions["cc_places"].online_commands.add(online_map)
    yield page
    page.service.cancel_network()
    soon(lambda: not page.service._live)


def allow_online_map(page, name):
    """Allow it as a person does: open the map, ask, read the review and confirm."""
    boot = bootstrap(page.client, "/work/analyze/map?pane=files")[1]
    event = dict(id=name, documentId=boot["documentId"], revision=boot["revision"], request={},
                 registryRevision=page.client.get(COMMANDS).json["revision"])
    asked = page.client.post(INVOKE, headers=page.headers, json=event)
    assert asked.status_code == 428, asked.json
    allowed = page.client.post(INVOKE, json=event, headers=page.headers | {
        "X-Workspace-Decision": asked.json["decision"], "X-Workspace-Confirm": "true"})
    assert allowed.status_code == 200, allowed.json


def reviewed_scan(page):
    """The event of a scan, and the headers that confirm its review."""
    event = dict(id="hosts.run", documentId=page.boot["documentId"],
                 revision=page.boot["revision"],
                 registryRevision=page.client.get(
                     COMMANDS, headers={"X-Workspace-Document": page.boot["documentId"]}
                 ).json["revision"],
                 request={"scope": "127.0.0.1", "line": f"netscan 127.0.0.1 --ports 9 {QUIET}"})
    asked = page.client.post(INVOKE, headers=page.headers, json=event)
    assert asked.status_code == 428, asked.json
    return event, {"X-Workspace-Decision": asked.json["decision"], "X-Workspace-Confirm": "true"}


@pytest.mark.parametrize("map_allowed", [True, False], ids=["online map", "no online map"])
def test_a_confirmed_scan_whose_body_arrives_during_stop_all_is_not_started(
        desk, online_map, map_allowed):
    if map_allowed:
        allow_online_map(desk, online_map)
    event, confirmed = reviewed_scan(desk)
    send = Sender(desk.app, desk.client)

    answer = send(INVOKE, event, stopped=True, headers=confirmed)

    # The map's hook reads the body before the view does, and only while a map is allowed.
    assert ("stop_interactive" in send.body.readers) is map_allowed
    assert ("invoke" in send.body.readers) is not map_allowed
    assert answer.status_code == 409, answer.json
    assert answer.json["refused"] is True and answer.json["error"] == str(ReconStopped())
    assert desk.service.list() == [] and desk.wire.sent == []
    assert desk.trail.of("recon_start") == []


@pytest.mark.parametrize("map_allowed", [True, False], ids=["online map", "no online map"])
def test_the_same_confirmed_scan_without_a_stop_all_starts(desk, online_map, map_allowed):
    if map_allowed:
        allow_online_map(desk, online_map)
    event, confirmed = reviewed_scan(desk)
    send = Sender(desk.app, desk.client)

    answer = send(INVOKE, event, stopped=False, headers=confirmed)

    assert ("stop_interactive" in send.body.readers) is map_allowed
    assert answer.status_code == 200, answer.json
    assert answer.json["result"]["started"] is True
    assert [found.id for found in desk.service.list()] == [answer.json["result"]["runId"]]


def test_asking_for_the_review_of_a_scan_takes_no_count(desk, monkeypatch):
    monkeypatch.setattr(desk.service, "admit", lambda: pytest.fail("a review starts nothing"))
    reviewed_scan(desk)


def test_the_count_is_the_one_of_the_scan_service_in_place_on_arrival(desk, tmp_path):
    event, confirmed = reviewed_scan(desk)
    later = ReconService(ScanStore(tmp_path / "later"), find_nmap=lambda _path: None)
    later.cancel_network()
    desk.app.extensions["cc_recon"] = desk.service = later

    answer = Sender(desk.app, desk.client)(INVOKE, event, stopped=False, headers=confirmed)

    assert answer.status_code == 200, answer.json
    assert [found.id for found in later.list()] == [answer.json["result"]["runId"]]


# A hook that reads the body ahead of every other.

@pytest.fixture(params=["scan", "macro", "reviewed scan"])
def start(request):
    """A request for each kind of work, and a look at what was started."""
    if request.param == "scan":
        page = request.getfixturevalue("rig")
        return SimpleNamespace(app=page.app, send=Sender(page.app, page.client),
                               asks=(SCANS, BUILTIN), headers={}, started=page.service.list)
    if request.param == "macro":
        page = request.getfixturevalue("macro")
        return SimpleNamespace(
            app=page.send.client.application, send=page.send, asks=(MACROS, page.run), headers={},
            started=lambda: [line for line in page.board.wire if line != "stopscan\n"])
    page = request.getfixturevalue("desk")
    event, confirmed = reviewed_scan(page)
    return SimpleNamespace(app=page.app, send=Sender(page.app, page.client),
                           asks=(INVOKE, event), headers=confirmed, started=page.service.list)


def test_a_hook_that_reads_the_body_first_does_not_let_the_work_start_after_a_stop_all(start):
    def read_body():
        request.get_data()
    start.app.before_request_funcs.setdefault(None, []).insert(0, read_body)

    answer = start.send(*start.asks, stopped=True, headers=start.headers)

    assert "read_body" in start.send.body.readers
    assert answer.status_code == 409, answer.json
    assert start.started() == []


# A request that is refused before its view.

@pytest.fixture
def built(monkeypatch):
    """The names of the field services asked for."""
    names, service = [], FieldContext.service

    def asked(self, name):
        names.append(name)
        return service(self, name)
    monkeypatch.setattr(FieldContext, "service", asked)
    return names


def page(code, name, words):
    return code, (f"<!doctype html>\n<html lang=en>\n<title>{code} {name}</title>\n"
                  f"<h1>{name}</h1>\n<p>{words}</p>\n").encode()


DENIED = ("have the permission to access the requested resource. It is either read-protected or "
          "not readable by the server.")
FORBIDDEN = page(403, "Forbidden", "You don&#39;t " + DENIED)
NOT_FOUND = page(404, "Not Found", "The requested URL was not found on the server. If you entered "
                 "the URL manually please check your spelling and try again.")
NOT_ALLOWED = page(405, "Method Not Allowed", "The method is not allowed for the requested URL.")
REFUSED = 403, json.dumps({"code": "denied", "error": "You don't " + DENIED, "refused": True,
                           "requestId": "request-1"}).encode()


@pytest.mark.parametrize("path, wrong_token, elsewhere", [
    (SCANS, FORBIDDEN, NOT_ALLOWED), (MACROS, FORBIDDEN, NOT_FOUND),
    (INVOKE, REFUSED, NOT_FOUND), ("/api/uploads/queue", FORBIDDEN, NOT_FOUND)])
def test_a_request_refused_before_its_view_gets_its_answer_and_builds_no_service(
        rig, built, path, wrong_token, elsewhere):  # noqa: F811
    rig.app.config["WORKSPACE_ENABLED"] = True
    built.clear()

    def ask(client, address, token=None, **fields):
        headers = {"X-Workspace-Decision": "any", "X-Workspace-Request": "request-1"}
        if token:
            headers["X-CSRF-Token"] = token
        answer = client.post(address, json={**BUILTIN, **fields}, headers=headers)
        return answer.status_code, answer.data

    assert ask(rig.app.test_client(), path) == (401, b"Authentication required.\n")
    assert ask(rig.client, path, "wrong") == ask(rig.client, path, _csrf="wrong") == wrong_token
    assert ask(rig.client, path + "/x", "tok") == elsewhere
    assert built == [] and rig.service.list() == [] and rig.engine.calls == []


def test_an_upload_that_arrives_before_the_queue_is_made_counts_a_stop_all(rig):  # noqa: F811
    field, queue = rig.app.extensions["cc_field"], object()
    assert "uploads" not in field._services
    with rig.app.test_request_context("/api/uploads/queue", method="POST", json={}):
        rig.app.preprocess_request()
        admission = request.view_args["upload_admission"]

    assert upload_stop_count(field, queue, admission) == 0
    field.ask_to_stop()
    assert upload_stop_count(field, queue, admission) == -1


@pytest.mark.parametrize("path", [SCANS, INVOKE])
def test_a_stranger_is_refused_while_the_saved_scans_are_read(rig, path):  # noqa: F811
    listing, reading, release = rig.service.store.list, threading.Event(), threading.Event()

    def slow():
        reading.set()
        release.wait(WAIT)
        return listing()
    rig.service.store.list = slow
    rig.app.config["WORKSPACE_ENABLED"] = True
    codes = []
    window = threading.Thread(target=rig.service.list)
    stranger = threading.Thread(target=lambda: codes.append(rig.app.test_client().post(
        path, json=BUILTIN, headers={"X-Workspace-Decision": "any"}).status_code))
    window.start()
    try:
        assert reading.wait(WAIT)
        stranger.start()
        stranger.join(5)
        assert codes == [401]
    finally:
        release.set()
        window.join()
