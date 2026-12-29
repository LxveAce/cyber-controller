"""Operate / Broadcast sends through the workspace door into the app's own broadcast routes.

The boards are the simulated serial boards of the broadcast tests: every line a board is sent
lands in its ``wire`` list, and nothing reaches a port or a radio.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import ANY, patch

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.serial_handler import ConnectionState
from src.ui.web import app as webapp
from src.ui.web.broadcast_api import CHANGED
from src.ui.web.workspace.handlers import wire_broadcast_send as send
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from tests import test_web_send_gate as send_gate
from tests.ports import identified
from tests.test_a_send_that_may_have_gone_says_so import _interrupted, _refused_before_a_byte
from tests.test_web_send_gate import PROMPT_LINE, FakeSerial
from tests.test_web_target_actions import Workspace, _creds, safety_settings  # noqa: F401
from tests.workspace.test_dispatch import (
    COMMANDS, INVOKE, OfflineField, bootstrap, sign_in, while_settings_are_held)

PAGE = "/work/operate/broadcast"
DEAUTH_WIRE = ["select -a all\n", "attack -t deauth\n"]
UNCLASSIFIED = ("The app now reads this line differently. Nothing was sent. Send it again to "
                "see how it is read.")
CHANGED_ACTION = "The app now classifies this action differently. Nothing was sent. Check the plan again."


class Board(FakeSerial):
    """The simulated board, which also tells its port when it is let go, as a real one does."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._watchers = []

    def on_state_change(self, cb):
        self._watchers.append(cb)

    def remove_state_callback(self, cb):
        if cb in self._watchers:
            self._watchers.remove(cb)

    def disconnect(self):
        super().disconnect()
        for cb in list(self._watchers):
            cb(ConnectionState.DISCONNECTED)


class Boards(Workspace):
    """The app with the workspace on, a real desktop sign-in and the hub the runtime builds.
    Its ports have an arbiter of their own, so no other test's board holds one of them."""

    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        monkeypatch.setattr(send_gate, "FakeSerial", Board)

    def start(self):
        with patch("src.security.win_acl._run_icacls", return_value=False):
            self.app, self.sio = webapp.create_app(
                self.dm, self.engine, self.bus, self.pool, audit=self.audit,
                desktop_token="one-use", host_shell_loopback=True, field=OfflineField)
        self._apps.append(self.app)
        self.app.config["WORKSPACE_ENABLED"] = True
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
        self.app.config["cc_hub"] = self.hub
        self.client, self.headers = sign_in(self.app)
        self.boot = bootstrap(self.client, PAGE)[1]
        self.field = self.app.extensions["cc_field"]

    def ask(self, command_id, **request):
        body = dict(id=command_id, request=request, documentId=self.boot["documentId"],
                    revision=self.boot["revision"],
                    registryRevision=self.client.get(COMMANDS).json["revision"])

        def post(decision=None, **changes):
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": "true"} if decision else {}
            return self.client.post(INVOKE, json=body | changes, headers=self.headers | extra)
        return post

    def plan(self, ports, command=""):
        reply = self.ask("broadcast.sendPlan", ports=json.dumps(ports), command=command)()
        assert reply.status_code == 200, reply.json
        return reply.json["result"]

    def intent(self, verb, ports):
        return next(item for item in self.plan(ports)["intents"] if item["verb"] == verb)

    def reviewed(self, command_id, **request):
        post = self.ask(command_id, **request)
        review = post()
        assert review.status_code == 428, review.json
        return review.json, post(review.json["decision"])

    def relink(self, port):
        """The board on *port* drops and comes back: same firmware, another connection."""
        self.dm.close_connection(port)
        conn = self.dm.open_connection(port, owner="web")
        identified(self.dm, port)
        return conn

    def between_confirmation_and_send(self, change):
        audit = self.field.audit

        def hooked(action, **details):
            audit(action, **details)
            if action == "workspace_started":
                change()
        self.field.audit = hooked


@pytest.fixture
def ws(monkeypatch, safety_settings):  # noqa: F811
    apps = []
    rig = Boards(monkeypatch, apps)
    yield rig
    if rig.hub is not None:
        rig.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def test_a_changed_reading_refuses_before_broadcast(ws):
    board = ws.board("COM7")
    ws.start()
    listed = ws.intent("find_aps", ["COM7"])
    with patch.object(send, "qualifiers", return_value=("lab-only",)):
        action = ws.ask("broadcast.transmit", verb="find_aps", signature=listed["signature"],
                        ports='["COM7"]', consent=False)()
        line = ws.ask("broadcast.line", command="help", ports='["COM7"]', consent=False)()
    assert board.wire == []
    assert (action.status_code, action.json["error"]) == (403, CHANGED_ACTION)
    assert (line.status_code, line.json["error"]) == (403, UNCLASSIFIED)


