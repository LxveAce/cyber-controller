"""The dock's terminal, Operate / Console and Inventory's Terminal through the workspace door.

Lines go through the app's own ``/api/command`` and land in the simulated board's ``wire``
list. The serial stream the pages read is the app's own Socket.IO handler, driven with the
Socket.IO test client. Nothing reaches a port or a radio.
"""

import json
import secrets
from unittest.mock import ANY, patch

import pytest

from src.core import safety
from src.core.cross_comm_hub import CrossCommHub
from src.ui.web import app as webapp
from src.ui.web.broadcast_api import CHANGED_BOARD
from src.ui.web.workspace.handlers import wire_console, wire_terminal
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.providers import FieldDocuments
from src.ui.web.workspace.kit.registry import Access
from tests.test_web_send_gate import PROMPT_LINE
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_dispatch import (
    COMMANDS, INVOKE, OfflineField, bootstrap, no_settings_read_under_the_start_lock, sign_in,
    while_settings_are_held)
from tests.workspace.test_wire_broadcast_send import Boards
from tests.workspace.test_wire_fleet import QUERY

UNCLASSIFIED = ("The app now reads this line differently. Nothing was sent. Send it again to "
                "see how it is read.")
EXPIRED = "Decision expired or changed."
SAFE, LAB = "scanap", "attack -t deauth"
TERMINAL_PAGES = ("/work/devices/inventory", "/work/operate/console", "/work/operate/broadcast",
                  "/work/scan/hosts")


class Desk(Boards):
    """The app with the workspace on and the hub, opened on one page."""

    def open_page(self, page):
        self.page = page
        self.boot = bootstrap(self.client, page)[1]

    def start(self, page="/work/operate/console", **kwargs):
        with patch("src.security.win_acl._run_icacls", return_value=False):
            self.app, self.sio = webapp.create_app(
                self.dm, self.engine, self.bus, self.pool, audit=self.audit,
                desktop_token="one-use", host_shell_loopback=True, field=OfflineField, **kwargs)
        self._apps.append(self.app)
        self.app.config["WORKSPACE_ENABLED"] = True
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
        self.app.config["cc_hub"] = self.hub
        self.client, self.headers = sign_in(self.app)
        self.field = self.app.extensions["cc_field"]
        self.open_page(page)

    def ask(self, command_id, **request):
        body = dict(id=command_id, request=request, documentId=self.boot["documentId"],
                    revision=self.boot["revision"],
                    registryRevision=self.client.get(COMMANDS).json["revision"])

        def post(decision=None, confirm="true", **changes):
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": confirm} if decision else {}
            return self.client.post(INVOKE, json=body | changes, headers=self.headers | extra)
        return post

    def read(self, ids, port, command):
        reply = self.ask(ids["read"], port=port, command=command)()
        assert reply.status_code == 200, reply.json
        return reply.json["result"]


@pytest.fixture
def desk(monkeypatch, safety_settings):  # noqa: F811
    apps = []
    rig = Desk(monkeypatch, apps)
    yield rig
    if rig.hub is not None:
        rig.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


DOORS = [pytest.param(wire_terminal.TERMINAL, id="terminal"),
         pytest.param(wire_console.CONSOLE, id="console")]


@pytest.mark.parametrize("ids", DOORS)
def test_a_changed_reading_refuses_before_writing(desk, ids):
    board = desk.board("COM7")
    desk.start()
    with patch.object(wire_terminal, "qualifiers", return_value=("lab-only",)):
        blocked = desk.ask(ids[()], port="COM7", command="help")()
    assert board.wire == []
    assert (blocked.status_code, blocked.json["error"]) == (403, UNCLASSIFIED)


def test_production_binds_every_line_by_its_reading_and_the_terminal_on_every_page():
    access = Access("operator", "browser", {})
    book = bindings.catalogue(routes.ROOT, required={"context.filter"})
    live = {c["id"]: c for c in book.registry.snapshot(access)["commands"]}
    for ids in (wire_terminal.TERMINAL, wire_console.CONSOLE):
        assert live[ids["read"]]["dangerClass"] == ["READ"]
        assert (live[ids[()]]["dangerClass"], live[ids[()]]["confirmation"]) == (["READ"], "none")
        for level in (("lab-only",), ("illegal-tx",)):
            item = live[ids[level]]
            assert (item["dangerClass"], item["qualifiers"], item["confirmation"]) == (
                ["TX"], list(level), "required")
        item = live[ids["change"]]
        assert (item["dangerClass"], item["qualifiers"], item["confirmation"]) == (
            ["WRITES"], [], "required")
    assert live["console.commands"]["dangerClass"] == ["READ"]
    # The fixture commands they stand in for are gone from production.
    for fixture in ("console.catalog", "console.read", "console.lab", "console.restricted"):
        assert fixture not in live
    assert {book.owners[i] for i in wire_terminal.TERMINAL.values()} == {"context"}
    assert {book.owners[i] for i in wire_console.CONSOLE.values()} == {"console"}


