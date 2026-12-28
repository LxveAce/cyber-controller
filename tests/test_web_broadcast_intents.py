"""Each board gets the firmware commands the user saw, on the connection used for the preview.
The real hub and broadcast engine use fake serial ports."""
from __future__ import annotations

import hashlib
import json
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("flask")

from src.core import action_resolver, broadcast, safety
from src.core import device_manager as dm_module
from src.core.broadcast import BROADCAST_ACTIONS, BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.deadman_auth import GateWatch
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.macro_recorder import MacroRecorder
from src.models.device import Device
from src.protocols import marauder
from src.security.audit_trail import AuditTrail
from src.ui.web import app as webapp
from tests.ports import identified
from tests.test_web_send_gate import HDR, PROMPT_LINE, FakeSerial
from tests.test_web_target_actions import (  # noqa: F401
    Workspace,
    _creds,
    clock,
    fail_after_first_line,
    fail_every_line,
    reported_flashing,
    safety_settings,
    swap_after_first_line,
)


class Intents(Workspace):
    """The app over stand-in ports, with the hub the web runtime builds: one that asks the
    flash engine whether a flash holds a port."""

    def start(self, hub=True, **kwargs):
        client = super().start(hub=False, **kwargs)
        if hub:
            self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
            self.app.config["cc_hub"] = self.hub
        return client


@pytest.fixture
def ws(monkeypatch, safety_settings):  # noqa: F811
    apps: list = []
    workspace = Intents(monkeypatch, apps)
    yield workspace
    if workspace.hub is not None:
        workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def a_board_on(monkeypatch, dm, port="COM7", firmware="marauder"):
    monkeypatch.setattr(dm_module, "SerialConnection",
                        lambda port_, baud=115200, line_ending="\n", dtr=False:
                        FakeSerial(port_, line_ending))
    dm.add_device(Device(port=port, firmware=firmware))
    dm.open_connection(port, owner="web")
    identified(dm, port)


def test_the_web_runtime_leaves_a_board_that_is_flashing_out_of_an_intent(monkeypatch):
    dm, engine = DeviceManager(), FlashEngine()
    a_board_on(monkeypatch, dm)
    app, _socketio, runtime = webapp._build_web_runtime(
        dm, engine, EventBus(), TargetPool(), host="127.0.0.1", port=5000, audit=None,
        desktop_token=None)
    try:
        with reported_flashing(engine, "COM7"):
            plan = app.config["cc_hub"].broadcast.plan(BroadcastVerb.FIND_APS)
    finally:
        runtime.begin_close()
        runtime.close()

    assert plan.concrete == []
    assert plan.skipped == [("COM7", "marauder", "busy with a flash")]


def test_a_hub_built_without_a_flash_engine_leaves_no_board_out_for_one(monkeypatch):
    dm, engine = DeviceManager(), FlashEngine()
    a_board_on(monkeypatch, dm)
    hub = CrossCommHub(dm, EventBus())
    try:
        with reported_flashing(engine, "COM7"):
            plan = hub.broadcast.plan(BroadcastVerb.FIND_APS)
    finally:
        hub.close()

    assert [(c.port, c.lines) for c in plan.concrete] == [("COM7", ("scanall",))]


SELECT_ALL_SWITCHES = (
    "Marauder's select -a all switches the mark of every network. Networks marked before are "
    "unmarked, and the attack goes to the others.")


def marauder_and_flipper(ws):
    """A Marauder on COM7 and a Flipper on COM8, connected and identified. Gives the two."""
    boards = ws.board("COM7", "marauder"), ws.board("COM8", "flipper")
    ws.start()
    return boards


def intents(ws, **query):
    answer = ws.client.get("/api/broadcast/intents", query_string=query)
    assert answer.status_code == 200, answer.get_json()
    return {intent["verb"]: intent for intent in answer.get_json()}


def test_every_intent_is_listed_in_order_with_what_each_board_would_be_sent(ws):
    marauder_and_flipper(ws)

    answer = ws.client.get("/api/broadcast/intents")

    assert answer.status_code == 200
    listed = answer.get_json()
    assert [intent["verb"] for intent in listed] == [verb.value for verb in BROADCAST_ACTIONS]
    for intent in listed:
        plan = ws.hub.broadcast.plan(BroadcastVerb(intent["verb"]))
        action = BROADCAST_ACTIONS[BroadcastVerb(intent["verb"])]
        assert intent == {
            "verb": action.verb.value, "label": action.label, "category": action.category.value,
            "description": action.description, "ready": len(plan.concrete), "held": 0,
            "held_ports": [], "plan": plan.to_dict(),
            "skipped_boards": [
                {"port": port, "firmware": firmware, "reason": reason, "kind": plan.kinds[port]}
                for port, firmware, reason in plan.skipped],
            "signature": plan.signature}


def test_an_intent_is_listed_with_its_words_its_plan_and_the_signature_of_its_lines(ws):
    marauder_and_flipper(ws)

    listed = ws.client.get("/api/broadcast/intents").get_json()

    assert [intent["verb"] for intent in listed] == [
        "find_aps", "scan_stations", "ble_scan", "subghz_scan", "capture_handshakes",
        "deauth_all", "beacon_spam", "ble_spam", "stop_all"]
    # The verb, then each board's port, firmware, lines and the number of its connection.
    lines = json.dumps(["find_aps", [["COM7", "marauder", ["scanall"], 1]]])
    assert listed[0] == {
        "verb": "find_aps", "label": "Find APs", "category": "scan",
        "description": "Scan for WiFi access points on every capable radio at once.", "ready": 1,
        "plan": {"verb": "find_aps", "label": "Find APs", "category": "scan", "danger": "",
                 "words": "",
                 "boards": [{"port": "COM7", "firmware": "marauder", "lines": ["scanall"],
                             "danger": ""}],
                 "skipped": [{"port": "COM8", "firmware": "flipper",
                              "reason": "unsupported by this firmware"}]},
        "skipped_boards": [{"port": "COM8", "firmware": "flipper",
                            "reason": "unsupported by this firmware", "kind": "unsupported"}],
        "held": 0, "held_ports": [],
        "signature": hashlib.sha256(lines.encode("utf-8")).hexdigest()}


def test_a_board_at_its_prompt_is_listed_as_left_out_and_why(ws):
    ws.board("COM7")
    com8 = ws.board("COM8")
    ws.start()
    com8.emit(PROMPT_LINE)

    find = intents(ws)["find_aps"]

    assert (find["ready"], find["plan"]["skipped"]) == (1, [
        {"port": "COM8", "firmware": "marauder",
         "reason": "waiting at its Dead Man's Switch prompt"}])


