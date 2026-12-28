"""The dock's shell on this computer through the workspace door, over a stand-in process.

The shell, the socket and the door are the app's own. Only the program is missing, so no line
runs anywhere.
"""

import contextlib
import json
from unittest.mock import patch

import pytest

from src.core import host_shell as core
from src.core.cross_comm_hub import CrossCommHub
from src.ui.web import app as webapp
from src.ui.web.workspace.handlers import wire_host_shell
from tests.support.shell_process import stand_in
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in
from tests.workspace.test_wire_broadcast_send import Boards

PAGES = ("/work/devices/inventory", "/work/scan/hosts")
LINE = "echo a-line-only-the-shell-may-hold"
UNAVAILABLE = "Host shell unavailable."
EXPIRED = "Decision expired or changed."


class Page:
    """One signed-in browser page: its document, its headers and its socket."""

    def __init__(self, desk, client, headers, path):
        self.desk, self.client, self.headers = desk, client, headers
        self.boot = bootstrap(client, path)[1]
        self.heard = []
        self.connect()

    def connect(self):
        self.socket = self.desk.sio.test_client(
            self.desk.app, flask_test_client=self.client,
            auth={"csrf": self.headers["X-CSRF-Token"]})
        assert self.socket.is_connected()
        self.sid = self.desk.sio.server.manager.sid_from_eio_sid(self.socket.eio_sid, "/")

    def ask(self, command, **request):
        if command == "terminal.reopen":
            request = {"openId": "an-open"} | request
        body = dict(id=command, request=request, documentId=self.boot["documentId"],
                    revision=self.boot["revision"],
                    registryRevision=self.client.get(COMMANDS).json["revision"])

        def post(decision=None, confirm="true", headers=None, **changes):
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": confirm} if decision else {}
            return self.client.post(INVOKE, json=body | changes,
                                    headers={**(self.headers if headers is None else headers),
                                             **extra})
        return post

    def reviewed(self, command, **request):
        post = self.ask(command, **request)
        review = post()
        assert review.status_code == 428, review.json
        return post(review.json["decision"])

    def events(self, name):
        """What the socket got under *name* since the last look."""
        self.heard += [(item["name"], item["args"][0]) for item in self.socket.get_received()]
        found = [data for event, data in self.heard if event == name]
        self.heard = [pair for pair in self.heard if pair[0] != name]
        return found

    def open(self, replaces=""):
        reply = self.reviewed("terminal.reopen", socket=self.sid, bindingId=replaces,
                              openId="this-page")
        assert reply.status_code == 200, reply.json
        assert reply.json["result"] == {"kind": "hostShell", "open": True}
        told, = [data for data in self.events("host_shell_status") if data["open"]]
        assert told.keys() == {"open", "bindingId", "openId"} and told["openId"] == "this-page"
        return told["bindingId"]

    def run(self, binding, line=LINE):
        return self.reviewed("terminal.run", bindingId=binding, line=line)


class Desk(Boards):
    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        self.audit.record_repeat = lambda action, details, source: self.audit.record(action, details)

    def start(self, **how):
        how = {"host_shell_loopback": True, "desktop_token": "one-use"} | how
        with patch("src.security.win_acl._run_icacls", return_value=False):
            self.app, self.sio = webapp.create_app(
                self.dm, self.engine, self.bus, self.pool, audit=self.audit,
                field=OfflineField, **how)
        self._apps.append(self.app)
        self.app.config["WORKSPACE_ENABLED"] = True
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
        self.app.config["cc_hub"] = self.hub

    def page(self, path=PAGES[0]):
        return Page(self, *sign_in(self.app), path)

    def other_sign_in(self, path=PAGES[0]):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True, user="admin", csrf="another-sign-in",
                           cred_gen=self.app.extensions["cc_web_credentials"].generation)
        return Page(self, client, {"X-CSRF-Token": "another-sign-in"}, path)