def test_the_terminal_reads_and_sends_on_every_page(desk):
    com7 = desk.board("COM7")
    desk.start()
    for page in TERMINAL_PAGES:
        desk.open_page(page)
        assert desk.read(wire_terminal.TERMINAL, "COM7", SAFE)["send"]["id"] == "terminal.line"
    sent = desk.ask("terminal.line", port="COM7", command=SAFE)()
    assert sent.status_code == 200, sent.json
    assert sent.json["result"] == {"kind": "lineSent", "port": "COM7", "command": SAFE,
                                   "danger": "", "disposition": "host_write_complete"}
    assert com7.wire == ["scanap\n"]
    assert "serial_command" in desk.audit.actions()


@pytest.mark.parametrize("ids", DOORS)
def test_a_safe_line_goes_as_the_route_sends_it_with_no_review(desk, ids):
    com7 = desk.board("COM7")
    desk.start()
    reading = desk.read(ids, "COM7", SAFE)
    assert reading["send"] == {"id": ids[()], "dangerClass": ["READ"], "qualifiers": []}
    assert (reading["danger"], reading["asks"], reading["words"]) == ("", False, "")
    for level in (("lab-only",), ("illegal-tx",)):
        # No review is even offered: the reading does not match the send.
        refused = desk.ask(ids[level], port="COM7", command=SAFE)()
        assert (refused.status_code, refused.json["error"]) == (403, UNCLASSIFIED)
    assert com7.wire == []
    assert desk.ask(ids[()], port="COM7", command=SAFE)().status_code == 200
    assert com7.wire == ["scanap\n"]


@pytest.mark.parametrize("ids", DOORS)
def test_a_labelled_line_shows_the_routes_words_and_goes_only_after_its_review(desk, ids):
    com7 = desk.board("COM7")
    desk.start()
    reading = desk.read(ids, "COM7", LAB)
    assert reading["send"] == {"id": ids[("lab-only",)], "dangerClass": ["TX"],
                               "qualifiers": ["lab-only"]}
    route = desk.client.post("/api/command", headers=desk.headers,
                             json={"port": "COM7", "command": LAB})
    assert route.status_code == 403 and route.json["needs_confirm"] is True
    assert (reading["danger"], reading["asks"], reading["words"]) == (
        route.json["danger"], True, route.json["label"])
    assert "CONTROLLED-LAB-ONLY WARNING" in reading["words"]
    for wrong in (ids[()], ids[("illegal-tx",)]):
        reply = desk.ask(wrong, port="COM7", command=LAB)()
        assert (reply.status_code, reply.json["error"]) == (403, UNCLASSIFIED)
    assert com7.wire == []
    post = desk.ask(ids[("lab-only",)], port="COM7", command=LAB)
    review = post()
    assert review.status_code == 428 and "Transmit a signal." in review.json["consequences"]
    sent = post(review.json["decision"])
    assert sent.status_code == 200, sent.json
    assert sent.json["result"]["danger"] == "lab-only"
    assert com7.wire == ["attack -t deauth\n"]


@pytest.mark.parametrize("ids", DOORS)
@pytest.mark.parametrize("level,line", [(("lab-only",), LAB), (("illegal-tx",), "jam all")])
def test_a_forged_or_replayed_confirmation_is_refused(desk, ids, level, line):
    com7 = desk.board("COM7")
    desk.start()
    assert safety.device_danger(line, desk.dm.get_device("COM7")) == level[0]
    post = desk.ask(ids[level], port="COM7", command=line)
    forged = post(secrets.token_urlsafe(32))
    assert (forged.status_code, forged.json["error"], forged.json["refused"]) == (
        403, EXPIRED, True)
    decision = post().json["decision"]
    unconfirmed = post(decision, confirm="false")
    assert (unconfirmed.status_code, unconfirmed.json["error"]) == (403, EXPIRED)
    decision = post().json["decision"]
    other = post(decision, request={"port": "COM7", "command": line + " "})
    assert other.status_code == 403
    decision = post().json["decision"]
    assert post(decision).status_code == 200
    replay = post(decision)
    assert (replay.status_code, replay.json["error"]) == (403, EXPIRED)
    assert com7.wire == [line + "\n"]