def test_ports_the_app_cannot_take_are_named_before_the_missing_device_layer(ws):
    ws.board()
    ws.start(hub=False)

    answer = ws.client.get("/api/broadcast/intents", query_string={"ports": ""})

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "ports must be a list of port names"})


def test_each_intent_says_how_many_boards_are_ready_and_why_the_others_are_not(ws):
    marauder_and_flipper(ws)

    listed = intents(ws)

    find = listed["find_aps"]
    assert find["ready"] == 1
    assert find["plan"]["boards"] == [
        {"port": "COM7", "firmware": "marauder", "lines": ["scanall"], "danger": ""}]
    assert find["plan"]["skipped"] == [
        {"port": "COM8", "firmware": "flipper", "reason": "unsupported by this firmware"}]
    assert (listed["subghz_scan"]["ready"], listed["subghz_scan"]["plan"]["boards"][0]["port"]) == (
        1, "COM8")
    deauth = listed["deauth_all"]["plan"]
    assert deauth["danger"] == "lab-only"
    assert deauth["words"] == safety.lab_only_warning_text(
        "Deauth All\nCOM7 (marauder): select -a all ; attack -t deauth\n\n" + SELECT_ALL_SWITCHES,
        "lab-only")
    stop = listed["stop_all"]
    assert (stop["ready"], stop["plan"]["danger"], stop["plan"]["words"]) == (2, "", "")
    assert [board["lines"] for board in stop["plan"]["boards"]] == [
        ["stopscan"], ["Ctrl+C Ctrl+C Ctrl+C"]]
    assert stop["plan"]["skipped"] == []


def test_ports_names_the_boards_an_intent_is_shown_for(ws):
    marauder_and_flipper(ws)

    listed = intents(ws, ports="COM8")

    assert listed["find_aps"]["plan"]["skipped"] == [
        {"port": "COM8", "firmware": "flipper", "reason": "unsupported by this firmware"}]
    assert listed["find_aps"]["ready"] == 0
    assert listed["subghz_scan"]["ready"] == 1
    both = intents(ws, ports="COM7,COM8")
    assert both["find_aps"]["signature"] == intents(ws)["find_aps"]["signature"]
    spaced = intents(ws, ports=" COM7 , COM8 ")
    assert spaced["find_aps"]["signature"] == both["find_aps"]["signature"]


def registered(ws, count):
    """COM7 and as many more ports as make *count*, each of a board the app knows and that is
    not connected. Gives their names."""
    ports = ["COM7", *(f"COM{100 + n}" for n in range(count - 1))]
    for port in ports[1:]:
        ws.dm.add_device(Device(port=port, firmware="marauder"))
    return ports


@pytest.mark.parametrize("ports, said", [
    ("COM7,COM99", "ports names a port the app does not know: COM99"),
    ("", "ports must be a list of port names"),
    ("COM7,,COM8", "ports must be a list of port names"),
    ("COM7,COM8,COM7", "ports names COM7 more than once"),
    (" COM8,COM8 ", "ports names COM8 more than once"),
    (65, "ports names more than 64 boards"),
], ids=["an unknown port", "nothing", "an empty name", "a name twice", "a name twice in spaces",
        "one too many"])
def test_a_list_for_ports_the_app_cannot_take_is_refused(ws, ports, said):
    marauder_and_flipper(ws)
    if ports == 65:
        ports = ",".join(registered(ws, 65))

    answer = ws.client.get("/api/broadcast/intents", query_string={"ports": ports})

    assert (answer.status_code, answer.get_json()) == (400, {"error": said})


def test_ports_up_to_the_most_taken_are_shown(ws):
    marauder_and_flipper(ws)

    assert intents(ws, ports=",".join(registered(ws, 64)))["find_aps"]["ready"] == 1


def system_ports(ws, monkeypatch, *ports):
    """The system lists *ports* as present, and none of them is a board the app registered.
    Gives the list of the times the system's ports were listed."""
    listed = []

    def scan():
        listed.append(ports)
        return [Device(port=port) for port in ports]
    monkeypatch.setattr(ws.dm, "scan_ports", scan)
    return listed


def test_a_name_in_the_list_of_intents_is_asked_about_once(ws, monkeypatch):
    marauder_and_flipper(ws)
    listed = system_ports(ws, monkeypatch, "COM5")

    answer = ws.client.get("/api/broadcast/intents", query_string={"ports": "COM5,COM5"})

    assert answer.status_code == 400
    assert listed == []


def test_the_intents_are_given_only_to_a_session_that_signed_in(ws):
    marauder_and_flipper(ws)

    assert ws.app.test_client().get("/api/broadcast/intents").status_code == 401


def test_a_window_with_no_device_layer_says_so_for_the_intents(ws):
    ws.board()
    ws.start(hub=False)

    answer = ws.client.get("/api/broadcast/intents")

    assert (answer.status_code, answer.get_json()) == (
        503, {"error": "The device layer is not running in this window."})


def shown(ws, verb, **query):
    """The signature of *verb*'s plan, as the list of intents gave it."""
    return intents(ws, **query)[verb]["signature"]


def send(ws, verb, **fields):
    return ws.post("/api/broadcast/intent", {"verb": verb, **fields})


def test_an_intent_goes_to_each_board_that_can_do_it_in_its_own_lines(ws):
    marauder, flipper = marauder_and_flipper(ws)

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert answer.status_code == 200
    assert answer.get_json() == {
        "verb": "find_aps", "label": "Find APs", "sent": 1, "held": 0, "failed": 0, "unknown": 0,
        "already_stopping": 0, "skipped": 1,
        "results": [{"port": "COM7", "firmware": "marauder", "lines": ["scanall"],
                     "status": "sent", "written": 1, "of": 1, "detail": ""}],
        "skipped_boards": [{"port": "COM8", "firmware": "flipper",
                            "reason": "unsupported by this firmware",
                            "kind": "unsupported"}]}
    assert (marauder.wire, flipper.wire) == (["scanall\n"], [])


def test_a_flipper_is_sent_its_lines_with_its_own_terminator(ws):
    marauder, flipper = marauder_and_flipper(ws)

    answer = send(ws, "subghz_scan", signature=shown(ws, "subghz_scan"))

    assert answer.status_code == 200
    assert (marauder.wire, flipper.wire) == ([], ["subghz rx\r"])


DEAUTH_WIRE = ["select -a all\n", "attack -t deauth\n"]


