"""What a board can do to a target, listed and run from the workspace.

The routes go through the real app, a real hub and a real target pool, over the stand-in serial
port of the send gate's tests. A run goes through the core's run of one action, so every check is
made before anything is written, and each line goes to the connection the run began on.
"""
from __future__ import annotations

import copy
import types
from contextlib import contextmanager
from unittest.mock import patch

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import action_resolver, safety
from src.core.cross_comm_hub import CrossCommHub
from src.core.deadman_auth import GateWatch
from src.core.flash_engine import FlashEngine, _PortBusy, _Work
from src.core.macro_recorder import MacroRecorder
from src.models.action import ActionCategory, TargetAction
from src.models.device import Device
from src.models.target import Target, TargetType
from src.protocols import driver_type_for, marauder
from src.security import web_auth
from src.ui.web import app as webapp
from tests.marauder_answers import asked_words, printed_for
from tests.ports import identified
from tests.test_web_send_gate import HDR, PROMPT_LINE, Rig

BSSID = "AA:BB:CC:DD:EE:01"
DEAUTH = ["select -a 3", "attack -t deauth"]
PMKID = ["channel -s 6", "sniffpmkid"]
#: The question asked before an action on number 3, as it reaches the wire, and what is said
#: of the board's answer.
ASKED = "info -a 3\n"
ANSWERED = action_resolver.ANSWERED.format(port="COM7", index=3, found=BSSID.lower())


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def safety_settings(monkeypatch):
    """What the two Safety switches and the one-time notice say. Confirmations are asked for,
    nothing is suppressed and the notice is not acknowledged, unless a test says otherwise."""
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))

    def set_(confirm=True, suppress=False, acknowledged=False):
        state["safety"] = {**state["safety"], "confirm_dangerous": confirm,
                           "suppress_all_warnings": suppress}
        state["_disclaimer_ack"] = acknowledged
    set_()
    return set_


@pytest.fixture
def clock(monkeypatch):
    """The clock the app's limits on requests count by, put in place before a test makes the
    app. It stands still until the test moves it: ``clock[0] += seconds``."""
    now = [1000.0]
    monkeypatch.setattr(web_auth, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    return now


@contextmanager
def reported_flashing(engine, port):
    """A live serial claim excludes a flash. Simulate the busy report for a stale board list."""
    with pytest.raises(_PortBusy, match="Disconnect the serial connection first"):
        with engine._port_guard(port):
            pytest.fail("A flash claimed an open serial port")
    with patch.dict(engine._busy_ports, {port: _Work(port, "flash", "test", 0)}):
        assert engine.is_port_busy(port)
        yield


class Workspace(Rig):
    """The real hub checks busy ports with the flash engine. Fake boards answer immediately
    from their own lists using tests/marauder_answers.py. The preliminary question mustn't
    trigger the hooks for action lines."""

    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        # The engine asks the manager's port owner, as the app's two share the desktop's.
        self.engine = FlashEngine(arbiter=self.dm.port_arbiter)
        self.hub = None
        #: What a board's list holds, number to address, for the question.
        self.holds = {3: BSSID}
        monkeypatch.setattr(marauder, "NUMBER_CHECK_WAIT_S", 0)

    def open(self, port="COM7", firmware="marauder", reply=()):
        conn = super().open(port, firmware, reply)
        write = conn.write

        def answer_or_write(text):
            printed = printed_for(text, self.holds)
            if not printed:
                return write(text)
            conn.wire.append(text + conn.line_ending)
            for line in printed:
                conn.emit(line)
        conn.write = answer_or_write
        return conn

    def start(self, hub=True, **kwargs):
        self.app, self.sio = webapp.create_app(
            self.dm, self.engine, self.bus, self.pool, audit=self.audit, **kwargs)
        self._apps.append(self.app)
        if hub:
            self.hub = CrossCommHub(self.dm, self.bus, self.pool)
            for port, conn in self.conns.items():
                # The boards connected before the hub was, read as the hub reads every new one.
                # A stand-in has no byte path for the backend of a stream firmware.
                if driver_type_for(self.dm.get_device(port).firmware) != "stream":
                    self.hub._attach_ingestor(port, conn)
            self.app.config["cc_hub"] = self.hub
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["user"] = "admin"
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        return self.client

    def board(self, port="COM7", firmware="marauder"):
        """A board on *port*, connected and identified, as Identify leaves it."""
        conn = self.open(port, firmware)
        identified(self.dm, port)
        return conn

    def found(self, port="COM7", index=3, mac=BSSID) -> str:
        """The access point *mac* that the board on *port* found as number *index*. Gives its
        key."""
        seen = Target(mac=mac, target_type=TargetType.AP, ssid="Lab", channel=6,
                      device_source=port, extra={"index": index})
        self.pool.add(seen)
        return seen.key

    def actions(self, key):
        return self.client.get("/api/targets/actions", query_string={"target": key})

    def run(self, body, word="confirm"):
        """Run an action as a page does: the request goes once, and when the app asks, once
        more with the person's yes (*word*) to the words it asked with."""
        first = self.post("/api/targets/action", body)
        if first.status_code != 403 or not first.get_json().get("needs_confirm"):
            return first
        return self.post("/api/targets/action", {**body, word: True})


@pytest.fixture
def ws(monkeypatch, safety_settings):
    apps: list = []
    workspace = Workspace(monkeypatch, apps)
    yield workspace
    if workspace.hub is not None:
        workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def _action(board, name):
    return next(action for action in board["actions"] if action["name"] == name)


def with_table(monkeypatch, *actions: TargetAction, kind=TargetType.AP) -> None:
    """Every board offers *actions* for a target of *kind*, and nothing else."""
    table = types.SimpleNamespace(TARGET_ACTIONS={kind: list(actions)})
    monkeypatch.setattr(action_resolver, "get_protocol_module", lambda name: table)


def test_a_network_lists_what_the_board_that_found_it_can_do(ws):
    ws.board()
    ws.start()
    key = ws.found()

    answer = ws.actions(key)

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["target"], body["none"]) == (key, "")
    [board] = body["boards"]
    assert (board["port"], board["firmware"]) == ("COM7", "marauder")
    deauth = _action(board, "Deauth AP")
    assert (deauth["category"], deauth["lines"], deauth["danger"]) == ("attack", DEAUTH, "lab-only")
    assert deauth["label"] == asked_words("select -a 3 ; attack -t deauth")
    assert (deauth["uses_index"], deauth["needs_argument"]) == (True, False)
    assert deauth["description"].startswith("Disconnect all clients from this AP.")
    pmkid = _action(board, "Sniff PMKID")
    assert (pmkid["category"], pmkid["lines"], pmkid["danger"], pmkid["label"]) == (
        "capture", PMKID, "", "")
    assert pmkid["uses_index"] is False