def test_a_board_replaced_after_the_review_gets_nothing(desk):
    com7 = desk.board("COM7")
    desk.start()
    post = desk.ask("terminal.lineLab", port="COM7", command=LAB)
    decision = post().json["decision"]
    later = desk.relink("COM7")
    stale = post(decision)
    assert stale.status_code in {403, 409} and stale.json["refused"] is True
    assert com7.wire == later.wire == []


def test_a_board_replaced_between_the_confirmation_and_the_write_gets_nothing(desk):
    com7 = desk.board("COM7")
    desk.start()
    later = []
    desk.between_confirmation_and_send(lambda: later.append(desk.relink("COM7")))
    post = desk.ask("terminal.lineLab", port="COM7", command=LAB)
    sent = post(post().json["decision"])
    assert (sent.status_code, sent.json["error"], sent.json["refused"]) == (
        409, CHANGED_BOARD, True)
    assert com7.wire == later[0].wire == []


def test_the_command_route_writes_a_reviewed_line_only_on_the_connection_it_names(desk):
    com7 = desk.board("COM7")
    desk.start()
    seen = desk.hub.broadcast.connection("COM7")

    def post(**extra):
        return desk.client.post("/api/command", headers=desk.headers,
                                json={"port": "COM7", "command": SAFE, **extra})

    for wrong in (seen + 1, "1", None):
        refused = post(connection=wrong)
        assert refused.status_code == 409
        assert refused.json["disposition"] == "definitely_not_written"
    assert com7.wire == []
    assert post(connection=seen).status_code == 200
    assert post().status_code == 200
    assert com7.wire == ["scanap\n", "scanap\n"]


def test_a_gated_busy_or_disconnected_board_refuses_in_one_line_and_gets_nothing(desk):
    com7 = desk.board("COM7")
    com8 = desk.board("COM8")
    desk.start()
    com7.emit(PROMPT_LINE)
    gated = desk.ask("terminal.line", port="COM7", command=SAFE)()
    assert gated.status_code == 409 and gated.json["refused"] is True
    assert "Dead Man's Switch" in gated.json["error"]
    with patch.object(desk.engine, "is_port_busy", lambda port: port == "COM8"):
        busy = desk.ask("terminal.line", port="COM8", command=SAFE)()
    assert busy.status_code == 409 and busy.json["refused"] is True
    desk.dm.close_connection("COM8")
    closed = desk.ask("terminal.line", port="COM8", command=SAFE)()
    assert closed.status_code == 400 and "No active connection" in closed.json["error"]
    unknown = desk.ask("terminal.line", port="COM5", command=SAFE)()
    assert unknown.status_code == 400 and unknown.json["refused"] is True
    empty = desk.ask("terminal.line", port="COM7", command="  ")()
    assert (empty.status_code, empty.json["error"]) == (400, "Type a command.")
    assert com7.wire == com8.wire == []


def test_a_write_that_may_have_gone_is_unknown_never_refused(desk):
    com7 = desk.board("COM7")
    desk.start()

    def cut(text):
        com7.wire.append(text)
        raise OSError("cable pulled")

    com7.write = cut
    sent = desk.ask("terminal.line", port="COM7", command=SAFE)()
    assert sent.status_code == 503
    assert sent.json == {"error": wire_terminal.UNKNOWN, "interrupted": True, "requestId": ANY}
    unreadable = desk.app.response_class("not json", status=200)
    with patch.object(wire_terminal, "fixed_view", return_value=unreadable):
        post = desk.ask("terminal.lineLab", port="COM7", command=LAB)
        lost = post(post().json["decision"])
    assert lost.status_code == 503 and lost.json["interrupted"] is True


def test_with_the_questions_turned_off_a_labelled_line_is_still_reviewed(desk, safety_settings):  # noqa: F811
    com7 = desk.board("COM7")
    desk.start()
    safety_settings(confirm=False, acknowledged=True)
    reading = desk.read(wire_terminal.TERMINAL, "COM7", LAB)
    assert (reading["asks"], reading["send"]["id"]) == (False, "terminal.lineLab")
    plain = desk.ask("terminal.line", port="COM7", command=LAB)()
    assert (plain.status_code, plain.json["error"]) == (403, UNCLASSIFIED)
    post = desk.ask("terminal.lineLab", port="COM7", command=LAB)
    challenge = post()
    assert challenge.status_code == 428 and challenge.json["unasked"] is True
    assert com7.wire == []
    assert post(challenge.json["decision"]).status_code == 200
    assert com7.wire == ["attack -t deauth\n"]