def test_an_intent_that_transmits_asks_first_naming_every_line_and_sends_nothing(ws):
    marauder, flipper = marauder_and_flipper(ws)
    listed = intents(ws)["deauth_all"]

    answer = send(ws, "deauth_all", signature=listed["signature"])

    assert answer.status_code == 403
    assert answer.get_json() == {
        "error": "This intent transmits. Confirm authorized use to send it.",
        "needs_confirm": True, "danger": "lab-only", "label": listed["plan"]["words"]}
    assert "COM7 (marauder): select -a all ; attack -t deauth" in answer.get_json()["label"]
    assert (marauder.wire, flipper.wire) == ([], [])


@pytest.mark.parametrize("word", ["confirm", "consent"])
def test_an_intent_that_transmits_goes_once_it_is_confirmed(ws, word):
    marauder, flipper = marauder_and_flipper(ws)

    answer = send(ws, "deauth_all", signature=shown(ws, "deauth_all"), **{word: True})

    assert answer.status_code == 200
    [result] = answer.get_json()["results"]
    assert (result["status"], result["lines"]) == ("sent", ["select -a all", "attack -t deauth"])
    assert (marauder.wire, flipper.wire) == (DEAUTH_WIRE, [])


@pytest.mark.parametrize("said", ["true", 1, "yes"])
def test_only_a_literal_true_confirms_an_intent(ws, said):
    marauder, _flipper = marauder_and_flipper(ws)

    answer = send(ws, "deauth_all", signature=shown(ws, "deauth_all"), confirm=said,
                  consent=said)

    assert answer.status_code == 403
    assert marauder.wire == []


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
def test_the_safety_settings_and_the_notice_decide_for_an_intent_as_for_a_typed_command(
        ws, safety_settings, confirm, suppress, acknowledged, asked):  # noqa: F811
    # Suppressing every warning takes effect only once the one-time notice is acknowledged.
    marauder = ws.board()
    ws.start()
    signature = shown(ws, "deauth_all")
    safety_settings(confirm=confirm, suppress=suppress, acknowledged=acknowledged)

    intent = send(ws, "deauth_all", signature=signature)
    typed = ws.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})

    assert (intent.status_code, typed.status_code) == ((403, 403) if asked else (200, 200))
    assert marauder.wire == ([] if asked else [*DEAUTH_WIRE, "attack -t deauth\n"])


CHANGED = ("What would be sent changed since you looked: a board came or went, or its firmware "
           "changed. Nothing was sent. Look again.")


def test_a_board_that_came_since_the_intents_were_shown_stops_the_intent(ws):
    com7 = ws.board("COM7")
    ws.start()
    signature = shown(ws, "find_aps")
    com8 = ws.board("COM8")

    answer = send(ws, "find_aps", signature=signature)

    assert (answer.status_code, answer.get_json()) == (409, {"error": CHANGED})
    assert (com7.wire, com8.wire) == ([], [])


def test_a_board_replaced_on_its_port_since_the_intents_were_shown_stops_the_intent(ws):
    before = ws.board("COM7")
    ws.start()
    signature = shown(ws, "find_aps")
    ws.dm.close_connection("COM7")
    after = ws.dm.open_connection("COM7", owner="web")
    identified(ws.dm, "COM7")

    answer = send(ws, "find_aps", signature=signature)

    assert (answer.status_code, answer.get_json()) == (409, {"error": CHANGED})
    assert (before.wire, after.wire) == ([], [])


def test_a_board_whose_firmware_changed_since_the_intents_were_shown_stops_the_intent(ws):
    conn = ws.board("COM7")
    ws.start()
    signature = shown(ws, "find_aps")
    ws.dm.set_firmware("COM7", "ghost-esp")

    answer = send(ws, "find_aps", signature=signature)

    assert (answer.status_code, answer.get_json()) == (409, {"error": CHANGED})
    assert conn.wire == []