def test_the_list_is_given_only_to_a_session_that_signed_in(ws):
    ws.board()
    ws.start()
    key = ws.found()
    stranger = ws.app.test_client()

    assert stranger.get("/api/targets/actions", query_string={"target": key}).status_code == 401


def test_a_window_with_no_device_layer_says_so(ws):
    ws.board()
    ws.start(hub=False)

    answer = ws.actions(ws.found())

    assert answer.status_code == 503
    assert answer.get_json() == {"error": "The device layer is not running in this window."}


def test_a_device_layer_whose_actions_did_not_load_says_so(ws):
    ws.board()
    ws.start()
    ws.hub.action_resolver = None

    answer = ws.actions(ws.found())

    assert answer.status_code == 503
    assert answer.get_json() == {
        "error": "Target actions could not be loaded in this run. The log says why."}


def test_a_target_no_longer_in_the_list_is_said_to_be_gone(ws):
    ws.board()
    ws.start()

    answer = ws.actions("ap:" + BSSID)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "That target is no longer in the list. Scan again."}


@pytest.mark.parametrize("key, said", [
    ("", "target is required"),
    ("ap:" + "A" * 298, "target is longer than 300 characters"),
], ids=["missing", "one too long"])
def test_a_key_that_is_missing_or_too_long_is_refused(ws, key, said):
    ws.board()
    ws.start()

    answer = ws.actions(key)

    assert answer.status_code == 400
    assert answer.get_json() == {"error": said}


def test_a_key_of_the_longest_length_taken_is_looked_for(ws):
    ws.board()
    ws.start()

    assert ws.actions("ap:" + "A" * 297).status_code == 404


def test_with_no_board_connected_the_list_says_so(ws):
    ws.start()

    body = ws.actions(ws.found()).get_json()

    assert body == {"target": "ap:" + BSSID, "boards": [], "none": "No board is connected."}


def test_with_no_board_that_has_an_action_for_it_the_list_says_so(ws):
    ws.board(firmware="meshtastic")
    ws.start()

    body = ws.actions(ws.found()).get_json()

    assert body["boards"] == []
    assert body["none"] == "No connected board has an action for this kind of target."