WORDS = "This line restarts the board. What it was doing ends.\n\nCommand:  reboot"


@pytest.mark.parametrize("asks", [True, False])
@pytest.mark.parametrize("ids", DOORS)
def test_a_line_that_restarts_the_board_is_a_write_and_never_goes_as_a_read(
        desk, ids, asks, safety_settings):  # noqa: F811
    com7 = desk.board("COM7")
    desk.start()
    safety_settings(confirm=asks, acknowledged=True)
    assert desk.read(ids, "COM7", "reboot") == {
        "kind": "lineReading", "port": "COM7", "command": "reboot", "danger": "", "asks": asks,
        "words": WORDS,
        "send": {"id": ids["change"], "dangerClass": ["WRITES"], "qualifiers": []}}
    for wrong in (ids[()], ids[("lab-only",)], ids[("illegal-tx",)]):
        reply = desk.ask(wrong, port="COM7", command="reboot")()
        assert (reply.status_code, reply.json["error"]) == (403, UNCLASSIFIED)
    for other in (SAFE, LAB):
        assert desk.ask(ids["change"], port="COM7", command=other)().status_code == 403
    assert com7.wire == []
    post = desk.ask(ids["change"], port="COM7", command="reboot")
    review = post()
    assert review.status_code == 428 and com7.wire == []
    sent = post(review.json["decision"])
    assert sent.status_code == 200, sent.json
    assert com7.wire == ["reboot\n"]


@pytest.mark.parametrize("ids", DOORS)
@pytest.mark.parametrize("firmware,line", [
    ("marauder", "stopscan"),
    # The catalog labels these, for what they end.
    *(("ghost-esp", line) for line in (
        "tplinktest off", "karma stop", "dhcpstarve stop", "blespam -s")),
])
def test_a_typed_stop_asks_nothing_and_does_not_wait_for_the_saved_settings(
        desk, ids, firmware, line):
    board = desk.board("COM7", firmware)
    desk.start()
    read = desk.ask(ids["read"], port="COM7", command=line)
    send = desk.ask(ids[()], port="COM7", command=line)
    reading = while_settings_are_held(read).json["result"]
    assert (reading["send"]["id"], reading["asks"], reading["words"]) == (ids[()], False, "")
    assert while_settings_are_held(send).status_code == 200
    older = while_settings_are_held(lambda: desk.client.post(
        "/api/command", json={"port": "COM7", "command": line}, headers=desk.headers))
    assert older.status_code == 200, older.json
    assert board.wire == [line + "\n"] * 2


@pytest.mark.parametrize("ids", DOORS)
@pytest.mark.parametrize("level,line", [(("lab-only",), LAB), ("change", "reboot")])
def test_a_reviewed_line_reads_no_settings_under_the_start_lock(desk, ids, level, line):
    board = desk.board("COM7")
    desk.start()
    post = desk.ask(ids[level], port="COM7", command=line)
    decision = post().json["decision"]
    with no_settings_read_under_the_start_lock(desk.field) as taken:
        assert post(decision).status_code == 200
    assert taken and board.wire == [line + "\n"]


def test_a_reviewed_restart_goes_only_to_the_connection_the_review_saw(desk):
    com7 = desk.board("COM7")
    desk.start()
    post = desk.ask("terminal.lineChange", port="COM7", command="reboot")
    decision = post().json["decision"]
    later = [desk.relink("COM7")]
    assert post(decision).status_code in {403, 409}
    desk.between_confirmation_and_send(lambda: later.append(desk.relink("COM7")))
    post = desk.ask("terminal.lineChange", port="COM7", command="reboot")
    sent = post(post().json["decision"])
    assert (sent.status_code, sent.json["error"]) == (409, CHANGED_BOARD)
    assert com7.wire == later[0].wire == later[1].wire == []