def test_the_signature_of_every_board_does_not_send_to_fewer(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()

    answer = send(ws, "find_aps", ports=["COM8"], signature=shown(ws, "find_aps"))

    assert (answer.status_code, answer.get_json()) == (409, {"error": CHANGED})
    assert (com7.wire, com8.wire) == ([], [])


def test_ports_names_the_only_boards_an_intent_goes_to(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()

    answer = send(ws, "find_aps", ports=["COM8"], signature=shown(ws, "find_aps", ports="COM8"))

    assert answer.status_code == 200
    assert [result["port"] for result in answer.get_json()["results"]] == ["COM8"]
    assert (com7.wire, com8.wire) == ([], ["scanall\n"])


def test_stop_all_asks_for_no_signature(ws):
    marauder, flipper = marauder_and_flipper(ws)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    assert (answer.get_json()["sent"], answer.get_json()["skipped"]) == (2, 0)
    assert (marauder.wire, flipper.wire) == (["stopscan\n"], [b"\x03\x03\x03"])


def page(ws):
    """Another page of the same signed-in session, for a request made beside the test's own."""
    client = ws.app.test_client()
    with client.session_transaction() as sess:
        sess.update(user="admin", authenticated=True, csrf="tok",
                    cred_gen=ws.app.extensions["cc_web_credentials"].generation)
    return client


def first_dispatch_waits(ws, monkeypatch):
    """Hold the first background broadcast before any write. The others proceed immediately so
    the test can check overlapping requests."""
    waiting, go, plans = threading.Event(), threading.Event(), []
    dispatch = ws.hub.broadcast.dispatch

    def held(plan, confirmed=False, *, origin):
        plans.append(plan)
        if len(plans) == 1 and threading.current_thread() is not threading.main_thread():
            waiting.set()
            go.wait()
        return dispatch(plan, confirmed, origin=origin)
    monkeypatch.setattr(ws.hub.broadcast, "dispatch", held)
    return waiting, go, plans


def in_the_background(request, waiting):
    """Signal completion even if the request never reaches the engine, or the test could
    hang."""
    answers: list = []

    def make():
        answers.append(request())
        waiting.set()
    thread = threading.Thread(target=make)
    thread.start()
    return thread, answers


def already(port):
    return {"port": port, "firmware": "marauder", "lines": ["stopscan"],
            "status": "already_stopping", "written": 0, "of": 1,
            "detail": f"Another STOP ALL was written to {port} after this one was pressed. "
                      "Nothing was written again for this press."}


#: How long a hand-over between threads may take before its test fails. No test passes by it.
WAIT = 60.0


def first_run_waits(monkeypatch, port):
    """The first STOP ALL run for *port* has taken its place and waits before the port until it
    is let go. Every other run goes on."""
    placed, go = threading.Event(), threading.Event()
    run = action_resolver.send_chosen_stop

    def late(dm, to, *args, **given):
        if to == port and not placed.is_set():
            placed.set()
            assert go.wait(WAIT), "the test never let the first run go"
        return run(dm, to, *args, **given)
    monkeypatch.setattr(action_resolver, "send_chosen_stop", late)
    return placed, go


def until(true):
    end = time.monotonic() + WAIT
    while not true():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_stop_all_pressed_three_times_at_once_reaches_each_board_once(ws):
    boards = {port: ws.board(port) for port in ("COM7", "COM8")}
    ws.start()

    with ThreadPoolExecutor(3) as pool:
        with ws.dm.hold("COM7", ws.dm.bind("COM7")), ws.dm.hold("COM8", ws.dm.bind("COM8")):
            presses = [pool.submit(page(ws).post, "/api/broadcast/intent",
                                   json={"verb": "stop_all"}, headers=HDR) for _ in range(3)]
            until(lambda: all(ws.dm._stopping.get(port) == 3 for port in boards))
            assert not any(answer.done() for answer in presses)
        answers = [answer.result(WAIT) for answer in presses]

    assert [answer.status_code for answer in answers] == [200, 200, 200]
    for at, (port, board) in enumerate(boards.items()):
        rows = [answer.get_json()["results"][at] for answer in answers]
        assert sorted(row["status"] for row in rows) == [
            "already_stopping", "already_stopping", "sent"]
        assert [row for row in rows if row["status"] != "sent"] == [already(port)] * 2
        assert board.wire == ["stopscan\n"]
    assert sorted(record["port"] for record in records(ws)) == ["COM7", "COM8"]


def test_stop_all_to_a_board_stopped_since_it_was_pressed_still_goes_to_the_others(
        ws, monkeypatch):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    placed, go = first_run_waits(monkeypatch, "COM7")
    with ThreadPoolExecutor(1) as pool:
        pressed = pool.submit(page(ws).post, "/api/broadcast/intent", headers=HDR,
                              json={"verb": "stop_all"})
        try:
            assert placed.wait(WAIT)
            until(lambda: com8.wire)
            assert com7.wire == [], "the other board did not wait for this one"
            other = send(ws, "stop_all", ports=["COM7"])
        finally:
            go.set()
        answer = pressed.result(WAIT)

    assert (answer.status_code, answer.get_json()) == (200, {
        "verb": "stop_all", "label": "STOP ALL", "sent": 1, "held": 0, "failed": 0, "unknown": 0,
        "already_stopping": 1, "skipped": 0,
        "results": [already("COM7"),
                    {"port": "COM8", "firmware": "marauder", "lines": ["stopscan"],
                     "status": "sent", "written": 1, "of": 1, "detail": ""}],
        "skipped_boards": []})
    assert other.get_json()["sent"] == 1
    assert (com7.wire, com8.wire) == (["stopscan\n"], ["stopscan\n"])
    assert sorted(record["port"] for record in records(ws)) == ["COM7", "COM8"]


def test_stop_all_to_boards_all_stopped_since_it_was_pressed_writes_nothing(ws, monkeypatch):
    com7 = ws.board("COM7")
    ws.start()
    ran = []
    ws.bus.subscribe("action.executed", lambda _topic, payload: ran.append(payload["status"]))
    placed, go = first_run_waits(monkeypatch, "COM7")
    with ThreadPoolExecutor(1) as pool:
        pressed = pool.submit(page(ws).post, "/api/broadcast/intent", headers=HDR,
                              json={"verb": "stop_all"})
        try:
            assert placed.wait(WAIT)
            assert send(ws, "stop_all").get_json()["sent"] == 1
        finally:
            go.set()
        answer = pressed.result(WAIT)

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["sent"], body["already_stopping"], body["results"]) == (0, 1, [already("COM7")])
    assert com7.wire == ["stopscan\n"]
    assert ran == ["sent"], "a press that wrote nothing is no action of its own"


def test_another_intent_is_sent_while_stop_all_is_on_its_way(ws, monkeypatch):
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    waiting, go, _plans = first_dispatch_waits(ws, monkeypatch)
    first, _answer = in_the_background(lambda: page(ws).post(
        "/api/broadcast/intent", headers=HDR, json={"verb": "stop_all"}), waiting)
    waiting.wait()

    try:
        answer = send(ws, "find_aps", signature=signature)
    finally:
        go.set()
        first.join()

    assert (answer.status_code, answer.get_json()["sent"]) == (200, 1)
    assert conn.wire == ["scanall\n", "stopscan\n"]


def test_stop_all_goes_to_a_board_again_once_the_last_one_ended_even_if_it_failed(
        ws, monkeypatch):
    conn = ws.board()
    ws.start()
    dispatch, calls = ws.hub.broadcast.dispatch, []

    def fails_once(plan, confirmed=False, *, origin):
        calls.append(plan)
        if len(calls) == 1:
            raise RuntimeError("can't start new thread")
        return dispatch(plan, confirmed, origin=origin)
    monkeypatch.setattr(ws.hub.broadcast, "dispatch", fails_once)

    failed = send(ws, "stop_all")
    answer = send(ws, "stop_all")

    assert (failed.status_code, failed.get_json()["unknown"]) == (200, 1)
    assert (answer.status_code, answer.get_json()["sent"]) == (200, 1)
    assert conn.wire == ["stopscan\n"]


class Interrupted(BaseException):
    """What ends a request without being an error of the app, such as a stop of the process."""


def test_stop_all_goes_to_a_board_again_after_a_run_that_was_interrupted(ws, monkeypatch):
    conn = ws.board()
    ws.start()
    dispatch, calls = ws.hub.broadcast.dispatch, []

    def interrupted_once(plan, confirmed=False, *, origin):
        calls.append(plan)
        if len(calls) == 1:
            raise Interrupted()
        return dispatch(plan, confirmed, origin=origin)
    monkeypatch.setattr(ws.hub.broadcast, "dispatch", interrupted_once)

    with pytest.raises(Interrupted):
        send(ws, "stop_all")
    answer = send(ws, "stop_all")

    assert (answer.status_code, answer.get_json()["sent"]) == (200, 1)
    assert conn.wire == ["stopscan\n"]


def test_stop_all_owed_to_a_held_board_is_sent_when_the_holder_releases_it(ws, monkeypatch):
    """A busy STOP ALL is owed and sent when the holder releases its port."""
    conn = ws.board()
    ws.start()
    hold, asked_to_wait = ws.dm.hold, []

    def the_wait_runs_out(port, bound, *, wait=0.0):
        asked_to_wait.append(wait)
        return hold(port, bound, wait=0.0)

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        monkeypatch.setattr(ws.dm, "hold", the_wait_runs_out)
        answer = send(ws, "stop_all")

    assert asked_to_wait == [broadcast.WAIT_SECONDS, 0.0]
    body = answer.get_json()
    assert (answer.status_code, body["owed"], body["skipped"]) == (200, 1, 0)
    [result] = body["results"]
    assert result["status"] == "owed"
    assert result["detail"] == broadcast.OWED_STOP.format(port="COM7")
    assert conn.wire == ["stopscan\n"]


GATED = ("COM8 is waiting at its Dead Man's Switch prompt. Nothing was sent to any board. "
         "Unlock it or leave it out.")


def at_gate(port: str) -> dict:
    """What the 409 of an intent says of a board at its prompt, sure of it."""
    return {"port": port, "prompt": PROMPT_LINE, "notice": "", "attempts_left": None,
            "erase_asked": False, "sure": True, "why": ""}


def test_a_board_at_its_prompt_stops_an_intent_for_every_board(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    com8.emit(PROMPT_LINE)

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert (answer.status_code, answer.get_json()) == (
        409, {"error": GATED, "gated": True, "ports": ["COM8"], "gates": [at_gate("COM8")]})
    assert (com7.wire, com8.wire) == ([], [])


def test_a_board_that_came_to_its_prompt_since_the_list_is_named_for_its_prompt(ws):
    # The plan changed too, but unlocking the board is what lets the intent go.
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    signature = shown(ws, "find_aps")
    com8.emit(PROMPT_LINE)

    answer = send(ws, "find_aps", signature=signature)

    assert (answer.status_code, answer.get_json()) == (
        409, {"error": GATED, "gated": True, "ports": ["COM8"], "gates": [at_gate("COM8")]})
    assert (com7.wire, com8.wire) == ([], [])


def test_every_board_at_its_prompt_is_named(ws):
    com7, com8, com9 = ws.board("COM7"), ws.board("COM8"), ws.board("COM9")
    ws.start()
    com7.emit(PROMPT_LINE)
    com9.emit(PROMPT_LINE)

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "COM7, COM9 is waiting at its Dead Man's Switch prompt. Nothing was sent to "
                 "any board. Unlock it or leave it out.",
        "gated": True, "ports": ["COM7", "COM9"],
        "gates": [at_gate("COM7"), at_gate("COM9")]})
    assert (com7.wire, com8.wire, com9.wire) == ([], [], [])