def test_an_illegal_action_is_listed_and_asked_about_in_the_words_for_it(ws, monkeypatch):
    with_table(monkeypatch, TargetAction("Start", "START", "Start the board's run",
                                         ActionCategory.UTILITY))
    conn = ws.board("COM9", firmware="bluestress")
    ws.start()
    key = ws.found()
    words = safety.lab_only_warning_text("START", "illegal-tx")
    assert words.startswith("ILLEGAL TRANSMISSION WARNING")

    [board] = ws.actions(key).get_json()["boards"]
    asked = ws.post("/api/targets/action",
                    {"target": key, "port": "COM9", "action": "Start", "lines": ["START"]})

    assert (board["actions"][0]["danger"], board["actions"][0]["label"]) == ("illegal-tx", words)
    assert asked.status_code == 403
    assert (asked.get_json()["danger"], asked.get_json()["label"]) == ("illegal-tx", words)
    assert conn.wire == []


def test_an_action_that_needs_an_argument_is_listed_as_needing_one(ws, monkeypatch):
    with_table(monkeypatch, TargetAction("Emulate", "rfid emulate", "Prints its usage",
                                         ActionCategory.ATTACK, needs_argument=True))
    ws.board()
    ws.start()

    [board] = ws.actions(ws.found()).get_json()["boards"]

    assert board["actions"][0]["needs_argument"] is True


def test_a_device_asked_for_in_another_spelling_is_named_as_the_list_holds_it(ws, monkeypatch):
    with_table(monkeypatch, TargetAction("Track", "track {mac}", "Follow this device",
                                         ActionCategory.MONITOR), kind=TargetType.BLE)
    conn = ws.board()
    ws.start()
    ws.pool.add(Target(mac="AA:BB:CC:DD:EE:02", target_type=TargetType.BLE, device_source="COM7"))
    asked = "ble:AA:BB:CC:DD:EE:02"

    listed = ws.actions(asked).get_json()
    ran = ws.post("/api/targets/action", {"target": asked, "port": "COM7", "action": "Track",
                                          "lines": ["track aa:bb:cc:dd:ee:02"]})

    assert listed["target"] == "ble:aa:bb:cc:dd:ee:02"
    assert ran.status_code == 200
    assert conn.wire == ["track aa:bb:cc:dd:ee:02\n"]
    [record] = records(ws)
    assert record["target"] == "ble:aa:bb:cc:dd:ee:02"


def test_only_the_board_that_found_a_network_offers_its_numbered_actions(ws):
    ws.board("COM7")
    ws.board("COM8")
    ws.start()

    boards = {board["port"]: board for board in ws.actions(ws.found("COM7")).get_json()["boards"]}

    assert "Deauth AP" in {action["name"] for action in boards["COM7"]["actions"]}
    assert "Deauth AP" not in {action["name"] for action in boards["COM8"]["actions"]}
    assert "Sniff PMKID" in {action["name"] for action in boards["COM8"]["actions"]}


def run_body(key, **changed):
    """What the page sends to run Deauth AP on COM7 with the lines it was shown."""
    return {"target": key, "port": "COM7", "action": "Deauth AP", "lines": DEAUTH, **changed}


def test_a_dangerous_action_asks_first_and_sends_nothing(ws):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", run_body(ws.found()))

    assert answer.status_code == 403
    body = answer.get_json()
    assert (body["needs_confirm"], body["danger"]) == (True, "lab-only")
    assert body["error"] == "This action transmits. Confirm authorized use to run it."
    assert body["label"] == asked_words("select -a 3 ; attack -t deauth")
    assert conn.wire == []


@pytest.mark.parametrize("said", ["true", 1, "yes"])
def test_only_a_literal_true_confirms_a_run(ws, said):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", run_body(ws.found(), confirm=said, consent=said))

    assert answer.status_code == 403
    assert conn.wire == []


@pytest.mark.parametrize("ports", [None, ["COM7"]])
def test_a_run_whose_body_arrives_during_a_stop_is_not_sent(ws, ports):
    from tests.test_stop_before_the_body import Sender

    conn = ws.board()
    ws.start()
    body = run_body(ws.found(), confirm=True)
    asked = ws.post("/api/targets/action", run_body(body["target"]))
    assert asked.status_code == 403
    send = Sender(ws.app, ws.client)

    def stop():
        send.answers.append(send.other.post(
            "/api/broadcast/intent", headers=send.headers,
            json={"verb": "stop_all", **({"ports": ports} if ports else {})}))
    send._stop_all = stop
    answer = send("/api/targets/action", body, stopped=True)

    assert send.answers[0].status_code == 200
    said = (safety.STOPPED_BOARD.format("COM7", "command") if ports
            else safety.STOPPED_FIRST.format("command"))
    assert (answer.status_code, answer.get_json()["error"]) == (400, said)
    assert conn.wire == ["stopscan\n"]