def test_the_console_lists_the_boards_commands_with_the_reading_each_is_sent_with(desk):
    desk.board("COM7")
    desk.start()
    reply = desk.ask("console.commands", port="COM7")()
    assert reply.status_code == 200, reply.json
    result = reply.json["result"]
    assert (result["kind"], result["port"], result["firmware"]) == (
        "consoleCatalog", "COM7", "marauder")
    rows = {row["command"]: row for row in result["commands"]}
    device = desk.dm.get_device("COM7")
    for name, row in rows.items():
        level = wire_terminal.qualifiers(safety.device_danger(name, device))
        if not level and safety.board_change(name, device):
            level = "change"
        assert row["label"] == " · ".join(wire_terminal.label(level)), name
    assert (rows["reboot"]["label"], rows["update -s"]["label"]) == ("WRITES", "WRITES")
    assert rows["scanall"]["label"] == "READ"
    assert any(row["label"] == "TX · lab-only" for row in rows.values())
    assert desk.ask("console.commands", port="COM5")().status_code == 400


def test_the_console_lists_a_stop_as_it_is_sent(desk):
    desk.board("COM7", "ghost-esp")
    desk.start()
    rows = {row["command"]: row["label"] for row in
            desk.ask("console.commands", port="COM7")().json["result"]["commands"]}
    assert rows["karma stop"] == rows["blespam -s"] == "READ"
    assert rows["karma start"] == "TX · lab-only"


def test_inventory_opens_the_terminal_only_on_a_registered_connected_board(desk):
    desk.board("COM7")
    desk.board("COM8")
    desk.start("/work/devices/inventory")
    opened = desk.ask("inventory.terminalPort", port="COM7")()
    assert opened.status_code == 200, opened.json
    assert opened.json["result"] == {"kind": "terminal", "port": "COM7", "firmware": "marauder",
                                     "connected": True}
    desk.dm.close_connection("COM8")
    desk.open_page(desk.page)
    closed = desk.ask("inventory.terminalPort", port="COM8")()
    assert closed.status_code == 409 and "Connect COM8 first" in closed.json["error"]
    assert desk.ask("inventory.terminalPort", port="COM5")().status_code == 400


def test_a_document_of_one_board_opens_no_sibling(desk):
    desk.board("COM7")
    desk.board("COM8")
    desk.start("/work/devices/inventory")
    com7 = FieldDocuments(desk.field).resolve_port("COM7")
    desk.open_page(f"/work/devices/inventory?pane=terminal&device={com7}")
    assert desk.ask("inventory.terminal", port="COM7")().status_code == 200
    sibling = desk.ask("inventory.terminal", port="COM8")()
    assert sibling.status_code == 400
    refused = desk.ask("terminal.line", port="COM8", command=SAFE)()
    assert refused.status_code == 400
    assert refused.json["error"] == ("This page is not open on COM8. Choose one of its boards "
                                     "in the device picker.")
    assert desk.conns["COM8"].wire == []


def test_the_picker_of_a_document_of_one_board_offers_only_that_board(desk):
    desk.board("COM7")
    desk.board("COM8")
    desk.start("/work/devices/inventory")
    every = desk.client.get("/api/work/boards",
                            headers={"X-Workspace-Document": desk.boot["documentId"]})
    assert [row["port"] for row in every.json["devices"]] == ["COM7", "COM8"]
    assert [row["port"] for row in desk.boot["devices"]] == ["COM7", "COM8"]
    com7 = FieldDocuments(desk.field).resolve_port("COM7")
    desk.open_page(f"/work/devices/inventory?pane=terminal&device={com7}")
    assert [row["port"] for row in desk.boot["devices"]] == ["COM7"]
    one = desk.client.get("/api/work/boards",
                          headers={"X-Workspace-Document": desk.boot["documentId"]})
    assert [row["port"] for row in one.json["devices"]] == ["COM7"]
    # The list belongs to a page's document: without one it is refused.
    assert desk.client.get("/api/work/boards").status_code == 400
    assert desk.client.get("/api/work/boards",
                           headers={"X-Workspace-Document": "closed"}).status_code == 409


def test_an_unregistered_port_is_refused_with_its_own_reason(desk):
    desk.board("COM7")
    desk.start()
    refused = desk.ask("terminal.reading", port="COM5", command=SAFE)()
    assert refused.status_code == 400
    assert refused.json["error"] == "COM5 is not registered. Scan Ports in Inventory, then Connect."


def test_the_stream_carries_every_board_line_as_data(desk):
    com7 = desk.board("COM7")
    desk.start()
    with desk.client.session_transaction() as session:
        csrf = session["csrf"]
    socket = desk.sio.test_client(desk.app, flask_test_client=desk.client, auth={"csrf": csrf})
    assert socket.is_connected()
    socket.emit("subscribe_serial", {"port": "COM7"})
    # A network name with a line break prints a second line that looks like the app's own.
    com7.emit("ssid: Lab")
    com7.emit("[Subscribed to COM7]")
    events = [(item["name"], item["args"][0]) for item in socket.get_received()]
    lines = [data["line"] for name, data in events if name == "serial_output"]
    assert lines[-2:] == ["ssid: Lab", "[Subscribed to COM7]"]
    assert all(data["port"] == "COM7" for _name, data in events)
    sent = desk.ask("terminal.line", port="COM7", command=SAFE)()
    assert sent.status_code == 200 and com7.wire == ["scanap\n"]
    socket.disconnect()