def test_a_person_s_intent_goes_to_a_board_the_app_has_not_identified(ws, monkeypatch):
    # The app writes on its own only to a board it identified. An intent is the person's.
    # Such a board is given time to answer each line, and this one answers at once.
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: False)
    conn = ws.open()
    ws.start()

    answer = send(ws, "deauth_all", signature=shown(ws, "deauth_all"), confirm=True)

    assert answer.get_json()["sent"] == 1
    assert conn.wire == DEAUTH_WIRE


def test_stop_all_leaves_a_board_at_its_prompt_out_and_stops_the_others(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    com8.emit(PROMPT_LINE)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    assert answer.get_json()["skipped_boards"] == [{
        "port": "COM8", "firmware": "marauder",
        "reason": "waiting at its Dead Man's Switch prompt. STOP ALL sent this board nothing. "
                  "The board may still be transmitting.", "kind": "at_gate"}]
    assert (com7.wire, com8.wire) == (["stopscan\n"], [])


def test_a_board_busy_with_a_flash_is_left_out_by_name_and_the_others_are_sent(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()

    with reported_flashing(ws.engine, "COM8"):
        answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert answer.status_code == 200
    assert answer.get_json()["skipped_boards"] == [
        {"port": "COM8", "firmware": "marauder", "reason": "busy with a flash",
         "kind": "flashing"}]
    assert (com7.wire, com8.wire) == (["scanall\n"], [])


def test_a_board_running_another_action_is_skipped_and_counted(ws):
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        answer = send(ws, "find_aps", signature=signature)

    body = answer.get_json()
    assert (answer.status_code, body["sent"], body["skipped"]) == (200, 0, 1)
    assert body["results"] == [{"port": "COM7", "firmware": "marauder", "lines": ["scanall"],
                                "status": "skipped", "written": 0, "of": 1,
                                "detail": "running another action", "kind": "busy"}]
    assert conn.wire == []


NONE_READY = "No connected board can do this. Nothing was sent."


def test_with_no_board_that_can_do_an_intent_nothing_is_sent(ws):
    flipper = ws.board("COM8", "flipper")
    ws.start()

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": NONE_READY,
        "skipped": [{"port": "COM8", "firmware": "flipper",
                     "reason": "unsupported by this firmware", "kind": "unsupported"}]})
    assert flipper.wire == []


def test_stop_all_with_no_board_connected_says_nothing_was_sent(ws):
    ws.start()

    answer = send(ws, "stop_all")

    assert (answer.status_code, answer.get_json()) == (409, {"error": NONE_READY, "skipped": []})


def test_stop_all_ends_what_an_lxveos_board_runs_and_disarms_it_without_asking(ws):
    conn = ws.board("COM9", "lxveos")
    ws.start()

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    assert conn.wire == ["evilportal stop\n", "badble stop\n", "disarm\n"]


def test_find_aps_turns_an_lxveos_board_s_bridge_on_before_it_scans(ws):
    conn = ws.board("COM9", "lxveos")
    ws.start()

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert answer.status_code == 200
    assert conn.wire == ["bridge on\n", "scan\n"]


def test_a_board_whose_write_does_not_end_in_time_is_said_to_be_not_known(ws, monkeypatch):
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    release, started = hold_writes(conn, monkeypatch)
    # The broadcast gives its account at once: the write it waits for cannot end before.
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    try:
        answer = send(ws, "find_aps", signature=signature)
    finally:
        release.set()
        for thread in started:
            thread.join()

    body = answer.get_json()
    assert (answer.status_code, body["sent"], body["unknown"]) == (200, 0, 1)
    [result] = body["results"]
    assert (result["status"], result["written"], result["of"]) == ("unknown", 0, 1)
    assert "may still reach the board" in result["detail"]
    assert conn.wire == ["scanall\n"], "the write went on after the answer, and once"


def threads_fail_to_start_after(count, monkeypatch):
    """The broadcast can start *count* threads, and the next one fails to start as it does when
    the process has no more. Gives the list of the threads that started, to be joined."""
    started = []

    class Started(threading.Thread):
        def start(self):
            if len(started) == count:
                raise RuntimeError("can't start new thread")
            started.append(self)
            super().start()
    monkeypatch.setattr(broadcast, "threading",
                        types.SimpleNamespace(Thread=Started, Lock=threading.Lock))
    return started


def not_seen(port, lines):
    return {"port": port, "firmware": "marauder", "lines": lines, "status": "unknown",
            "written": 0, "of": len(lines),
            "detail": f"The app failed while sending this intent. It cannot tell which commands "
                      f"reached {port}."}