@pytest.mark.parametrize("ports", [None, ["COM7"]])
def test_a_stop_asked_for_while_the_board_is_asked_its_number_keeps_the_action_back(
        ws, monkeypatch, ports):
    conn = ws.board()
    ws.start()
    # The stop has taken its place and its own line has not gone to the board yet.
    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(
        sleep=lambda _seconds: ws.dm.stop_order.ask(ports)))

    answer = ws.run(run_body(ws.found()))

    assert conn.wire == [ASKED]
    said = (safety.STOPPED_BOARD.format("COM7", "command") if ports
            else safety.STOPPED_FIRST.format("command"))
    assert answer.status_code == 400
    assert said in answer.get_json()["error"]


@pytest.mark.parametrize("word", ["confirm", "consent"])
def test_a_confirmed_run_writes_every_line_with_the_firmware_s_terminator(ws, word):
    conn = ws.board()
    ws.start()
    ran = []
    ws.bus.subscribe("action.executed", lambda _topic, payload: ran.append(payload))

    answer = ws.run(run_body(ws.found()), word)

    assert answer.status_code == 200
    assert answer.get_json() == {"status": "sent", "port": "COM7", "action": "Deauth AP",
                                 "lines": DEAUTH, "note": ANSWERED}
    assert conn.wire == [ASKED, "select -a 3\n", "attack -t deauth\n"]
    assert [(event["action"], event["port"], event["status"]) for event in ran] == [
        ("Deauth AP", "COM7", "sent")]


def test_a_safe_action_is_run_without_asking(ws):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action",
                     run_body(ws.found(), action="Sniff PMKID", lines=PMKID))

    assert answer.status_code == 200
    assert conn.wire == ["channel -s 6\n", "sniffpmkid\n"]


@pytest.mark.parametrize("confirm, suppress, acknowledged, asked", [
    (True, False, False, True),
    (True, False, True, True),
    (True, True, False, True),
    (True, True, True, False),
    (False, False, False, False),
    (False, False, True, False),
    (False, True, False, False),
    (False, True, True, False),
], ids=lambda value: {True: "on", False: "off"}.get(value, value))
def test_the_safety_settings_and_the_notice_decide_for_a_run_as_for_a_typed_command(
        ws, safety_settings, confirm, suppress, acknowledged, asked):
    # Suppressing every warning takes effect only once the one-time notice is acknowledged.
    conn = ws.board()
    ws.start()
    key = ws.found()
    safety_settings(confirm=confirm, suppress=suppress, acknowledged=acknowledged)

    run = ws.post("/api/targets/action", run_body(key))
    typed = ws.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})

    assert (run.status_code, typed.status_code) == ((403, 403) if asked else (200, 200))
    assert conn.wire == ([] if asked else
                         [ASKED, "select -a 3\n", "attack -t deauth\n", "attack -t deauth\n"])


def test_lines_that_changed_since_the_list_was_made_are_not_sent(ws):
    conn = ws.board()
    ws.start()
    key = ws.found(index=3)
    ws.found(index=5)  # The board scanned again and gave the network another number.

    answer = ws.post("/api/targets/action", run_body(key, confirm=True))

    assert answer.status_code == 409
    body = answer.get_json()
    assert body["sent"] == 0 and "changed since the list was made" in body["error"]
    assert conn.wire == []


def test_an_action_the_board_does_not_offer_is_not_found(ws):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", run_body(ws.found(), action="Karma Clone",
                                                     confirm=True))

    assert answer.status_code == 404
    assert answer.get_json() == {
        "error": "That board offers no action of that name for this target now. "
                 "Nothing was sent.", "sent": 0}
    assert conn.wire == []