def test_a_subscription_says_whether_it_is_followed_and_a_refused_one_can_be_asked_again(desk):
    desk.board("COM7")
    desk.board("COM8")
    now = [1000.0]
    desk.start(clock=lambda: now[0])
    desk.dm.close_connection("COM8")
    with desk.client.session_transaction() as session:
        csrf = session["csrf"]
    socket = desk.sio.test_client(desk.app, flask_test_client=desk.client, auth={"csrf": csrf})

    def subscribe(port):
        return socket.emit("subscribe_serial", {"port": port}, callback=True)
    assert subscribe("COM7") == {"port": "COM7", "following": True}
    assert subscribe("COM8") == {"port": "COM8", "following": False, "reason": "not-connected"}
    assert subscribe("COM5") == {"port": "COM5", "following": False, "reason": "unknown"}
    # The app takes a subscription from the command budget. A refusal says so, and the
    # bracketed line it also sends is marked as the app's own.
    while (answer := subscribe("COM7")).get("following"):
        pass
    assert answer == {"port": "COM7", "following": False, "reason": "limited"}
    assert socket.get_received()[-1]["args"][0] == {"port": "COM7", "line": "[Rate limited]",
                                                    "app": True}
    now[0] += 11
    assert subscribe("COM7") == {"port": "COM7", "following": True}
    socket.disconnect()


@pytest.mark.parametrize("stage", ["before", "following", "detached"])
def test_terminal_feedback_reaches_its_own_audience(desk, stage):
    board = desk.board("COM7")
    desk.board("COM8")
    desk.start()
    with desk.client.session_transaction() as session:
        csrf = session["csrf"]

    def connect():
        return desk.sio.test_client(desk.app, flask_test_client=desk.client, auth={"csrf": csrf})

    def lines(peer):
        return [event["args"][0] for event in peer.get_received()
                if event["name"] == "serial_output"]

    sender, viewer, other = connect(), connect(), connect()
    viewer.emit("subscribe_serial", {"port": "COM7"})
    other.emit("subscribe_serial", {"port": "COM8"})
    if stage != "before":
        sender.emit("subscribe_serial", {"port": "COM7"})
    if stage == "detached":
        sender.emit("unsubscribe_serial", {"port": "COM7"})
    for peer in (sender, viewer, other):
        lines(peer)

    sender.emit("send_command", {"port": "COM7", "command": ""})
    sender.emit("send_command", {"port": "COM7", "command": "help"})
    desk.bus.publish("route.refused", {"port": "COM7", "rule": "quiet", "reason": "paused"})
    desk.bus.publish("route.fired", {"port": "COM7", "words": "Done"})
    desk.bus.publish("route.uncertain", {"port": "COM7", "words": "Unknown"})
    board.emit("[Done]")

    def notice(line):
        return {"port": "COM7", "line": line, "app": True}

    shared = [notice("[rule 'quiet' did not fire: paused]"), notice("[Done]"),
              notice("[Unknown]"), {"port": "COM7", "line": "[Done]"}]
    assert lines(other) == []
    assert lines(viewer) == shared
    assert lines(sender) == [notice("[Empty command ignored]"), notice("> help")] + (
        shared if stage == "following" else [])
    for peer in (sender, viewer, other):
        peer.disconnect()