def test_checked_stop_writes_only_to_the_boards_named(ws):
    a, b, c = ws.board("COM7"), ws.board("COM8"), ws.board("COM9")
    ws.start()
    line = ["stopscan\n"]
    with (patch.object(ws.app.extensions["cc_recon"], "cancel_network", return_value=[]) as scans,
          patch.object(ws.field, "ask_to_stop", return_value=[]) as work,
          patch("src.core.macro_recorder.MacroRecorder.stop_playback") as macro,
          patch.object(send, "fixed_view", wraps=send.fixed_view) as route):
        reply = ws.ask("broadcast.stop", ports='["COM9","COM7","COM9"]')()
        assert reply.status_code == 200, reply.json
        assert (a.wire, b.wire, c.wire) == (line, [], line)
        result = reply.json["result"]
        assert result["checkedStop"] is True and result["ports"] == ["COM9", "COM7"]
        assert ws.ask("broadcast.stop", ports='["COM7","COM8","COM9"]')().status_code == 200
        assert (a.wire, b.wire, c.wire) == (line * 2, line, line * 2)
        assert [json.loads(post.kwargs["body"]) for post in route.call_args_list] == [
            {"verb": "stop_all", "ports": ["COM9", "COM7"]},
            {"verb": "stop_all", "ports": ["COM7", "COM8", "COM9"]}]
        for service in (scans, work, macro):
            service.assert_not_called()
        assert ws.ask("stop-all")().status_code == 200
        for service in (scans, work, macro):
            service.assert_called_once()


@pytest.mark.parametrize("name,data", [
    ("stop-all", {}), ("broadcast.stop", {"ports": '["COM7"]'})])
def test_a_stop_of_a_board_does_not_wait_for_the_saved_settings(ws, name, data):
    board = ws.board("COM7")
    ws.start()
    reply = while_settings_are_held(ws.ask(name, **data))
    assert (reply.status_code, board.wire) == (200, ["stopscan\n"])


@pytest.mark.parametrize("during_post", [False, True])
def test_a_forgotten_board_never_holds_up_a_checked_stop(ws, during_post):
    a, c = ws.board("COM7"), ws.board("COM9")
    ws.start()
    ports = ["COM9", "COM7"]
    ws.plan(ports)
    real, posted = send.fixed_view, []

    def route(app, endpoint, path, body):
        if during_post and not posted:
            ws.dm.remove_device("COM9", gone=True)
        posted.append(json.loads(body)["ports"])
        return real(app, endpoint, path, body=body)

    if not during_post:
        ws.dm.remove_device("COM9", gone=True)
    with (patch.object(ws.dm, "scan_ports", return_value=[]),
          patch.object(send, "fixed_view", route)):
        reply = ws.ask("broadcast.stop", ports=json.dumps(ports))()
        assert reply.status_code == 200, reply.json
        assert posted == ([ports] if during_post else []) + [["COM7"]]
        assert (a.wire, c.wire) == (["stopscan\n"], [])
        result = reply.json["result"]
        assert result["ports"] == ports and result["sent"] == result["skipped"] == 1
        gone, = result["skipped_boards"]
        assert (gone["port"], gone["reason"]) == (
            "COM9", "No longer in the list. Nothing was sent.")
        ws.dm.remove_device("COM7", gone=True)
        all_gone = ws.ask("broadcast.stop", ports=json.dumps(ports))().json["result"]
        assert all_gone["sent"] == 0 and all_gone["results"] == []
        assert [row["port"] for row in all_gone["skipped_boards"]] == ports
        assert len(posted) == 1 + during_post


@pytest.mark.parametrize("departures", [2, 4, 5])
def test_checked_stop_rechecks_departures_and_accounts_for_every_unwritten_board(ws, departures):
    ports = [f"COM{n}" for n in range(7, 7 + departures + 1)]
    boards = [ws.board(port) for port in ports]
    ws.start()
    posted = []
    real = send.fixed_view

    def route(app, endpoint, path, body):
        targets = json.loads(body)["ports"]
        if len(posted) < departures:
            ws.dm.remove_device(targets[0], gone=True)
        posted.append(targets)
        return real(app, endpoint, path, body=body)

    with (patch.object(ws.dm, "scan_ports", return_value=[]),
          patch.object(send, "fixed_view", route)):
        reply = ws.ask("broadcast.stop", ports=json.dumps(ports))()
    assert reply.status_code == 200, reply.json
    result = reply.json["result"]
    assert posted == [ports[i:] for i in range(min(5, len(ports)))]
    assert result["checkedStop"] and result["ports"] == ports
    assert all(not board.wire for board in boards[:-1])
    skipped = {row["port"]: row["reason"] for row in result["skipped_boards"]}
    assert result["skipped"] == len(skipped)
    for port in ports[:-1]:
        assert skipped[port] == "No longer in the list. Nothing was sent."
    if departures == 5:
        assert skipped[ports[-1]] == "The board list kept changing. Nothing was sent."
        assert boards[-1].wire == [] and result["sent"] == 0
    else:
        assert boards[-1].wire == ["stopscan\n"] and result["sent"] == 1