def test_a_broadcast_that_fails_in_the_app_says_each_board_is_not_known(ws, monkeypatch):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    signature = shown(ws, "find_aps")
    started = threads_fail_to_start_after(1, monkeypatch)

    answer = send(ws, "find_aps", signature=signature)
    for thread in started:
        thread.join()

    assert (answer.status_code, answer.get_json()) == (200, {
        "verb": "find_aps", "label": "Find APs", "sent": 0, "held": 0, "failed": 0, "unknown": 2,
        "already_stopping": 0, "skipped": 0,
        "results": [not_seen("COM7", ["scanall"]), not_seen("COM8", ["scanall"])],
        "skipped_boards": []})
    assert (com7.wire, com8.wire) == (["scanall\n"], [])
    assert [(record["port"], record["command"], record["not_known"], record["status"])
            for record in records(ws)] == [("COM7", "", "scanall", "unknown"),
                                           ("COM8", "", "scanall", "unknown")]


def test_a_broadcast_that_fails_in_the_app_is_said_once_in_the_app_s_log(
        ws, monkeypatch, caplog):
    ws.board("COM7")
    ws.start()
    signature = shown(ws, "find_aps")
    threads_fail_to_start_after(0, monkeypatch)

    with caplog.at_level("INFO", logger="src.ui.web.broadcast_api"):
        send(ws, "find_aps", signature=signature)

    assert [record.getMessage() for record in caplog.records
            if record.name == "src.ui.web.broadcast_api"] == [
        "intent find_aps failed in the app (RuntimeError), boards not known: 1"]


def hold_writes(conn, monkeypatch):
    """Every write to *conn* waits until the test lets it go. Gives the event that lets the
    writes go and the list of the threads the broadcast starts, to be joined."""
    release, started = threading.Event(), []
    original = conn.write

    def write(text):
        release.wait()
        original(text)
    conn.write = write

    class Started(threading.Thread):
        def start(self):
            started.append(self)
            super().start()
    monkeypatch.setattr(broadcast, "threading",
                        types.SimpleNamespace(Thread=Started, Lock=threading.Lock))
    return release, started


VERB = ("verb must be one of: find_aps, scan_stations, ble_scan, subghz_scan, "
        "capture_handshakes, deauth_all, beacon_spam, ble_spam, stop_all")
PORTS = "ports must be a list of port names"
SIGNATURE = "signature is required: the one the list of intents gave"


@pytest.mark.parametrize("fields, said", [
    ({"verb": "jam_everything"}, VERB),
    ({"verb": "custom", "signature": "x"}, VERB),
    ({"verb": "mesh_relay", "signature": "x"}, VERB),
    ({"verb": None}, VERB),
    ({"verb": ["find_aps"]}, VERB),
    ({"verb": "find_aps", "signature": "x", "ports": "COM7"}, PORTS),
    ({"verb": "find_aps", "signature": "x", "ports": None}, PORTS),
    ({"verb": "find_aps", "signature": "x", "ports": []}, PORTS),
    ({"verb": "find_aps", "signature": "x", "ports": ["COM7", 7]}, PORTS),
    ({"verb": "find_aps", "signature": "x", "ports": ["COM7", ""]}, PORTS),
    ({"verb": "find_aps", "signature": "x", "ports": ["COM99"]},
     "ports names a port the app does not know: COM99"),
    ({"verb": "find_aps", "signature": "x", "ports": ["COM7"] * 65},
     "ports names more than 64 boards"),
    ({"verb": "find_aps", "signature": "x", "ports": ["COM7", "COM7"]},
     "ports names COM7 more than once"),
    ({"verb": "stop_all", "ports": ["COM7"] * 65}, "ports names more than 64 boards"),
    ({"verb": "stop_all", "ports": ["COM7", 7]}, PORTS),
    ({"verb": "find_aps"}, SIGNATURE),
    ({"verb": "find_aps", "signature": 7}, SIGNATURE),
], ids=["an unknown verb", "a raw command", "a verb with no button", "no verb", "a list for a verb",
        "text for ports", "null for ports", "no ports", "a number among the ports",
        "an empty port name", "an unknown port", "one port too many", "a name twice",
        "one port too many for STOP ALL", "a number among the ports of STOP ALL",
        "no signature", "a number for a signature"])
def test_a_field_missing_or_of_the_wrong_kind_is_named(ws, fields, said):
    conn = ws.board()
    ws.start()

    answer = ws.post("/api/broadcast/intent", {**fields, "confirm": True})

    assert (answer.status_code, answer.get_json()) == (400, {"error": said})
    assert conn.wire == []


def test_ports_up_to_the_most_taken_are_sent_to(ws):
    conn = ws.board()
    ws.start()
    ports = registered(ws, 64)

    answer = send(ws, "find_aps", ports=ports,
                  signature=shown(ws, "find_aps", ports=",".join(ports)))

    assert answer.status_code == 200
    assert conn.wire == ["scanall\n"]


def test_an_intent_naming_a_port_twice_asks_the_system_for_its_ports_not_at_all(
        ws, monkeypatch):
    conn = ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, "COM5")

    answer = send(ws, "find_aps", ports=["COM5", "COM5"], signature="x")

    assert answer.status_code == 400
    assert (listed, conn.wire) == ([], [])


def test_stop_all_naming_a_board_twice_stops_it_once(ws, monkeypatch):
    # A stop is never refused for how it names a board, and each name is asked about once.
    conn = ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, "COM5")

    answer = send(ws, "stop_all", ports=["COM7", "COM5", "COM7", "COM5"])

    assert answer.status_code == 200
    assert [(result["port"], result["status"]) for result in answer.get_json()["results"]] == [
        ("COM7", "sent")]
    assert conn.wire == ["stopscan\n"]
    assert len(listed) == 1


def test_an_intent_needs_the_page_s_token(ws):
    conn = ws.board()
    ws.start()

    answer = ws.client.post("/api/broadcast/intent", json={"verb": "stop_all"})

    assert answer.status_code == 403
    assert conn.wire == []


def test_an_intent_is_sent_only_for_a_session_that_signed_in(ws):
    conn = ws.board()
    ws.start()

    answer = ws.app.test_client().post("/api/broadcast/intent", headers=HDR,
                                       json={"verb": "stop_all"})

    assert answer.status_code == 401
    assert conn.wire == []


#: How many requests a session may make to send something in a window, and the window.
LIMIT, WINDOW = 60, 10.0