@pytest.fixture
def started(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    monkeypatch.delenv("CC_WEB_ALLOW_LAN", raising=False)
    return stand_in(monkeypatch)


@pytest.fixture
def desk(monkeypatch, safety_settings, started):  # noqa: F811
    apps = []
    rig = Desk(monkeypatch, apps)
    rig.start()
    yield rig
    rig.hub.close()
    for process in started:
        process.stubborn = False
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def listing(page):
    snapshot = page.client.get(COMMANDS).json
    return ({item["id"] for item in snapshot["commands"]} & {"terminal.run", "terminal.reopen"},
            {name: why for name, why in snapshot["disabled"].items()
             if name in {"terminal.run", "terminal.reopen"}})


def readers_done():
    for thread in [t for t in core.threading.enumerate() if t.name == "host-shell-reader"]:
        thread.join(5)


def ended(process, page, code=0):
    process.leaves(code)
    readers_done()
    return page.events("host_shell_status")


@pytest.mark.parametrize("path", PAGES)
def test_a_line_reaches_the_shell_once_and_only_after_its_review(desk, started, path):
    page = desk.page(path)
    assert listing(page) == ({"terminal.run", "terminal.reopen"}, {})
    post = page.ask("terminal.reopen", socket=page.sid, bindingId="")
    review = post()
    assert review.status_code == 428 and started == []
    assert "This computer. A shell starts on it." in review.json["consequences"]
    assert page.events("host_shell_status") == []
    assert post(review.json["decision"]).status_code == 200
    process, = started
    told, = page.events("host_shell_status")
    binding = told["bindingId"]

    post = page.ask("terminal.run", bindingId=binding, line=LINE)
    review = post()
    assert review.status_code == 428 and process.lines == []
    assert "This computer. The line goes to the shell" in review.json["consequences"]
    unconfirmed = post(review.json["decision"], confirm="false")
    assert (unconfirmed.status_code, unconfirmed.json["error"]) == (403, EXPIRED)
    decision = post().json["decision"]
    changed = post(decision, request={"bindingId": binding, "line": LINE + " more"})
    assert (changed.status_code, changed.json["error"]) == (403, EXPIRED)
    assert process.lines == []
    decision = post().json["decision"]
    sent = post(decision)
    assert (sent.status_code, sent.json["result"]) == (200, {"kind": "hostLine"})
    assert process.lines == [LINE]
    assert post(decision).status_code == 403
    assert process.lines == [LINE]


def test_the_binding_goes_to_the_socket_before_the_first_output_and_nowhere_else(
        desk, started, monkeypatch, caplog):
    caplog.set_level("DEBUG")
    page = desk.page()
    begin = core.HostShellSession.start

    def greets(session):
        begin(session)
        session._safe_emit("welcome")

    monkeypatch.setattr(core.HostShellSession, "start", greets)
    reply = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    received = [(event["name"], event["args"][0]) for event in page.socket.get_received()]
    status, output = received
    binding = status[1]["bindingId"]
    assert status == ("host_shell_status",
                      {"open": True, "bindingId": binding, "openId": "an-open"})
    assert output == ("host_shell_output", {"text": "welcome", "bindingId": binding})
    sent = page.run(binding)
    outcomes = page.client.get("/api/work/outcomes").json
    assert [entry["id"] for entry in outcomes["unseen"]] == ["terminal.reopen", "terminal.run"]
    for kept in (reply.get_data(as_text=True), sent.get_data(as_text=True), json.dumps(outcomes),
                 repr(desk.audit.records), caplog.text):
        assert binding not in kept and LINE not in kept
    assert desk.audit.actions().count("host_shell_input") == 1
    assert "host_shell_open" in desk.audit.actions()


def test_a_shell_of_another_sign_in_takes_no_line(desk, started):
    page, other = desk.page(), desk.other_sign_in()
    binding = page.open()
    refused = other.ask("terminal.run", bindingId=binding, line=LINE)()
    assert (refused.status_code, refused.json["error"]) == (409, wire_host_shell.NO_SHELL)
    assert started[0].lines == []
    # Two pages of one sign-in each have a shell of their own.
    second = Page(desk, page.client, page.headers, PAGES[0])
    theirs = second.open()
    assert second.run(theirs, "second").status_code == 200
    assert [process.lines for process in started] == [[], ["second"]]


def test_an_open_on_a_socket_of_another_sign_in_starts_nothing(desk, started):
    page, other = desk.page(), desk.other_sign_in()
    refused = other.ask("terminal.reopen", socket=page.sid, bindingId="")()
    assert (refused.status_code, refused.json["error"]) == (
        409, "This page's connection changed. Nothing was started.")
    assert started == []
    assert page.events("host_shell_status") == other.events("host_shell_status") == []
    binding = page.open()
    replaced = other.ask("terminal.reopen", socket=page.sid, bindingId=binding)()
    assert replaced.status_code == 409
    assert len(started) == 1 and started[0].poll() is None


def test_an_open_on_the_socket_of_another_tab_tells_the_opener_nothing(desk, started):
    page = desk.page()
    tab = Page(desk, page.client, page.headers, PAGES[0])
    reply = tab.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert reply.status_code == 200
    assert tab.events("host_shell_status") == []
    told, = page.events("host_shell_status")
    assert told["bindingId"] not in reply.get_data(as_text=True)
    assert started[0].lines == []


def test_a_reviewed_shell_takes_nothing_typed_past_the_review(desk, started):
    page = desk.page()
    binding = page.open()
    page.socket.emit("host_shell_input", {"data": LINE + "\n"})
    assert page.events("host_shell_output") == [{"text": "[host shell not open]\r\n"}]
    page.socket.emit("host_shell_open")
    assert page.events("host_shell_status") == [{"open": False}]
    page.socket.emit("host_shell_input", {"data": LINE + "\n"})
    assert started[0].typed == b"" and len(started) == 1
    assert "host_shell_input" not in desk.audit.actions()
    assert page.run(binding).status_code == 200
    assert started[0].lines == [LINE]


def when_recorded(desk, action, change):
    """Something happens as the audit takes *action*, once."""
    record, waiting = desk.audit.record, [change]

    def hooked(name, details):
        record(name, details)
        if name == action and waiting:
            waiting.pop()()
    desk.audit.record = hooked


def test_a_page_that_leaves_just_before_the_write_sends_nothing(desk, started):
    page = desk.page()
    binding = page.open()
    started[0].stubborn = True

    def leaves():
        with contextlib.suppress(Exception):
            page.socket.disconnect()

    when_recorded(desk, "host_shell_input", leaves)
    refused = page.run(binding)
    assert started[0].poll() is None and started[0].typed == b""
    assert (refused.status_code, refused.json["error"], refused.json["refused"]) == (
        409, wire_host_shell.ENDED, True)


def test_an_open_that_is_closed_before_its_start_is_refused(desk, started):
    page = desk.page()
    when_recorded(desk, "host_shell_open", lambda: page.socket.emit("host_shell_close"))
    refused = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert (refused.status_code, refused.json["error"], refused.json["refused"]) == (
        409, "The shell was closed before it started. Nothing was started.", True)
    assert started == []
    up, *down = page.events("host_shell_status")
    assert up["open"] is True and {"open": False, "bindingId": up["bindingId"]} in down
    page.open()


def test_a_shell_that_started_and_was_closed_is_no_refusal(desk, started, monkeypatch):
    page = desk.page()
    begin = core.HostShellSession.start

    def closed_at_once(session):
        begin(session)
        page.socket.emit("host_shell_close")

    with monkeypatch.context() as during:
        during.setattr(core.HostShellSession, "start", closed_at_once)
        reply = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert (reply.status_code, reply.json.get("result")) == (
        200, {"kind": "hostShell", "open": False})
    assert "refused" not in reply.json
    kept, = page.client.get("/api/work/outcomes").json["unseen"]
    assert kept["state"] == "done"
    assert started[0].poll() is not None
    readers_done()
    up, *down = page.events("host_shell_status")
    assert up["open"] is True and {"open": False, "bindingId": up["bindingId"]} in down
    page.open()


def test_an_app_that_begins_to_close_after_the_confirmation_starts_nothing(desk, started):
    page = desk.page()
    when_recorded(desk, "host_shell_open", desk.app.extensions["cc_begin_close"])
    refused = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert started == []
    assert (refused.status_code, refused.json["error"], refused.json["refused"]) == (
        503, "Cyber Controller is closing. Nothing was started.", True)


def test_a_shell_that_started_and_will_not_go_is_an_unknown_outcome(desk, started, monkeypatch):
    page = desk.page()
    begin = core.HostShellSession.start

    def closed_at_once(session):
        begin(session)
        started[-1].stubborn = True
        page.socket.emit("host_shell_close")

    with monkeypatch.context() as during:
        during.setattr(core.HostShellSession, "start", closed_at_once)
        unknown = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert unknown.status_code == 503 and "refused" not in unknown.json
    up, down = [data for data in page.events("host_shell_status") if "bindingId" in data]
    assert down == {"open": False, "running": True, "bindingId": up["bindingId"]}


def test_an_exit_is_told_while_another_program_holds_the_output(desk, started):
    page = desk.page()
    binding = page.open()
    started[0].leaves_its_output_held(4)
    for thread in [t for t in core.threading.enumerate() if t.name == "host-shell-watcher"]:
        thread.join(5)
    assert page.events("host_shell_status") == [{"open": False, "code": 4, "bindingId": binding}]
    started[0].closes_its_output()
    readers_done()
    assert page.events("host_shell_status") == []
    page.open()


def test_an_end_is_told_although_the_process_will_not_go(desk, started):
    page = desk.page()
    binding = page.open()
    started[0].stubborn = True
    started[0].closes_its_output()
    readers_done()
    assert page.events("host_shell_status") == [
        {"open": False, "code": None, "running": True, "bindingId": binding}]
    words, = page.events("host_shell_output")
    assert "exited" not in words["text"] and "may still be running" in words["text"]
    assert page.ask("terminal.run", bindingId=binding, line=LINE)().status_code == 409
    kept = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert (kept.status_code, kept.json["error"]) == (
        409, "The running shell did not end. Nothing was started.")
    assert page.ask("terminal.run", bindingId=binding, line=LINE)().status_code == 409
    started[0].stubborn = False
    page.open()
    assert [process.typed for process in started] == [b"", b""]


def test_a_socket_that_is_unknown_gone_or_of_an_older_password_opens_nothing(desk, started):
    page = desk.page()
    post = page.ask("terminal.reopen", socket=page.sid, bindingId="")
    decision = post().json["decision"]
    page.socket.disconnect()
    for refused in (post(decision), page.ask("terminal.reopen", socket="made-up", bindingId="")()):
        assert (refused.status_code, refused.json["error"]) == (
            409, "This page's connection changed. Nothing was started.")
    page.connect()
    desk.app.extensions["cc_web_credentials"].rotate_generation()
    with page.client.session_transaction() as session:
        session["cred_gen"] = desk.app.extensions["cc_web_credentials"].generation
    page.boot = bootstrap(page.client, PAGES[0])[1]
    older = page.ask("terminal.reopen", socket=page.sid, bindingId="")()
    assert older.status_code == 409
    assert started == []


def test_a_reconnected_page_has_no_shell_and_its_old_line_goes_nowhere(desk, started):
    page = desk.page()
    binding = page.open()
    post = page.ask("terminal.run", bindingId=binding, line=LINE)
    decision = post().json["decision"]
    page.socket.disconnect()
    assert started[0].poll() is not None
    page.connect()
    refused = post(decision)
    assert (refused.status_code, refused.json["error"]) == (409, wire_host_shell.NO_SHELL)
    fresh = page.open()
    assert fresh != binding
    assert post(decision).status_code == 409
    assert [process.lines for process in started] == [[], []]


def test_an_older_password_sends_no_line(desk, started):
    page = desk.page()
    binding = page.open()
    post = page.ask("terminal.run", bindingId=binding, line=LINE)
    decision = post().json["decision"]
    desk.app.extensions["cc_web_credentials"].rotate_generation()
    assert post(decision).status_code == 401
    assert started[0].lines == []


def test_a_shell_that_ends_during_the_review_gets_no_line_and_is_told_by_a_status(desk, started):
    page = desk.page()
    binding = page.open()
    post = page.ask("terminal.run", bindingId=binding, line=LINE)
    decision = post().json["decision"]
    assert ended(started[0], page, 7) == [{"open": False, "code": 7, "bindingId": binding}]
    words, = page.events("host_shell_output")
    assert words == {"text": "\r\n[host shell exited (code 7)]\r\n"}
    refused = post(decision)
    assert (refused.status_code, refused.json["error"], refused.json["refused"]) == (
        409, wire_host_shell.NO_SHELL, True)
    fresh = page.open()
    assert fresh != binding
    assert page.ask("terminal.run", bindingId=binding, line=LINE)().status_code == 409
    assert [process.lines for process in started] == [[], []]


def test_a_shell_that_ends_after_the_confirmation_is_refused_as_ended(desk, started):
    page = desk.page()
    binding = page.open()
    with patch.object(core.HostShellSession, "send_line", return_value=core.Wrote.CLOSED):
        refused = page.run(binding)
    assert (refused.status_code, refused.json["error"], refused.json["refused"]) == (
        409, wire_host_shell.ENDED, True)


@pytest.mark.parametrize("where", ["write", "flush"])
def test_a_write_that_may_have_gone_is_unknown_never_refused(desk, started, where):
    page = desk.page()
    binding = page.open()
    started[0].broken = where
    unknown = page.run(binding)
    assert unknown.status_code == 503
    assert unknown.json["error"] == wire_host_shell.UNKNOWN
    assert unknown.json["interrupted"] is True and "refused" not in unknown.json


def test_replacing_a_shell_names_it_and_ends_it_first(desk, started):
    page = desk.page()
    binding = page.open()
    unnamed = page.ask("terminal.reopen", socket=page.sid, bindingId="")()
    assert (unnamed.status_code, unnamed.json["error"]) == (409, wire_host_shell.CHANGED)
    review = page.ask("terminal.reopen", socket=page.sid, bindingId=binding)()
    assert "The running shell is ended.\nA new one takes its place." in (
        review.json["consequences"])
    assert len(started) == 1 and started[0].poll() is None
    fresh = page.open(binding)
    assert started[0].poll() is not None and started[1].poll() is None
    assert page.ask("terminal.run", bindingId=binding, line=LINE)().status_code == 409
    assert page.run(fresh).status_code == 200
    assert [process.lines for process in started] == [[], [LINE]]


def test_a_shell_that_will_not_end_stays_and_nothing_is_started(desk, started):
    page = desk.page()
    binding = page.open()
    started[0].stubborn = True
    kept = page.reviewed("terminal.reopen", socket=page.sid, bindingId=binding)
    assert (kept.status_code, kept.json["error"]) == (
        409, "The running shell did not end. Nothing was started.")
    assert len(started) == 1 and started[0].poll() is None
    assert page.run(binding).status_code == 200
    started[0].stubborn = False
    page.open(binding)
    assert len(started) == 2


def test_a_shell_that_does_not_start_leaves_nothing_behind(desk, started, monkeypatch):
    page = desk.page()
    with monkeypatch.context() as broken:
        broken.setattr(core.subprocess, "Popen",
                       lambda *_a, **_k: (_ for _ in ()).throw(OSError("no such program")))
        failed = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert failed.status_code == 503
    up, down = page.events("host_shell_status")
    assert up["open"] is True and down == {"open": False, "bindingId": up["bindingId"]}
    page.open()


@pytest.mark.parametrize("line", ["", "   ", "x" * 257, "dir\ndel", "dir\x00", "a\x1bb", "a\x85b"])
def test_only_one_plain_line_is_even_reviewed(desk, started, line):
    page = desk.page()
    binding = page.open()
    refused = page.ask("terminal.run", bindingId=binding, line=line)()
    assert (refused.status_code, refused.json["error"]) == (400, wire_host_shell.ONE_LINE)
    assert page.run(binding, "x" * 256).status_code == 200
    assert started[0].lines == ["x" * 256]


def test_a_missing_token_and_too_many_requests_write_nothing(desk, started):
    page = desk.page()
    binding = page.open()
    post = page.ask("terminal.run", bindingId=binding, line=LINE)
    assert post(headers={}).status_code == 403
    for _ in range(80):
        reply = post()
        if reply.status_code != 428:
            break
    assert (reply.status_code, reply.json["error"]) == (429, "Rate limited.")
    assert started[0].lines == []


def test_a_viewer_is_offered_neither_command(desk, started):
    page = desk.page()
    binding = page.open()
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        assert listing(page) == (set(), {})
        assert page.ask("terminal.run", bindingId=binding, line=LINE)().status_code == 403
        assert page.ask("terminal.reopen", socket=page.sid, bindingId=binding)().status_code == 403
    assert started[0].lines == [] and len(started) == 1


@pytest.mark.parametrize("why", ["not opted in", "open to the network", "bound elsewhere", "a proxy"])
def test_an_app_without_the_shell_offers_neither_command(
        monkeypatch, safety_settings, started, why):  # noqa: F811
    how = {}
    if why == "not opted in":
        monkeypatch.delenv("CC_WEB_HOST_SHELL")
    elif why == "open to the network":
        monkeypatch.setenv("CC_WEB_ALLOW_LAN", "1")
    elif why == "bound elsewhere":
        how["host_shell_loopback"] = False
    else:
        how["trusted_proxies"] = ["127.0.0.1"]
    apps = []
    rig = Desk(monkeypatch, apps)
    rig.start(**how)
    try:
        assert ("cc_host_shell" in rig.app.extensions) == (why == "a proxy")
        page = rig.page()
        assert page.boot["capabilities"]["hostShell"] is False
        offered, disabled = listing(page)
        if page.boot["role"] == "operator":
            assert offered and disabled == dict.fromkeys(offered, UNAVAILABLE)
        for refused in (page.ask("terminal.reopen", socket=page.sid, bindingId="")(),
                        page.ask("terminal.run", bindingId="anything", line=LINE)()):
            assert refused.status_code == 403
        assert started == []
    finally:
        rig.hub.close()
        apps[0].extensions["cc_begin_close"]()
        apps[0].extensions["cc_finish_close"]()


def test_a_shell_the_older_page_opened_takes_no_reviewed_line(desk, started):
    page = desk.page()
    page.socket.emit("host_shell_open")
    assert page.events("host_shell_status") == [{"open": True}]
    assert page.ask("terminal.run", bindingId="", line=LINE)().status_code == 409
    taken = page.reviewed("terminal.reopen", socket=page.sid, bindingId="")
    assert (taken.status_code, taken.json["error"]) == (
        409, "The shell on this page changed. Nothing was started.")
    assert len(started) == 1 and started[0].lines == [] and started[0].poll() is None