def test_checked_stop_never_retries_an_unrelated_400_when_a_board_leaves(ws):
    a, b = ws.board("COM7"), ws.board("COM8")
    ws.start()

    def refuse(app, endpoint, path, body):
        ws.dm.remove_device("COM8", gone=True)
        return app.response_class('{"error":"Bad input."}', 400, mimetype="application/json")

    with patch.object(send, "fixed_view", side_effect=refuse) as route:
        reply = ws.ask("broadcast.stop", ports='["COM7","COM8"]')()
    route.assert_called_once()
    assert reply.status_code == 400 and reply.json["error"] == "Bad input."
    assert a.wire == b.wire == []


@pytest.mark.parametrize("failure", ["no skips", "exception", "503"])
def test_checked_stop_after_a_write_keeps_receipts_or_reports_interruption(ws, failure):
    a = ws.board("COM7")
    ws.start()
    real = send.fixed_view

    def route(app, endpoint, path, body):
        response = real(app, endpoint, path, body=body)
        if failure == "exception":
            raise RuntimeError("reading the receipt")
        if failure == "503":
            return app.response_class('{"error":"Unavailable."}', 503, mimetype="application/json")
        data = response.get_json()
        del data["skipped_boards"]
        return app.response_class(json.dumps(data), 200, mimetype="application/json")

    with patch.object(send, "fixed_view", side_effect=route) as post:
        reply = ws.ask("broadcast.stop", ports='["COM7"]')()
    post.assert_called_once()
    assert a.wire == ["stopscan\n"]
    if failure == "no skips":
        assert reply.status_code == 200, reply.json
        result = reply.json["result"]
        assert result["skipped_boards"] == []
        assert result["results"][0]["written"] == 1
    else:
        assert reply.status_code == 503
        assert reply.json == {"error": "Interrupted. State unknown.", "interrupted": True,
                              "requestId": ANY}


def test_checked_stop_keeps_the_route_skips_and_only_selected_owed_stops(ws):
    a, b = ws.board("COM7"), ws.board("COM8")
    ws.start()
    ws.dm.close_connection("COM8")
    owed = [{"port": port, "owed_id": n, "state": "owed"}
            for n, port in enumerate(["COM7", "COM8"], 1)]
    with patch.object(ws.dm, "owed_stops", return_value=owed):
        mixed = ws.ask("broadcast.stop", ports='["COM8","COM7"]')().json["result"]
        assert mixed["sent"] == mixed["skipped"] == 1
        assert mixed["results"][0]["port"] == "COM7"
        reply = ws.ask("broadcast.stop", ports='["COM8"]')()
    assert reply.status_code == 200, reply.json
    result = reply.json["result"]
    assert result["checkedStop"] is True and result["verb"] == "stop_all"
    assert result["sent"] == 0 and result["results"] == [] and result["skipped"] == 1
    assert result["error"] == send.broadcast_api.NONE_READY
    assert result["skipped_boards"] == mixed["skipped_boards"]
    assert result["skipped_boards"][0]["reason"] == "not connected"
    assert result["owed_stops"] == owed[1:]
    assert (a.wire, b.wire) == (["stopscan\n"], [])


def test_checked_stop_uses_live_boards_despite_an_old_plan_revision_and_limit(ws):
    old = ws.board("COM7")
    ws.start()
    ws.plan(["COM7"])
    stop = ws.ask("broadcast.stop", ports='["COM7","COM9"]')
    new = ws.relink("COM7")
    added = ws.board("COM9")
    with patch.object(webapp.RateLimiter, "allow", return_value=False):
        assert ws.ask("broadcast.sendPlan", ports="", command="")().status_code == 429
        reply = stop()
    assert reply.status_code == 200, reply.json
    assert reply.json["revision"] != ws.boot["revision"]
    assert old.wire == [] and new.wire == added.wire == ["stopscan\n"]


def test_checked_stop_requires_an_operator_and_csrf(ws):
    a = ws.board("COM7")
    ws.start()
    stop = ws.ask("broadcast.stop", ports='["COM7"]')
    with patch.dict(ws.headers, clear=True):
        assert stop().status_code == 403
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        assert stop().status_code == 403
    assert a.wire == []


def test_checked_stop_rejects_empty_malformed_and_oversized_lists(ws):
    a = ws.board("COM7")
    ws.start()
    for text in ("", "COM7", '"COM7"', "null", "[]", '[""]', '["COM7",7]'):
        reply = ws.ask("broadcast.stop", ports=text)()
        assert reply.status_code == 400, reply.json
        assert reply.json["error"] == "ports must be a list of port names"
    limit = send.broadcast_api.MAX_PORTS
    reply = ws.ask("broadcast.stop", ports=json.dumps(["COM7"] * (limit + 1)))()
    assert reply.status_code == 400
    assert reply.json["error"] == f"ports names more than {limit} boards"
    assert a.wire == []