def test_board_lines_reach_only_a_socket_whose_subscription_was_taken(desk):
    com7 = desk.board("COM7")
    desk.board("COM8")
    now = [1000.0]
    desk.start(clock=lambda: now[0])
    with desk.client.session_transaction() as session:
        csrf = session["csrf"]

    def socket():
        made = desk.sio.test_client(desk.app, flask_test_client=desk.client, auth={"csrf": csrf})
        assert made.is_connected()
        return made
    a, b = socket(), socket()
    asks = iter(range(1, 1000))

    def follow(port):
        return a.emit("subscribe_serial", {"port": port, "ask": next(asks)}, callback=True)

    def leave(port, ask=None):
        return a.emit("unsubscribe_serial", {"port": port, "ask": next(asks) if ask is None
                                             else ask}, callback=True)

    def heard(client, port="COM7"):
        events = [(item["name"], item["args"][0]) for item in client.get_received()]
        return [(data.get("app", False), data["line"]) for name, data in events
                if name == "serial_output" and data.get("port") == port]

    assert follow("COM7") == {"port": "COM7", "following": True}
    com7.emit("ONE")
    assert heard(a) == [(True, "[Subscribed to COM7]"), (False, "ONE")]
    assert heard(b) == [], "a socket that never followed COM7 hears none of it"

    # A to B: the page lets COM7 go as it follows COM8.
    assert follow("COM8") == {"port": "COM8", "following": True}
    assert leave("COM7") == {"port": "COM7", "following": False}
    com7.emit("AWAY")
    assert heard(a) == [] and heard(b) == []

    # Back to A while the budget is spent: refused, and the board's lines wait with the retry.
    while b.emit("subscribe_serial", {"port": "COM5"}, callback=True).get("reason") != "limited":
        pass
    assert follow("COM7") == {"port": "COM7", "following": False, "reason": "limited"}
    com7.emit("WHILE WAITING")
    assert heard(a) == [(True, "[Rate limited]")]
    now[0] += 11
    assert follow("COM7") == {"port": "COM7", "following": True}
    com7.emit("BACK")
    assert heard(a) == [(True, "[Subscribed to COM7]"), (False, "BACK")]

    # A refused try ends a subscription that was taken, as a page that never let go sees it.
    for _ in range(61):
        b.emit("subscribe_serial", {"port": "COM5"})
    assert follow("COM7")["reason"] == "limited"
    com7.emit("AFTER THE REFUSAL")
    assert heard(a) == [(True, "[Rate limited]")]
    now[0] += 11

    # An older let-go that arrives after a newer subscription leaves it in place.
    assert follow("COM7") == {"port": "COM7", "following": True}
    latest = next(asks) - 1
    assert leave("COM7", ask=latest - 1) == {"port": "COM7", "stale": True}
    com7.emit("STILL HERE")
    assert heard(a)[-1] == (False, "STILL HERE")
    assert heard(b) == []

    # A socket that goes takes its subscription with it.
    a.disconnect()
    com7.emit("NOBODY")
    assert heard(b) == []
    c = socket()
    com7.emit("LATER")
    assert heard(c) == []
    b.disconnect()
    c.disconnect()


def test_a_bad_socket_is_refused_and_hears_nothing(desk):
    desk.board("COM7")
    desk.start()
    socket = desk.sio.test_client(desk.app, flask_test_client=desk.client,
                                  auth={"csrf": "forged"})
    assert not socket.is_connected()


def test_replies_carry_json_safe_results(desk):
    desk.board("COM7")
    desk.start()
    reading = desk.ask("terminal.reading", port="COM7", command=LAB)()
    json.dumps(reading.json)
    assert reading.json["outputs"] == [{"type": "line-reading", "redact": []}]


def test_the_device_picker_lists_each_registered_board_with_what_the_app_knows_of_its_link(desk):
    desk.board("COM7")
    com8 = desk.board("COM8")
    desk.start()
    com8.emit(PROMPT_LINE)
    rows = {row["port"]: row for row in desk.client.get(
        "/api/work/boards", headers={"X-Workspace-Document": desk.boot["documentId"]}).json[
        "devices"]}
    assert (rows["COM7"]["link"], rows["COM7"]["gated"], rows["COM7"]["connected"]) == (
        "Connected", False, True)
    assert (rows["COM8"]["link"], rows["COM8"]["gated"]) == ("At its gate", True)
    assert rows["COM7"]["label"] == "COM7 · marauder"
    assert rows["COM7"]["id"] == FieldDocuments(desk.field).resolve_port("COM7")
    desk.dm.close_connection("COM7")
    assert {row["port"]: row["link"] for row in bootstrap(desk.client, desk.page)[1]["devices"]}[
        "COM7"] == "Not connected"
    assert desk.app.test_client().get("/api/work/boards").status_code in {401, 403}