def test_stop_all_goes_past_the_limit_on_requests_and_another_intent_does_not(ws, clock):  # noqa: F811
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    for _ in range(LIMIT):
        assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    sent = list(conn.wire)

    over = send(ws, "find_aps", signature=signature)
    stop = send(ws, "stop_all")

    assert (over.status_code, over.get_json()) == (429, {"error": "rate limited"})
    assert stop.status_code == 200
    assert conn.wire == [*sent, "stopscan\n"]


@pytest.mark.parametrize("verb", ["STOP_ALL", "Stop_All", ["stop_all"]])
def test_only_stop_all_by_its_own_name_goes_past_the_limit(ws, clock, verb):  # noqa: F811
    ws.board()
    ws.start()
    for _ in range(LIMIT):
        assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200

    answer = send(ws, verb)

    assert (answer.status_code, answer.get_json()) == (429, {"error": "rate limited"})


def test_an_intent_draws_on_the_same_limit_as_a_typed_command(ws, clock):  # noqa: F811
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    for _ in range(LIMIT - 1):
        assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    assert send(ws, "find_aps", signature=signature).status_code == 200

    assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 429

    clock[0] += WINDOW

    assert send(ws, "find_aps", signature=signature).status_code == 200
    assert conn.wire[-2:] == ["scanall\n", "scanall\n"]


def test_an_intent_refused_for_its_fields_still_counts_against_the_limit(ws, clock):  # noqa: F811
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    for _ in range(LIMIT):
        assert send(ws, "find_aps").status_code == 400

    assert send(ws, "find_aps", signature=signature).status_code == 429
    assert conn.wire == []


def test_stop_all_takes_nothing_from_the_limit(ws, clock):  # noqa: F811
    conn = ws.board()
    ws.start()
    for _ in range(LIMIT - 1):
        assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    for _ in range(3):
        assert send(ws, "stop_all").status_code == 200

    assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    assert conn.wire[-4:] == ["stopscan\n"] * 3 + ["scanap\n"]


def records(ws):
    return [{name: value for name, value in details.items() if name != "ip"}
            for action, details in ws.audit.records if action == "broadcast_intent"]


def test_each_board_an_intent_went_to_is_recorded_once_with_its_lines(ws):
    marauder_and_flipper(ws)

    assert send(ws, "deauth_all", signature=shown(ws, "deauth_all"),
                confirm=True).status_code == 200

    assert records(ws) == [{
        "command": "select -a all ; attack -t deauth", "user": "admin", "port": "COM7",
        "verb": "deauth_all", "label": "Deauth All", "offensive": True, "status": "sent",
        "written": 2, "of": 2, "boards": 1}]


def test_a_safe_intent_is_recorded_for_every_board_as_not_offensive(ws):
    ws.board("COM7")
    ws.board("COM8", "ghost-esp")
    ws.start()

    assert send(ws, "find_aps", signature=shown(ws, "find_aps")).status_code == 200

    assert [(record["port"], record["command"], record["offensive"], record["boards"])
            for record in records(ws)] == [
        ("COM7", "scanall", False, 2), ("COM8", "scanap", False, 2)]