@pytest.mark.parametrize("status", [400, 403, 409, 500, 200])
def test_checked_stop_never_repeats_a_refusal_or_an_unreadable_reply(ws, status):
    ws.board("COM7")
    ws.start()
    response = ws.app.response_class(
        '{"error":"Unavailable."}', status, mimetype="application/json")
    if status == 200:
        response = ws.app.response_class("not json")
    with patch.object(send, "fixed_view", return_value=response) as route:
        reply = ws.ask("broadcast.stop", ports='["COM7"]')()
    route.assert_called_once()
    if 400 <= status < 500:
        assert (reply.status_code, reply.json["error"]) == (status, "Unavailable.")
    else:
        assert reply.status_code == 503
        assert reply.json == {"error": "Interrupted. State unknown.", "interrupted": True,
                              "requestId": ANY}


def test_production_binds_the_sends_and_checked_stop_with_their_labels():
    access = Access("operator", "browser", {})
    book = bindings.catalogue(routes.ROOT, required={"context.filter"})
    live = {c["id"]: c for c in book.registry.snapshot(access)["commands"]
            if c["page"] == "broadcast"}
    mine = {"broadcast.sendPlan", "broadcast.stop", *send.INTENT.values(), *send.LINE.values()}
    assert set(send.bind(None)) == mine and mine <= set(book.bind(None))
    for table in (send.INTENT, send.LINE):
        for level, command_id in table.items():
            item = live[command_id]
            assert (item["dangerClass"], item["qualifiers"], item["confirmation"]) == (
                ["TX"], list(level), "required")
    assert live["broadcast.sendPlan"]["dangerClass"] == ["READ"]
    assert live["broadcast.stop"]["dangerClass"] == ["STOP"]
    assert live["broadcast.stop"]["confirmation"] == "none"