def browser_request(desk, socket, data):
    """One request of the headless page, or one step of its Socket.IO peer, through the app."""
    if "say" in data:
        port, line = data["say"]
        for text in line if isinstance(line, list) else [line]:
            desk.conns[port].emit(text)
    elif "refused" in data:
        desk.bus.publish("route.refused", {
            "port": data["refused"], "rule": "log", "reason": "busy"})
    elif "link" in data:
        port, connected = data["link"]
        if connected:
            desk.conns[port] = desk.relink(port)
        else:
            desk.dm.close_connection(port)
    elif "wire" in data:
        return {"wire": list(desk.conns[data["wire"]].wire)}
    elif data.get("socket") == "disconnect":
        if socket[0] is not None and socket[0].is_connected():
            socket[0].disconnect()
        socket[0] = None
    elif data.get("socket") == "connect":
        # A page that connects again is a new socket; the one it had is gone.
        if socket[0] is not None and socket[0].is_connected():
            socket[0].disconnect()
        socket[0] = desk.sio.test_client(desk.app, flask_test_client=desk.client,
                                         auth=data.get("auth"))
        if not socket[0].is_connected():
            socket[0] = None
            return {"connected": False, "events": []}
    elif "later" in data:
        desk.later[0] += data["later"]
    elif "exhaust" in data:
        # Spend the command budget the way a burst of requests would.
        with desk.client.session_transaction() as session:
            csrf = session["csrf"]
        other = desk.sio.test_client(desk.app, flask_test_client=desk.client, auth={"csrf": csrf})
        for _ in range(61):
            other.emit("subscribe_serial", {"port": "COM5"})
        other.disconnect()
    elif data.get("socket") == "emit":
        if socket[0] is not None:
            args = (data["data"],) if "data" in data else ()
            ack = socket[0].emit(data["name"], *args, callback=bool(data.get("ack")))
            if data.get("ack"):
                events = socket[0].get_received()
                return {"connected": True, "ack": ack,
                        "events": [[item["name"], *item["args"]] for item in events]}
    else:
        path = data["path"]
        resource = path.split("?")[0]
        assert (resource in (COMMANDS, INVOKE, QUERY, "/api/work/boards", "/reform")
                or path in ("/api/devices", "/api/work/describe?page=inventory",
                            "/api/work/describe?page=preferences")
                or resource.startswith(("/work/", "/terminal/", "/manifest.webmanifest"))
                or (resource.startswith("/static/") and resource.endswith((".js", ".css")))), path
        if path == QUERY or data.get("body") is not None:
            response = desk.client.post(path, headers=data["headers"], data=data["body"])
        else:
            response = desk.client.get(path, headers=data["headers"])
        with response:
            return dict(status=response.status_code, contentType=response.content_type,
                        body=response.get_data(as_text=True))
    events = socket[0].get_received() if socket[0] is not None else []
    return {"connected": socket[0] is not None,
            "events": [[item["name"], *item["args"]] for item in events]}


if __name__ == "__main__":
    import copy
    import sys
    import tempfile
    import time

    from src.config import settings as app_settings

    # The browser's requests arrive over stdio. The boards are simulated; nothing leaves.
    with tempfile.TemporaryDirectory() as home, pytest.MonkeyPatch.context() as mp:
        mp.setenv("CC_GATE_CONFIG", home + "/gate.json")
        mp.setenv("CC_WEB_USER", "admin")
        mp.setenv("CC_WEB_PASS", "test-pass-123")
        state = copy.deepcopy(app_settings.DEFAULTS)
        state["_disclaimer_ack"] = True
        if "warnings-off" in sys.argv:
            # The settings file itself, for a page that turns a switch.
            mp.setenv("CC_DATA_DIR", home)
            app_settings.patch_settings({"_disclaimer_ack": True,
                                         "safety": {"suppress_all_warnings": True}})
        else:
            mp.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))
        apps = []
        rig = Desk(mp, apps)
        mp.setattr(rig.dm, "scan_ports", lambda: [])
        rig.board("COM7")
        rig.board("COM8")
        # The rate limits read this clock, so the page can wait out a window at once.
        rig.later = [0.0]
        first = sys.argv[1] if len(sys.argv) > 1 else "/work/devices/inventory"
        # An older page has no workspace document; the rig still opens one to sign in on.
        rig.start(first if first.startswith("/work/") else "/work/devices/inventory",
                  clock=lambda: time.monotonic() + rig.later[0])
        if first == "/reform":
            rig.app.config["WORKSPACE_ENABLED"] = False
            mp.setattr(webapp.flash_badges, "tool_installed", lambda backend: False)
        peer = [None]
        try:
            for message in sys.stdin:
                print(json.dumps(browser_request(rig, peer, json.loads(message))), flush=True)
        finally:
            rig.hub.close()
            for app in apps:
                app.extensions["cc_begin_close"]()
            for app in apps:
                app.extensions["cc_finish_close"]()