def test_an_intent_that_wrote_nothing_is_not_recorded(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    signature = shown(ws, "deauth_all")

    asked = send(ws, "deauth_all", signature=signature)
    changed = send(ws, "deauth_all", signature="another", confirm=True)
    com8.emit(PROMPT_LINE)
    gated = send(ws, "deauth_all", signature=shown(ws, "deauth_all"), confirm=True)
    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        held = send(ws, "find_aps", ports=["COM7"], signature=shown(ws, "find_aps", ports="COM7"))

    assert (asked.status_code, changed.get_json(), gated.get_json()["gated"]) == (
        403, {"error": CHANGED}, True)
    assert (changed.status_code, gated.status_code, held.status_code) == (409, 409, 200)
    assert (held.get_json()["skipped"], held.get_json()["results"][0]["status"]) == (1, "skipped")
    assert (com7.wire, com8.wire, records(ws)) == ([], [], [])


def test_a_board_written_to_is_recorded_after_a_board_that_was_sent_nothing(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    signature = shown(ws, "find_aps")

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        answer = send(ws, "find_aps", signature=signature)

    assert [result["status"] for result in answer.get_json()["results"]] == ["skipped", "sent"]
    assert (com7.wire, com8.wire) == ([], ["scanall\n"])
    assert [(record["port"], record["command"]) for record in records(ws)] == [("COM8", "scanall")]
    assert records(ws)[0]["boards"] == 1, "the board that was sent nothing is not counted"


def test_a_board_written_to_is_recorded_after_a_board_that_was_cut_off(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    signature = shown(ws, "deauth_all")
    swap_after_first_line(ws, com7)

    answer = send(ws, "deauth_all", signature=signature, confirm=True)

    assert [result["status"] for result in answer.get_json()["results"]] == ["failed", "sent"]
    assert com8.wire == ["select -a all\n", "attack -t deauth\n"]
    assert [(record["port"], record["command"], record["status"]) for record in records(ws)] == [
        ("COM7", "select -a all", "failed"), ("COM8", "select -a all ; attack -t deauth", "sent")]


def test_a_board_left_out_of_an_intent_is_not_recorded(ws):
    ws.board("COM7")
    ws.board("COM8")
    ws.start()

    with reported_flashing(ws.engine, "COM8"):
        send(ws, "stop_all")

    assert [record["port"] for record in records(ws)] == ["COM7"]


def test_a_board_cut_off_part_way_is_recorded_with_only_the_lines_that_went(ws):
    conn = ws.board()
    ws.start()
    signature = shown(ws, "deauth_all")
    swap_after_first_line(ws, conn)

    answer = send(ws, "deauth_all", signature=signature, confirm=True)

    body = answer.get_json()
    assert (body["sent"], body["failed"], body["unknown"]) == (0, 1, 0)
    [result] = body["results"]
    assert (result["status"], result["written"], result["of"]) == ("failed", 1, 2)
    assert conn.wire == ["select -a all\n"]
    [record] = records(ws)
    assert (record["command"], record["status"], record["written"], record["of"]) == (
        "select -a all", "failed", 1, 2)
    assert record["offensive"] is False, "only the selection went, and it transmits nothing"
    assert "not_known" not in record


def swap_after(ws, conn, count):
    """Once *count* lines were written to *conn*, the board on its port is unplugged and another
    one connected in its place."""
    original, seen = conn.write, []

    def write(text):
        original(text)
        seen.append(text)
        if len(seen) == count:
            conn.write = original
            ws.dm.close_connection(conn.port)
            ws.dm.open_connection(conn.port, owner="web")
    conn.write = write


@pytest.mark.parametrize("first, second", [
    ("select -a all", "randapmac"), ("randapmac", "select -a all")],
    ids=["the last that went", "the first that went"])
def test_lines_that_went_transmit_when_one_of_them_does_on_the_board_s_own_firmware(
        ws, monkeypatch, first, second):
    # Marauder's own list of commands calls randapmac lab-only. Its words alone do not say so.
    monkeypatch.setitem(marauder.BROADCAST_CAPABILITIES, BroadcastVerb.DEAUTH_ALL,
                        ((first, second), "attack -t deauth"))
    conn = ws.board()
    ws.start()
    signature = shown(ws, "deauth_all")
    swap_after(ws, conn, 2)

    send(ws, "deauth_all", signature=signature, confirm=True)

    assert conn.wire == [first + "\n", second + "\n"]
    [record] = records(ws)
    assert (record["command"], record["written"]) == (f"{first} ; {second}", 2)
    assert record["offensive"] is True


def test_an_attack_whose_lines_read_safe_is_recorded_as_transmitting_once_it_all_went(
        ws, monkeypatch):
    # Deauth All is lab-only whatever its lines say.
    monkeypatch.setitem(marauder.BROADCAST_CAPABILITIES, BroadcastVerb.DEAUTH_ALL,
                        ((), "stopscan"))
    ws.board()
    ws.start()

    send(ws, "deauth_all", signature=shown(ws, "deauth_all"), confirm=True)

    [record] = records(ws)
    assert (record["command"], record["status"], record["offensive"]) == ("stopscan", "sent", True)


def test_a_board_whose_write_was_not_seen_to_end_is_recorded_as_not_known(ws, monkeypatch):
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    release, started = hold_writes(conn, monkeypatch)
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    try:
        send(ws, "find_aps", signature=signature)
    finally:
        release.set()
        for thread in started:
            thread.join()

    assert records(ws) == [{
        "command": "", "not_known": "scanall", "user": "admin", "port": "COM7",
        "verb": "find_aps", "label": "Find APs", "offensive": False, "status": "unknown",
        "written": 0, "of": 1, "boards": 1}]


@pytest.mark.parametrize("fail, command, not_known", [
    (None, "channel -s 6 ; join -a 3 -p [removed]", None),
    (fail_every_line, "", "channel -s 6 ; join -a 3 -p [removed]"),
    (fail_after_first_line, "channel -s 6", "join -a 3 -p [removed]"),
], ids=["every line went", "at the first line", "at the second line"])
def test_a_password_in_an_intent_s_lines_is_left_out_of_the_record(
        ws, monkeypatch, fail, command, not_known):
    # No intent sends a password today. One that does is recorded without it, also when it is
    # not the first line.
    monkeypatch.setitem(marauder.BROADCAST_CAPABILITIES, BroadcastVerb.FIND_APS,
                        (("channel -s 6",), "join -a 3 -p hunter2"))
    conn = ws.board()
    ws.start()
    signature = shown(ws, "find_aps")
    if fail:
        fail(conn, OSError("The port went away"))

    answer = send(ws, "find_aps", signature=signature, confirm=True)

    assert answer.status_code == 200
    [record] = records(ws)
    assert (record["command"], record.get("not_known"), record["secret_removed"]) == (
        command, not_known, True)
    assert "hunter2" not in str(ws.audit.records)


def test_a_record_with_no_password_says_none_was_left_out(ws):
    ws.board()
    ws.start()

    send(ws, "find_aps", signature=shown(ws, "find_aps"))

    [record] = records(ws)
    assert "secret_removed" not in record


def test_lines_that_may_have_gone_are_judged_as_if_they_did(ws, monkeypatch):
    conn = ws.board()
    ws.start()
    signature = shown(ws, "deauth_all")
    fail_after_first_line(conn, OSError("The port went away"))

    answer = send(ws, "deauth_all", signature=signature, confirm=True)

    assert answer.get_json()["unknown"] == 1
    [record] = records(ws)
    assert (record["command"], record["not_known"]) == ("select -a all", "attack -t deauth")
    assert (record["status"], record["written"], record["of"]) == ("unknown", 1, 2)
    assert record["offensive"] is True


def test_stop_all_is_recorded_as_not_offensive(ws):
    ws.board("COM9", "lxveos")
    ws.start()

    send(ws, "stop_all")

    [record] = records(ws)
    assert (record["command"], record["offensive"], record["status"]) == (
        "evilportal stop ; badble stop ; disarm", False, "sent")


def test_an_intent_reaches_the_apps_activity_log_with_its_lines_cut_at_its_limit(
        ws, monkeypatch, tmp_path):
    lines = tuple(f"list -a lab-network-{number:02d}-" + "x" * 40 for number in range(40))
    monkeypatch.setitem(marauder.BROADCAST_CAPABILITIES, BroadcastVerb.FIND_APS,
                        (lines, "scanall"))
    ws.board("COM7")
    ws.audit = AuditTrail(tmp_path / "audit-trail.jsonl")
    ws.start()

    assert send(ws, "find_aps", signature=shown(ws, "find_aps")).status_code == 200

    command = " ; ".join((*lines, "scanall"))
    assert len(command) > 2000
    assert [(entry.action, entry.details) for entry in ws.audit.entries] == [(
        "broadcast_intent", {
            "ip": "127.0.0.1", "command": command[:2000] + " [cut]", "user": "admin",
            "port": "COM7", "verb": "find_aps", "label": "Find APs", "offensive": False,
            "status": "sent", "written": 41, "of": 41, "boards": 1})]
    assert ws.audit.verify_integrity() == (True, -1)


def test_an_intent_is_not_put_into_a_macro_being_recorded(ws, tmp_path):
    # A macro is one board's commands. An intent is lines that differ from board to board.
    conn = ws.board()
    recorder = MacroRecorder(macros_dir=tmp_path / "macros")
    recorder.start_recording("COM7")
    ws.start(macro_recorder=recorder)
    assert ws.post("/api/command", {"port": "COM7", "command": "scanap"}).status_code == 200
    assert recorder.recording_status()["steps"] == 1, "a typed command is recorded"

    assert send(ws, "find_aps", signature=shown(ws, "find_aps")).status_code == 200
    assert send(ws, "stop_all").status_code == 200

    assert conn.wire == ["scanap\n", "scanall\n", "stopscan\n"]
    assert recorder.recording_status()["steps"] == 1


def test_an_intent_in_a_window_with_no_device_layer_says_so(ws):
    conn = ws.board()
    ws.start(hub=False)

    answer = send(ws, "stop_all")

    assert (answer.status_code, answer.get_json()) == (
        503, {"error": "The device layer is not running in this window."})
    assert conn.wire == []