def test_the_plan_names_each_checked_board_and_the_label_of_each_send(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8", "flipper")
    ws.start()
    plan = ws.plan(["COM7", "COM8"], command="attack -t deauth")
    intents = {item["verb"]: item for item in plan["intents"]}
    assert "stop_all" not in intents
    assert intents["find_aps"]["send"] == {"id": "broadcast.transmit", "dangerClass": ["TX"],
                                           "qualifiers": []}
    assert intents["deauth_all"]["send"]["id"] == "broadcast.transmitLab"
    assert intents["find_aps"]["signature"] == ws.hub.broadcast.plan(
        send.broadcast_api.INTENTS["find_aps"], ["COM7", "COM8"]).signature
    assert plan["line"]["send"]["id"] == "broadcast.lineLab"
    assert [(b["port"], b["connected"]) for b in plan["boards"]] == [
        ("COM7", True), ("COM8", True)]
    assert (com7.wire, com8.wire) == ([], [])


def test_an_intent_is_reviewed_then_sent_with_a_receipt_for_every_board(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8", "flipper")
    ws.start()
    listed = ws.intent("find_aps", ["COM7", "COM8"])
    review, sent = ws.reviewed("broadcast.transmit", verb="find_aps",
                               signature=listed["signature"], ports='["COM7", "COM8"]',
                               consent=False)
    assert review["consequences"] == "Transmit a signal."
    assert sent.status_code == 200, sent.json
    result = sent.json["result"]
    assert [(r["port"], r["status"]) for r in result["results"]] == [("COM7", "sent")]
    assert result["skipped_boards"][0]["port"] == "COM8"
    assert (com7.wire, com8.wire) == (["scanall\n"], [])
    assert "broadcast_intent" in ws.audit.actions()


def test_a_labelled_intent_goes_only_through_its_labelled_command_and_its_consent(ws):
    com7 = ws.board("COM7")
    ws.start()
    listed = ws.intent("deauth_all", ["COM7"])
    request = dict(verb="deauth_all", signature=listed["signature"], ports='["COM7"]')
    plain = ws.ask("broadcast.transmit", **request, consent=True)()
    assert (plain.status_code, plain.json["error"]) == (403, CHANGED_ACTION)
    review, refused = ws.reviewed("broadcast.transmitLab", **request, consent=False)
    assert "CONTROLLED-LAB-ONLY WARNING" in review["consequences"]
    assert refused.status_code == 403
    assert refused.json["error"] == "This intent transmits. Confirm authorized use to send it."
    assert com7.wire == []
    _, sent = ws.reviewed("broadcast.transmitLab", **request, consent=True)
    assert sent.status_code == 200, sent.json
    assert com7.wire == DEAUTH_WIRE


def test_the_decision_is_bound_to_the_boards_the_plan_and_the_revision(ws):
    com7 = ws.board("COM7")
    ws.start()
    listed = ws.intent("find_aps", ["COM7"])
    request = dict(verb="find_aps", signature=listed["signature"], ports='["COM7"]',
                   consent=False)
    post = ws.ask("broadcast.transmit", **request)
    decision = post().json["decision"]
    other = post(decision, request={**request, "ports": '["COM7", "COM8"]'})
    assert other.status_code in {400, 403}
    decision = post().json["decision"]
    ws.relink("COM7")
    after = post(decision)
    assert (after.status_code, after.json["error"]) == (409, CHANGED)
    com8 = ws.board("COM8")
    stale = ws.ask("broadcast.transmit", **{**request, "ports": '["COM7", "COM8"]'})()
    assert (stale.status_code, stale.json["error"]) == (409, "The document changed.")
    ws.boot = bootstrap(ws.client, PAGE)[1]
    looked = ws.ask("broadcast.transmit", **{**request, "ports": '["COM7", "COM8"]'})()
    assert (looked.status_code, looked.json["error"]) == (409, CHANGED)
    assert (com7.wire, com8.wire) == ([], [])


def test_a_board_that_changed_after_the_confirmation_gets_its_own_refusal(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    listed = ws.intent("find_aps", ["COM7", "COM9"])
    later = []
    ws.between_confirmation_and_send(lambda: later.append(ws.relink("COM9")))
    _, sent = ws.reviewed("broadcast.transmit", verb="find_aps", signature=listed["signature"],
                          ports='["COM7", "COM9"]', consent=False)
    assert sent.status_code == 200, sent.json
    result = sent.json["result"]
    assert [(r["port"], r["status"], r.get("kind")) for r in result["results"]] == [
        ("COM7", "sent", None), ("COM9", "skipped", send.CHANGED_KIND)]
    assert result["results"][1]["detail"] == send.CHANGED_BOARD
    assert (com7.wire, com9.wire, later[0].wire) == (["scanall\n"], [], [])


def test_a_board_at_its_gate_still_stops_the_whole_send(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    listed = ws.intent("find_aps", ["COM7", "COM9"])
    ws.between_confirmation_and_send(lambda: com9.emit(PROMPT_LINE))
    _, sent = ws.reviewed("broadcast.transmit", verb="find_aps", signature=listed["signature"],
                          ports='["COM7", "COM9"]', consent=False)
    assert sent.status_code == 409 and "COM9" in sent.json["error"]
    assert (com7.wire, com9.wire) == ([], [])


def test_a_typed_line_is_reviewed_labelled_and_sent_to_each_checked_board(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    ports = '["COM7", "COM9"]'
    plain = ws.ask("broadcast.line", command="attack -t deauth", ports=ports, consent=True)()
    assert (plain.status_code, plain.json["error"]) == (403, UNCLASSIFIED)
    assert ws.plan(["COM7", "COM9"], "scanall")["line"]["send"]["id"] == "broadcast.line"
    _, sent = ws.reviewed("broadcast.line", command="scanall", ports=ports, consent=False)
    assert sent.status_code == 200, sent.json
    result = sent.json["result"]
    assert result["command"] == "[withheld]"
    assert [(r["port"], r["status"]) for r in result["results"]] == [
        ("COM7", "sent"), ("COM9", "sent")]
    _, armed = ws.reviewed("broadcast.lineLab", command="attack -t deauth", ports=ports,
                           consent=True)
    assert armed.status_code == 200, armed.json
    assert com7.wire == com9.wire == ["scanall\n", "attack -t deauth\n"]
    assert ws.audit.actions().count("serial_broadcast") == 4


def test_a_typed_line_skips_only_the_board_that_changed_after_the_confirmation(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    later = []
    ws.between_confirmation_and_send(lambda: later.append(ws.relink("COM9")))
    _, sent = ws.reviewed("broadcast.line", command="scanall", ports='["COM7", "COM9"]',
                          consent=False)
    assert sent.status_code == 200, sent.json
    result = sent.json["result"]
    assert [(r["port"], r["status"]) for r in result["results"]] == [
        ("COM7", "sent"), ("COM9", "skipped")]
    assert result["results"][1]["error"] == send.CHANGED_BOARD
    assert (result["sent"], result["failed"]) == (1, 1)
    assert (com7.wire, com9.wire, later[0].wire) == (["scanall\n"], [], [])


def test_a_typed_line_never_reaches_a_board_that_replaced_a_reviewed_one_mid_send(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    later = []

    def swap_com9_while_com7_is_written(port, _command):
        if port == "COM7" and not later:
            later.append(ws.relink("COM9"))

    ws.dm.on_command_sent(swap_com9_while_com7_is_written)
    _, sent = ws.reviewed("broadcast.line", command="scanall", ports='["COM7", "COM9"]',
                          consent=False)
    assert sent.status_code == 200, sent.json
    result = sent.json["result"]
    assert [(r["port"], r["status"], r.get("kind")) for r in result["results"]] == [
        ("COM7", "sent", None), ("COM9", "skipped", send.CHANGED_KIND)]
    assert result["results"][1]["error"] == send.CHANGED_BOARD
    assert (result["sent"], result["failed"]) == (1, 1)
    assert (com7.wire, com9.wire, later[0].wire) == (["scanall\n"], [], [])


def test_a_typed_line_with_a_board_at_its_gate_is_refused_before_the_route(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    reviewed = ws.hub.broadcast.connection("COM9")
    later = []

    def gate_com7_and_replace_com9():
        com7.emit(PROMPT_LINE)
        later.append(ws.relink("COM9"))

    ws.between_confirmation_and_send(gate_com7_and_replace_com9)
    routed = []
    real = send.fixed_view

    def route(app, endpoint, path, body=None, **given):
        routed.append(json.loads(body))
        return real(app, endpoint, path, body=body, **given)

    with patch.object(send, "fixed_view", route):
        _, sent = ws.reviewed("broadcast.line", command="scanall", ports='["COM7", "COM9"]',
                              consent=False)
    assert ws.hub.broadcast.connection("COM9") != reviewed
    assert sent.status_code == 409 and "COM7" in sent.json["error"], sent.json
    assert "Nothing was sent to any device." in sent.json["error"]
    assert routed == []
    assert (com7.wire, com9.wire, later[0].wire) == ([], [], [])


def gate_the_relinked_board_as_the_route_is_called(ws, port):
    """*port* drops and comes back after the confirmation, and its new link comes to its gate
    just as the handler calls the inner route: after the handler's own look at the gates."""
    later, routed = [], []
    ws.between_confirmation_and_send(lambda: later.append(ws.relink(port)))
    real = send.fixed_view

    def route(app, endpoint, path, body=None, **given):
        routed.append(json.loads(body))
        later[0].emit(PROMPT_LINE)
        return real(app, endpoint, path, body=body, **given)
    return later, routed, route


def test_a_typed_line_stops_when_a_changed_board_comes_to_its_gate_before_the_route(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    later, routed, route = gate_the_relinked_board_as_the_route_is_called(ws, "COM7")
    with patch.object(send, "fixed_view", route):
        _, sent = ws.reviewed("broadcast.line", command="scanall", ports='["COM7", "COM9"]',
                              consent=False)
    assert ws.dm.gate("COM7") is not None
    assert sent.status_code == 409 and "COM7" in sent.json["error"], sent.json
    assert "Nothing was sent to any device." in sent.json["error"]
    assert [body["ports"] for body in routed] == [["COM9"]]
    assert (com7.wire, com9.wire, later[0].wire) == ([], [], [])


def test_an_intent_stops_when_a_changed_board_comes_to_its_gate_before_the_route(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    listed = ws.intent("find_aps", ["COM7", "COM9"])
    later, routed, route = gate_the_relinked_board_as_the_route_is_called(ws, "COM9")
    with patch.object(send, "fixed_view", route):
        _, sent = ws.reviewed("broadcast.transmit", verb="find_aps",
                              signature=listed["signature"], ports='["COM7", "COM9"]',
                              consent=False)
    assert ws.dm.gate("COM9") is not None
    assert sent.status_code == 409 and "COM9" in sent.json["error"], sent.json
    assert [body["ports"] for body in routed] == [["COM7"]]
    assert (com7.wire, com9.wire, later[0].wire) == ([], [], [])


@pytest.mark.parametrize("intent,point", [
    (False, "known"), (False, "busy"), (False, "writing"),
    (True, "dispatch"), (True, "writing"),
])
def test_checked_board_reaches_gate_during_preparation(ws, monkeypatch, intent, point):
    old, recipient = ws.board("COM7"), ws.board("COM9")
    ws.start()
    ports = ["COM7", "COM9"]
    later, raised = [], []
    ws.between_confirmation_and_send(lambda: later.append(ws.relink("COM7")))

    def gate():
        if later and not raised:
            later[0].emit(PROMPT_LINE)
            raised.append(True)

    if point == "writing":
        ws.dm.on_command_writing(lambda port, line: gate())
    elif point == "dispatch":
        publish = ws.bus.publish

        def publishing(topic, *args, **kwargs):
            if topic == "broadcast.started":
                gate()
            return publish(topic, *args, **kwargs)

        monkeypatch.setattr(ws.bus, "publish", publishing)
    else:
        obj, name = (ws.dm, "list_devices") if point == "known" else (ws.engine, "is_port_busy")
        real = getattr(obj, name)

        def checking(*args, **kwargs):
            result = real(*args, **kwargs)
            gate()
            return result

        monkeypatch.setattr(obj, name, checking)

    if intent:
        signature = ws.intent("find_aps", ports)["signature"]
        _, sent = ws.reviewed("broadcast.transmit", verb="find_aps", signature=signature,
                              ports=json.dumps(ports), consent=False)
    else:
        _, sent = ws.reviewed("broadcast.line", command="help", ports=json.dumps(ports),
                              consent=False)
    assert raised and ws.dm.gate("COM7") is not None
    assert (old.wire, later[0].wire, recipient.wire) == ([], [], [])
    assert sent.status_code == 409 and "COM7" in sent.json["error"], sent.json


@pytest.mark.parametrize("workspace", [False, True])
@pytest.mark.parametrize("first", ["meshtastic", "zero bytes"])
@pytest.mark.parametrize("point", ["take back", "busy", "writing"])
def test_no_write_keeps_the_whole_selection_at_the_gate(ws, monkeypatch, workspace, first, point):
    one = ws.board("COM5", "meshtastic" if first == "meshtastic" else "marauder")
    checked, two = ws.board("COM7"), ws.board("COM9")
    ws.start()
    if first == "zero bytes":
        monkeypatch.setattr(one, "write", _refused_before_a_byte(one))
    busy = ws.engine.is_port_busy
    refused = []

    def take_back():
        refused.append("COM5")
        if point == "take back":
            checked.emit(PROMPT_LINE)

    def writing(port, line):
        if port == "COM5":
            return take_back
        if port == "COM9" and point == "writing":
            checked.emit(PROMPT_LINE)

    def checking(port):
        if port == "COM9" and refused and point == "busy":
            checked.emit(PROMPT_LINE)
        return busy(port)

    ws.dm.on_command_writing(writing)
    monkeypatch.setattr(ws.engine, "is_port_busy", checking)
    if workspace:
        _, reply = ws.reviewed("broadcast.line", command="help", consent=False,
                               ports='["COM5", "COM9", "COM7"]')
    else:
        reply = ws.client.post("/api/broadcast", headers=ws.headers, json={
            "command": "help", "ports": ["COM5", "COM9"], "checked": ["COM7"]})
    assert refused == ["COM5"] and ws.dm.gate("COM7") is not None
    assert one.wire == two.wire == checked.wire == []
    assert reply.status_code == 409 and "COM7" in reply.json["error"]


@pytest.mark.parametrize("point", ["before busy check", "after busy check", "writing"])
@pytest.mark.parametrize("uncertain", [False, True])
def test_a_later_gate_never_erases_an_earlier_write_receipt(ws, monkeypatch, uncertain, point):
    one, checked, two = ws.board("COM5"), ws.board("COM7"), ws.board("COM9")
    ws.start()
    if uncertain:
        monkeypatch.setattr(one, "write", _interrupted(one))
    busy = ws.engine.is_port_busy

    def checking(port):
        if port == "COM9" and one.wire and point == "before busy check":
            checked.emit(PROMPT_LINE)
        result = busy(port)
        if port == "COM9" and one.wire and point == "after busy check":
            checked.emit(PROMPT_LINE)
        return result

    def writing(port, line):
        if port == "COM9" and point == "writing":
            checked.emit(PROMPT_LINE)

    monkeypatch.setattr(ws.engine, "is_port_busy", checking)
    ws.dm.on_command_writing(writing)
    reply = ws.client.post("/api/broadcast", headers=ws.headers, json={
        "command": "help", "ports": ["COM5", "COM9"], "checked": ["COM7"]})
    assert one.wire == ["help\n"] and not checked.wire
    assert reply.status_code == 200
    assert ws.dm.gate("COM7") is not None
    body = reply.json
    if uncertain:
        assert not two.wire and body["unknown"] == body["failed"] == 1 and body["sent"] == 0
        first, second = body["results"]
        assert first["port"] == "COM5" and first["status"] == "unknown"
        assert second["port"] == "COM9" and "COM7" in second["error"]
        assert "error" not in body and "Nothing was sent to any device" not in str(body)
        assert body["gated"] is True and body["ports"] == ["COM7"]
        gate, = body["gates"]
        assert gate["port"] == "COM7" and gate["prompt"] == ws.dm.gate("COM7").prompt
    else:
        assert body["sent"] == 2 and two.wire == one.wire
        assert not {"gated", "ports", "gates"}.intersection(body)


def test_gate_while_the_first_recipient_waits_stops_every_recipient(ws):
    checked, one, two = ws.board("COM7"), ws.board("COM8"), ws.board("COM9")
    ws.start()
    waiting, resume = Event(), Event()

    def before_write(port, command):
        waiting.set()
        resume.wait()

    ws.dm.on_command_writing(before_write)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(ws.client.post, "/api/broadcast", headers=ws.headers, json={
            "command": "help", "ports": ["COM8", "COM9"], "checked": ["COM7"]})
        pending.add_done_callback(lambda _: waiting.set())
        waiting.wait()
        try:
            assert not pending.done()
            checked.emit(PROMPT_LINE)
        finally:
            resume.set()
        reply = pending.result()
    assert reply.status_code == 409 and reply.json["ports"] == ["COM7"]
    assert checked.wire == one.wire == two.wire == []


def test_a_typed_line_gives_the_route_the_connections_the_review_saw(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    seen = {port: ws.hub.broadcast.connection(port) for port in ("COM7", "COM9")}
    routed = []
    real = send.fixed_view

    def route(app, endpoint, path, body=None, **given):
        routed.append(json.loads(body))
        return real(app, endpoint, path, body=body, **given)

    with patch.object(send, "fixed_view", route):
        _, sent = ws.reviewed("broadcast.line", command="scanall", ports='["COM7", "COM9"]',
                              consent=False)
    assert sent.status_code == 200, sent.json
    assert [body["connections"] for body in routed] == [seen]
    assert com7.wire == com9.wire == ["scanall\n"]


def test_the_broadcast_route_writes_a_line_only_on_the_connection_it_is_given(ws):
    com7 = ws.board("COM7")
    ws.start()
    seen = ws.hub.broadcast.connection("COM7")

    def post(connections):
        return ws.client.post("/api/broadcast", headers=ws.headers, json={
            "command": "scanall", "ports": ["COM7"], "connections": connections})

    assert post({}).status_code == 400
    other = post({"COM7": seen + 1})
    assert other.json["results"] == [{"port": "COM7", "status": "skipped",
                                      "kind": send.CHANGED_KIND, "error": send.CHANGED_BOARD}]
    assert com7.wire == []
    assert post({"COM7": seen}).json["results"] == [{"port": "COM7", "status": "sent"}]
    assert com7.wire == ["scanall\n"]


def test_both_broadcast_routes_stop_at_the_gate_of_a_checked_board_they_send_nothing_to(ws):
    com7, com9 = ws.board("COM7"), ws.board("COM9")
    ws.start()
    signature = ws.intent("find_aps", ["COM9"])["signature"]

    def line(checked):
        return ws.client.post("/api/broadcast", headers=ws.headers, json={
            "command": "scanall", "ports": ["COM9"], "checked": checked})

    def intent(checked):
        return ws.client.post("/api/broadcast/intent", headers=ws.headers, json={
            "verb": "find_aps", "signature": signature, "ports": ["COM9"], "checked": checked})

    for send_ in (line, intent):
        for wrong in ("COM7", [""], [7], ["COM7"] * 65):
            reply = send_(wrong)
            assert reply.status_code == 400 and "checked must be" in reply.json["error"]
    com7.emit(PROMPT_LINE)
    for send_ in (line, intent):
        reply = send_(["COM7", "COM9"])
        assert reply.status_code == 409 and reply.json["ports"] == ["COM7"], reply.json
        assert reply.json["gated"] is True and "COM7" in reply.json["error"]
    assert (com7.wire, com9.wire) == ([], [])
    assert line(["COM9"]).json["sent"] == 1
    assert intent([]).json["sent"] == 1
    assert (com7.wire, com9.wire) == ([], ["scanall\n", "scanall\n"])


@pytest.mark.parametrize("request_, words", [
    ({"verb": "stop_all", "signature": "", "ports": '["COM7"]'}, "STOP ALL has its own button"),
    ({"verb": "jam", "signature": "", "ports": '["COM7"]'}, "verb must be one of"),
    ({"verb": "find_aps", "signature": "", "ports": '["COM5"]'}, "does not know: COM5"),
    ({"verb": "find_aps", "signature": "", "ports": "COM7"}, "Check boards from the list"),
    ({"verb": "find_aps", "signature": "", "ports": '["COM7", "COM7"]'}, "more than once"),
])
def test_a_send_names_only_known_boards_and_intents(ws, request_, words):
    com7 = ws.board("COM7")
    ws.start()
    reply = ws.ask("broadcast.transmit", **request_, consent=False)()
    assert reply.status_code == 400 and words in reply.json["error"], reply.json
    assert com7.wire == []


def test_without_the_device_layer_the_page_says_so(ws):
    ws.board("COM7")
    ws.start()
    ws.app.config["cc_hub"] = None
    reply = ws.ask("broadcast.sendPlan", ports="", command="")()
    assert reply.status_code == 503
    assert reply.json["error"] == send.broadcast_api.NO_HUB


def test_a_send_with_no_readable_answer_is_unknown_never_refused(ws):
    ws.board("COM7")
    ws.start()
    listed = ws.intent("find_aps", ["COM7"])
    unreadable = ws.app.response_class("not json", status=200)
    with patch.object(send, "fixed_view", return_value=unreadable):
        _, sent = ws.reviewed("broadcast.transmit", verb="find_aps",
                              signature=listed["signature"], ports='["COM7"]', consent=False)
    # The boards may have been written: the page must not say "Not sent".
    assert sent.status_code == 503
    assert sent.json == {"error": "Interrupted. State unknown.", "interrupted": True,
                         "requestId": ANY}