def test_a_port_busy_with_a_flash_is_not_written_to(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()

    with reported_flashing(ws.engine, "COM7"):
        answer = ws.post("/api/targets/action", run_body(key, confirm=True))

    assert answer.status_code == 409
    assert answer.get_json() == {"error": "COM7 is busy with a flash. Nothing was sent.",
                                 "sent": 0}
    assert conn.wire == []


def test_a_port_running_another_action_is_not_written_to(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        answer = ws.run(run_body(key))

    assert answer.status_code == 409
    assert answer.get_json() == {"error": "COM7 is running another action. Nothing was sent.",
                                 "sent": 0}
    assert conn.wire == []


def test_a_board_at_its_dead_man_s_switch_prompt_gets_nothing(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()
    conn.emit(PROMPT_LINE)

    answer = ws.run(run_body(key))

    assert answer.status_code == 409
    body = answer.get_json()
    assert body["gated"] is True and "Dead Man's Switch" in body["error"]
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert conn.wire == []


def test_a_board_that_answers_the_first_line_with_its_prompt_gets_no_more(ws, monkeypatch):
    # A board the app has not identified is given time to answer each line before the next.
    # This one answers at once, so the wait ends on what it said and not on a clock.
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: watch.gated)
    conn = ws.open(reply=(PROMPT_LINE,))
    ws.start()

    answer = ws.run(run_body(ws.found()))

    assert answer.status_code == 502
    body = answer.get_json()
    assert (body["status"], body["written"], body["of"]) == ("partly", 1, 2)
    assert "gated" not in body and "Dead Man's Switch" in body["error"]
    assert conn.wire == [ASKED, "select -a 3\n"]
    *asked, record = records(ws)
    assert [question["command"] for question in asked] == ["info -a 3"]
    assert (record["command"], record["offensive"]) == ("select -a 3", False)


def test_a_board_whose_link_went_down_is_refused_in_words(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()
    conn.is_connected = False

    answer = ws.run(run_body(key))

    assert answer.status_code == 400
    assert answer.get_json() == {"error": "COM7 has no live connection. Nothing was sent."}
    assert conn.wire == []


def swap_after_first_line(ws, conn):
    """While its first line is written, the board on *conn*'s port is unplugged and another
    one connected in its place. Gives a dict that will hold the other one."""
    original = conn.write
    replacement = {}

    def write(text):
        original(text)
        if asked(text):
            return
        conn.write = original
        ws.dm.close_connection(conn.port)
        replacement["conn"] = ws.dm.open_connection(conn.port, owner="web")
    conn.write = write
    return replacement


def test_a_run_cut_off_after_its_first_line_says_how_many_went(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()
    replacement = swap_after_first_line(ws, conn)

    answer = ws.run(run_body(key))

    assert answer.status_code == 502
    assert answer.get_json() == {
        "status": "partly", "written": 1, "of": 2,
        "error": "1 of 2 commands went to COM7. The next was not sent: COM7 is not the "
                 "connection this was started on. The rest were not sent."}
    assert conn.wire == [ASKED, "select -a 3\n"]
    assert replacement["conn"].wire == []


def fail_after_first_line(conn, failure):
    """The port takes the first line and fails the write of the next with *failure*."""
    original = conn.write

    def write(text):
        if not asked(text) and [line for line in conn.wire if not asked(line)]:
            raise failure
        original(text)
    conn.write = write


def asked(text):
    """Whether *text* is the question the app asks before an action by number."""
    return text.startswith("info -a ")


def test_a_line_that_may_have_reached_the_board_is_said_to_be_unknown(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()
    fail_after_first_line(conn, OSError("The port went away"))

    answer = ws.run(run_body(key))

    assert answer.status_code == 502
    assert answer.get_json() == {
        "status": "unknown", "written": 1, "of": 2,
        "error": "The app cannot tell whether command 2 of 2 reached COM7: The port went "
                 "away. Nothing after it was sent."}
    assert conn.wire == [ASKED, "select -a 3\n"], "it is not tried again"


def test_a_run_needs_the_page_s_token(ws):
    conn = ws.board()
    ws.start()

    answer = ws.client.post("/api/targets/action", json=run_body(ws.found(), confirm=True))

    assert answer.status_code == 403
    assert conn.wire == []


def test_a_run_is_given_only_to_a_session_that_signed_in(ws):
    conn = ws.board()
    ws.start()

    answer = ws.app.test_client().post("/api/targets/action", headers=HDR,
                                       json=run_body(ws.found(), confirm=True))

    assert answer.status_code == 401
    assert conn.wire == []


#: How many requests a session may make to send something in a window, and the window.
LIMIT, WINDOW = 60, 10.0


def test_a_run_draws_on_the_same_limit_as_a_typed_command(ws, clock):
    conn = ws.board()
    ws.start()
    key = ws.found()
    for _ in range(LIMIT - 1):
        assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    last = ws.post("/api/targets/action", run_body(key, action="Sniff PMKID", lines=PMKID))
    assert last.status_code == 200
    sent = list(conn.wire)

    over = ws.run(run_body(key))

    assert (over.status_code, over.get_json()) == (429, {"error": "rate limited"})
    assert conn.wire == sent
    assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 429

    clock[0] += WINDOW

    assert ws.run(run_body(key)).status_code == 200
    assert conn.wire == [*sent, ASKED, "select -a 3\n", "attack -t deauth\n"]


def test_a_run_refused_for_its_fields_still_counts_against_the_limit(ws, clock):
    conn = ws.board()
    ws.start()
    key = ws.found()
    for _ in range(LIMIT):
        assert ws.post("/api/targets/action", run_body(key, lines="scanap")).status_code == 400

    assert ws.post("/api/targets/action", run_body(key, confirm=True)).status_code == 429
    assert conn.wire == []


def test_a_person_s_run_goes_to_a_board_the_app_has_not_identified(ws, monkeypatch):
    # The app writes on its own only to a board it identified. A run is the person's.
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: False)
    conn = ws.open()
    ws.start()

    answer = ws.post("/api/targets/action",
                     run_body(ws.found(), action="Sniff PMKID", lines=PMKID))

    assert answer.status_code == 200
    assert conn.wire == ["channel -s 6\n", "sniffpmkid\n"]


NOT_A_LIST = "lines must be a list of the commands that were shown"


@pytest.mark.parametrize("changed, said", [
    ({"target": None}, "target is required"),
    ({"target": 7}, "target is required"),
    ({"target": "ap:" + "A" * 298}, "target is longer than 300 characters"),
    ({"port": ""}, "port is required"),
    ({"port": 7}, "port is required"),
    ({"action": None}, "action is required"),
    ({"action": ["Deauth AP"]}, "action is required"),
    ({"lines": "select -a 3 ; attack -t deauth"}, NOT_A_LIST),
    ({"lines": ["select -a 3", 7]}, NOT_A_LIST),
    ({"lines": ["scanap"] * 9}, "lines has more than 8 commands"),
    ({"lines": ["x" * 257]}, "lines has a command longer than 256 characters"),
], ids=["no target", "a number for a target", "a key one too long", "no port",
        "a number for a port", "no action", "a list for an action", "text for the lines",
        "a number among the lines", "nine lines", "a line one too long"])
def test_a_field_missing_or_of_the_wrong_kind_is_named(ws, changed, said):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", run_body(ws.found(), confirm=True, **changed))

    assert answer.status_code == 400
    assert answer.get_json() == {"error": said}
    assert conn.wire == []


@pytest.mark.parametrize("lines", [["scanap"] * 8, ["x" * 256]],
                         ids=["eight lines", "the longest line"])
def test_lines_up_to_the_limits_are_held_against_the_action(ws, lines):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", run_body(ws.found(), confirm=True, lines=lines))

    assert answer.status_code == 409
    assert conn.wire == []


def test_a_port_the_app_does_not_know_is_refused_as_a_command_to_it_is(ws, monkeypatch):
    # The ports this computer lists are stood in for: COM98 is plugged in, nothing is on COM99.
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: [Device(port="COM98")])
    conn = ws.board()
    ws.start()
    key = ws.found()

    unknown = ws.post("/api/targets/action", run_body(key, port="COM99", confirm=True))
    listed = ws.post("/api/targets/action", run_body(key, port="COM98", confirm=True))

    assert (unknown.status_code, unknown.get_json()) == (
        400, {"error": "Unknown/unregistered port: COM99"})
    assert (listed.status_code, listed.get_json()["sent"]) == (404, 0), (
        "a port that is plugged in is known, and no board on it offers the action")
    assert conn.wire == []


def test_a_run_in_a_window_with_no_device_layer_says_so(ws):
    conn = ws.board()
    ws.start(hub=False)

    answer = ws.post("/api/targets/action", run_body(ws.found(), confirm=True))

    assert answer.status_code == 503
    assert answer.get_json() == {"error": "The device layer is not running in this window."}
    assert conn.wire == []


def test_a_run_whose_actions_did_not_load_says_so(ws):
    conn = ws.board()
    ws.start()
    ws.hub.action_resolver = None

    answer = ws.post("/api/targets/action", run_body(ws.found(), confirm=True))

    assert answer.status_code == 503
    assert conn.wire == []


def test_a_run_on_a_target_no_longer_in_the_list_sends_nothing(ws):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/targets/action", run_body("ap:" + BSSID, confirm=True))

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "That target is no longer in the list. Scan again."}
    assert conn.wire == []


def two_boards(ws):
    """Two Marauder boards, on COM7 and COM8, and the network COM7 found. Gives the two boards
    and the network's key."""
    boards = ws.board("COM7"), ws.board("COM8")
    ws.start()
    return boards, ws.found("COM7")


def test_a_run_goes_to_the_board_it_names_and_to_no_other(ws):
    (com7, com8), key = two_boards(ws)

    on_com8 = ws.post("/api/targets/action",
                      run_body(key, port="COM8", action="Sniff PMKID", lines=PMKID))

    assert (on_com8.status_code, on_com8.get_json()["port"]) == (200, "COM8")
    assert (com7.wire, com8.wire) == ([], ["channel -s 6\n", "sniffpmkid\n"])

    on_com7 = ws.run(run_body(key))

    assert (on_com7.status_code, on_com7.get_json()["port"]) == (200, "COM7")
    assert com7.wire == [ASKED, "select -a 3\n", "attack -t deauth\n"]
    assert com8.wire == ["channel -s 6\n", "sniffpmkid\n"]
    assert [(record["port"], record["name"]) for record in records(ws)] == [
        ("COM8", "Sniff PMKID"), *[("COM7", "Deauth AP")] * 2]


def test_a_run_cut_off_on_the_board_it_names_leaves_the_other_alone(ws):
    (com7, com8), key = two_boards(ws)
    replacement = swap_after_first_line(ws, com8)

    answer = ws.post("/api/targets/action",
                     run_body(key, port="COM8", action="Sniff PMKID", lines=PMKID))

    assert answer.status_code == 502
    assert (answer.get_json()["written"], answer.get_json()["of"]) == (1, 2)
    assert "went to COM8" in answer.get_json()["error"]
    assert (com7.wire, com8.wire, replacement["conn"].wire) == ([], ["channel -s 6\n"], [])
    [record] = records(ws)
    assert (record["port"], record["written"]) == ("COM8", 1)


def test_a_board_at_its_prompt_stops_only_the_runs_that_name_it(ws):
    (com7, com8), key = two_boards(ws)
    com8.emit(PROMPT_LINE)

    refused = ws.post("/api/targets/action",
                      run_body(key, port="COM8", action="Sniff PMKID", lines=PMKID))

    assert refused.status_code == 409
    assert (refused.get_json()["gated"], refused.get_json()["gate"]["port"]) == (True, "COM8")
    assert (com7.wire, com8.wire, records(ws)) == ([], [], [])

    went = ws.run(run_body(key))

    assert went.status_code == 200
    assert (com7.wire, com8.wire) == ([ASKED, "select -a 3\n", "attack -t deauth\n"], [])


def test_a_target_action_is_not_put_into_a_macro_being_recorded(ws, tmp_path):
    # Its lines carry the number the board gave the network in its last scan, right only now.
    conn = ws.board()
    recorder = MacroRecorder(macros_dir=tmp_path / "macros")
    recorder.start_recording("COM7")
    ws.start(macro_recorder=recorder)
    assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    assert recorder.recording_status()["steps"] == 1, "a typed command is recorded"

    assert ws.run(run_body(ws.found())).status_code == 200

    assert conn.wire == ["scanap\n", ASKED, "select -a 3\n", "attack -t deauth\n"]
    assert recorder.recording_status()["steps"] == 1


def records(ws):
    return [details for action, details in ws.audit.records if action == "target_action"]


def test_a_run_that_wrote_is_recorded_once_with_every_line(ws):
    ws.board()
    ws.start()
    key = ws.found()

    assert ws.run(run_body(key)).status_code == 200

    *asked, record = records(ws)
    assert [question["command"] for question in asked] == ["info -a 3"]
    assert {name: value for name, value in record.items() if name != "ip"} == {
        "command": "select -a 3 ; attack -t deauth", "user": "admin", "port": "COM7",
        "target": key, "name": "Deauth AP", "offensive": True, "written": 2, "of": 2}


def test_a_safe_run_is_recorded_as_not_offensive(ws):
    ws.board()
    ws.start()

    ws.post("/api/targets/action", run_body(ws.found(), action="Sniff PMKID", lines=PMKID))

    [record] = records(ws)
    assert (record["command"], record["offensive"]) == ("channel -s 6 ; sniffpmkid", False)


def test_a_run_that_wrote_nothing_is_not_recorded(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()

    ws.post("/api/targets/action", run_body(key))
    ws.post("/api/targets/action", run_body(key, lines=["select -a 5", "attack -t deauth"],
                                            confirm=True))
    conn.emit(PROMPT_LINE)
    ws.run(run_body(key))

    assert [record["command"] for record in records(ws)] == []


def test_a_run_cut_off_part_way_is_recorded_with_only_the_lines_that_went(ws):
    conn = ws.board()
    ws.start()
    key = ws.found()
    swap_after_first_line(ws, conn)

    ws.run(run_body(key))

    assert conn.wire == [ASKED, "select -a 3\n"]
    *asked, record = records(ws)
    assert [question["command"] for question in asked] == ["info -a 3"]
    assert (record["command"], record["written"], record["of"]) == ("select -a 3", 1, 2)
    assert record["offensive"] is False, "only the selection went, and it transmits nothing"
    assert "not_known" not in record


def test_a_line_cut_off_before_it_went_is_not_judged_but_one_that_went_is(ws):
    # Evil Portal's first line marks the network for the portal, which Marauder's own list of
    # commands calls lab-only.
    conn = ws.board()
    ws.start()
    key = ws.found()
    swap_after_first_line(ws, conn)
    lines = ["evilportal -c setap 3", "evilportal -c start"]

    ws.run(run_body(key, action="Evil Portal", lines=lines))

    assert conn.wire == [ASKED, "evilportal -c setap 3\n"]
    *asked, record = records(ws)
    assert [question["command"] for question in asked] == ["info -a 3"]
    assert (record["command"], record["offensive"]) == ("evilportal -c setap 3", True)


def test_a_password_in_a_target_action_is_left_out_of_its_record(ws, monkeypatch):
    with_table(monkeypatch, TargetAction("Join", "join -a {index} -p hunter2",
                                         "Join this network", ActionCategory.UTILITY))
    conn = ws.board()
    ws.start()
    key = ws.found()

    answer = ws.post("/api/targets/action", {"target": key, "port": "COM7", "action": "Join",
                                             "lines": ["join -a 3 -p hunter2"]})

    assert answer.status_code == 200
    assert conn.wire == ["join -a 3 -p hunter2\n"]
    [record] = records(ws)
    assert (record["command"], record["secret_removed"]) == ("join -a 3 -p [removed]", True)
    assert "hunter2" not in str(ws.audit.records)


def test_an_attack_whose_words_read_safe_is_recorded_as_transmitting_once_it_all_went(
        ws, monkeypatch):
    # An attack is lab-only whatever its words, and it is judged as the attack it is once its
    # last line went.
    with_table(monkeypatch, TargetAction("Mark", "select -a {index}", "Mark this network",
                                         ActionCategory.ATTACK))
    ws.board()
    ws.start()

    answer = ws.run({"target": ws.found(), "port": "COM7", "action": "Mark",
                     "lines": ["select -a 3"]})

    assert answer.status_code == 200
    [record] = records(ws)
    assert (record["command"], record["offensive"]) == ("select -a 3", True)


def test_a_run_cut_off_transmits_if_one_line_that_reached_the_board_does_on_its_firmware(
        ws, monkeypatch):
    # Marauder's own list of commands calls randapmac lab-only. Its words alone do not say so.
    with_table(monkeypatch, TargetAction("Hide and go", "attack -t deauth", "Deauth as another",
                                         ActionCategory.ATTACK,
                                         pre_commands=["select -a {index}", "randapmac"]))
    conn = ws.board()
    ws.start()
    fail_after_first_line(conn, OSError("The port went away"))

    ws.run({"target": ws.found(), "port": "COM7", "action": "Hide and go",
            "lines": ["select -a 3", "randapmac", "attack -t deauth"]})

    [record] = records(ws)
    assert (record["command"], record["not_known"]) == ("select -a 3", "randapmac")
    assert record["offensive"] is True


def fail_every_line(conn, failure):
    """The port fails the write of every line of a run with *failure*."""
    original = conn.write

    def write(text):
        if not asked(text):
            raise failure
        original(text)
    conn.write = write


@pytest.mark.parametrize("seen, command, not_known, offensive", [
    (0, "", "select -a 3", False),
    (1, "select -a 3", "attack -t deauth", True),
], ids=["at the first line", "at the second line"])
def test_a_line_that_may_have_gone_is_recorded_apart_as_not_known(
        ws, seen, command, not_known, offensive):
    conn = ws.board()
    ws.start()
    key = ws.found()
    if seen:
        fail_after_first_line(conn, OSError("The port went away"))
    else:
        fail_every_line(conn, OSError("The port went away"))

    assert ws.run(run_body(key)).status_code == 502

    *asked, record = records(ws)
    assert [question["command"] for question in asked] == ["info -a 3"]
    assert (record["command"], record["not_known"]) == (command, not_known)
    assert (record["written"], record["of"], record["offensive"]) == (seen, 2, offensive)


def test_a_password_in_a_line_that_may_have_gone_is_left_out_of_its_record(ws, monkeypatch):
    with_table(monkeypatch, TargetAction("Join", "join -a {index} -p hunter2",
                                         "Join this network", ActionCategory.UTILITY))
    conn = ws.board()
    ws.start()
    key = ws.found()
    fail_every_line(conn, OSError("The port went away"))

    answer = ws.post("/api/targets/action", {"target": key, "port": "COM7", "action": "Join",
                                             "lines": ["join -a 3 -p hunter2"]})

    assert answer.status_code == 502
    [record] = records(ws)
    assert (record["command"], record["not_known"]) == ("", "join -a 3 -p [removed]")
    assert record["secret_removed"] is True
    assert "hunter2" not in str(ws.audit.records)
