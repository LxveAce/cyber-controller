"""A Dead Man's Switch prompt read while the board runs something that prints what other
devices send is in doubt.

A board at its gate runs nothing on the air: the gate runs before the radios (deadmans-switch
863bf3a, SPEC.md:37-39). A running evil portal prints what its visitors typed. So when the
prompt comes from a board the app saw start such a thing, a name may have written it.

Every line here is a line as the app's reader cuts it from what the firmware prints.
"""
from __future__ import annotations

import logging
import threading
import types

import pytest

pytest.importorskip("flask")

from src.core.broadcast import AT_GATE, BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import REFUSED, GateWatch
from src.core.device_manager import Origin, PortGated, Stop
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from tests.support.sim_gate import CONFIRM, PROMPT, wrong_line
from tests.test_broadcast import _Bus, bench  # noqa: F401
from tests.test_gate_lifted_by_output import ROW
from tests.test_web_arm import (  # noqa: F401
    CODE,
    KEYBOARD_UP,
    PORTAL_UP,
    _creds,
    safety_settings,
    step,
    waits,
    ws,
)
from tests.test_web_send_gate import (  # noqa: F401
    _gate_board,
    rig,
    settings,
    socket_handlers,
)

PORTAL = "the evil portal"


class Air:
    """The air rule of a port, handed in: what it names now, and the ports it was asked about."""

    def __init__(self, *names: str) -> None:
        self.names = names
        self.asked: list[str] = []

    def __call__(self, port: str) -> tuple[str, ...]:
        self.asked.append(port)
        return self.names


@pytest.mark.parametrize("line", [PROMPT, wrong_line(1), CONFIRM],
                         ids=["prompt", "refusal", "erase question"])
def test_a_gate_read_while_the_air_rule_names_something_is_not_sure(line):
    air = Air(PORTAL)
    watch = GateWatch("COM7", air=air)

    watch.feed(line)

    assert (watch.gated, watch.sure, watch.doubt) == (True, False, (PORTAL,))
    assert air.asked == ["COM7"]


def test_a_gate_read_while_the_air_rule_names_nothing_is_sure():
    watch = GateWatch("COM7", air=Air())

    watch.feed(PROMPT)

    assert (watch.gated, watch.sure, watch.doubt) == (True, True, ())


def test_a_new_watch_is_sure_of_nothing_it_has_not_seen():
    assert (GateWatch("COM7").sure, GateWatch("COM7").doubt) == (True, ())


def test_with_no_air_rule_ready_the_watch_takes_nothing_known_and_is_sure():
    watch = GateWatch("COM7")

    watch.feed(PROMPT)

    assert (watch.gated, watch.sure, watch.doubt) == (True, True, ())


def test_a_later_prompt_asks_again_and_a_line_that_is_not_the_gate_asks_nothing():
    air = Air(PORTAL)
    watch = GateWatch("COM7", air=air)
    watch.feed(PROMPT)
    air.names = ()

    watch.feed("SM>{}")
    assert watch.doubt == (PORTAL,) and air.asked == ["COM7"]
    watch.feed(PROMPT)
    assert (watch.sure, watch.doubt) == (True, ())
    air.names = (PORTAL,)
    watch.feed(wrong_line(1))
    assert (watch.sure, watch.doubt) == (False, (PORTAL,))


def test_a_lifted_gate_keeps_no_doubt():
    watch = GateWatch("COM7", air=Air(PORTAL))
    watch.feed(PROMPT)

    watch.feed(ROW)

    assert (watch.gated, watch.sure, watch.doubt) == (False, True, ())


def test_a_board_seen_running_its_portal_shows_a_prompt_in_doubt(ws):  # noqa: F811
    board = ws.lxveos()
    other = ws.lxveos("COM8")
    ws.start()
    board.emit(PORTAL_UP)

    board.emit(PROMPT)
    other.emit(PROMPT)

    assert (ws.dm.gate("COM7").sure, ws.dm.gate("COM7").doubt) == (False, (PORTAL,))
    assert (ws.dm.gate("COM8").sure, ws.dm.gate("COM8").doubt) == (True, ())


def test_an_attack_that_prints_nothing_from_the_air_leaves_the_gate_sure(ws):  # noqa: F811
    # The BLE keyboard prints no name it hears (lxveos.py, PRINTS_FROM_AIR).
    board = ws.lxveos()
    ws.start()
    board.emit(KEYBOARD_UP)

    board.emit(PROMPT)

    assert ws.dm.get_device("COM7").seen_running == ("the BLE keyboard",)
    assert (ws.dm.gate("COM7").sure, ws.dm.gate("COM7").doubt) == (True, ())


def test_a_line_read_after_the_board_was_removed_finds_nothing_known(ws):  # noqa: F811
    board = ws.lxveos()
    board.emit(PORTAL_UP)
    watch = ws.dm._wires["COM7"].watch
    ws.dm.remove_device("COM7")

    watch.feed(PROMPT)

    assert (watch.gated, watch.sure) == (True, True)


def test_the_watch_does_not_wait_for_the_registry_to_ask_the_air_rule(ws):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    board.emit(PORTAL_UP)
    fed = threading.Thread(target=ws.dm._wires["COM7"].watch.feed, args=(PROMPT,))

    with ws.dm._lock:
        fed.start()
        fed.join(60)   # a limit only as a way to fail: the feed takes no lock of the registry
        assert not fed.is_alive(), "the prompt waited for the registry"

    assert ws.dm.gate("COM7").doubt == (PORTAL,)


# -- nothing goes into a gate in doubt on the app's own judgment, a stop neither ---------------

STOP_LINES = ["evilportal stop\n", "badble stop\n", "disarm\n"]


def portal_then_prompt(workspace, port="COM7", silent=False):
    """An LxveOS board the app saw start its portal, which then prints the gate's prompt. A
    *silent* board answers nothing more, as a board at its gate would."""
    board = workspace.lxveos(port)
    board.emit(PORTAL_UP)
    board.silent = silent
    board.emit(PROMPT)
    del board.wire[:]
    return board


def stop_all(workspace):
    answer = workspace.post("/api/broadcast/intent", {"verb": "stop_all"})
    assert answer.status_code == 200
    return answer.get_json()


@pytest.mark.parametrize("silent", [False, True], ids=["portal answers", "says nothing"])
def test_stop_all_writes_nothing_into_a_gate_in_doubt_or_a_sure_one(ws, silent):  # noqa: F811
    doubted = portal_then_prompt(ws, silent=silent)
    sure = ws.board("COM8", "marauder")
    other = ws.board("COM9", "marauder")
    ws.start()
    sure.emit(PROMPT)

    sent = stop_all(ws)

    assert (doubted.wire, sure.wire, other.wire) == ([], [], ["stopscan\n"])
    assert [(r["port"], r["written"]) for r in sent["results"]] == [("COM7", 0), ("COM9", 1)]
    assert sent["skipped_boards"] == [{"port": "COM8", "firmware": "marauder",
                                       "reason": "waiting at its Dead Man's Switch prompt"}]


def test_only_stop_all_plans_a_gate_in_doubt_and_no_plan_a_sure_gate(ws):  # noqa: F811
    # STOP ALL plans it, so that its account says why that board got nothing. It is held back
    # at the send.
    portal_then_prompt(ws)
    sure = ws.board("COM8", "marauder")
    ws.start()
    sure.emit(PROMPT)

    stops = ws.hub.broadcast.plan(BroadcastVerb.STOP_ALL)
    scans = ws.hub.broadcast.plan(BroadcastVerb.FIND_APS)

    assert [c.port for c in stops.concrete] == ["COM7"]
    assert stops.skipped == [("COM8", "marauder", AT_GATE)]
    assert scans.concrete == []
    assert scans.skipped == [("COM7", "lxveos", AT_GATE), ("COM8", "marauder", AT_GATE)]


def test_a_typed_stop_and_another_intent_are_refused_at_a_gate_in_doubt(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    typed = ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})
    scan = ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})

    assert (typed.status_code, scan.status_code) == (409, 409)
    assert scan.get_json()["ports"] == ["COM7"]
    assert board.wire == []


def test_a_stop_through_the_manager_passes_no_gate_on_its_own(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    sure = ws.board("COM8", "marauder")
    sure.emit(PROMPT)

    stopping, at_sure = Stop(), Stop()
    with pytest.raises(PortGated) as held:
        ws.dm.send_text("COM7", "evilportal stop", origin=Origin.PERSON, stop=stopping)
    with pytest.raises(PortGated):
        ws.dm.send_interrupt("COM7", 3, origin=Origin.PERSON, stop=Stop())
    with pytest.raises(PortGated):
        ws.dm.send_text("COM8", "stopscan", origin=Origin.PERSON, stop=at_sure)

    assert str(held.value) == REFUSED_IN_DOUBT
    assert (stopping.held, at_sure.held) == ((PORTAL,), ())
    assert (board.wire, sure.wire) == ([], [])


# -- what a stop held back says ----------------------------------------------------------------

def in_doubt(port: str, names: str) -> str:
    """What a person is told first of a gate in doubt."""
    return (f"{port} printed the Dead Man's Switch prompt while it was running {names}, which "
            f"prints what other devices send. A device nearby may have sent that prompt as a "
            f"name, or {port} may be at its gate. The app cannot tell, so it sends {port} "
            "nothing: at a real gate every line counts as a wrong password, and the gate erases "
            "the board after 2 by default, or as few as 1 wrong ones.")


def taken_away(port: str) -> str:
    """And last."""
    return (f"The app takes the gate away by itself when {port} prints a line that is not one "
            f"of the gate's own. Until then, unplug {port} to stop it.")


def held_in_doubt(port: str, names: str) -> str:
    return (f"{in_doubt(port, names)} So the stop was NOT sent to {port}, and it may still be "
            f"transmitting. {taken_away(port)}")


HELD = held_in_doubt("COM7", PORTAL)


def test_stop_all_held_back_at_a_gate_in_doubt_says_what_it_would_cost(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    result = stop_all(ws)["results"][0]

    assert board.wire == []
    assert (result["status"], result["written"], result["detail"]) == ("held", 0, HELD)


# -- a request carries no yes: one that still says anyway is served as if it did not ----------

@pytest.mark.parametrize("anyway", [[], ["COM99"], ["COM7"], "COM7", True],
                         ids=["none", "a port not known", "the board", "one name", "a yes"])
def test_stop_all_that_still_says_anyway_stops_every_other_board_and_holds_the_doubted_one(
        ws, anyway):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    other = ws.board("COM9", "marauder")
    ws.start()

    for _press in range(2):
        answer = ws.post("/api/broadcast/intent", {"verb": "stop_all", "anyway": anyway})
        assert answer.status_code == 200
        assert [(r["port"], r["status"]) for r in answer.get_json()["results"]] == [
            ("COM7", "held"), ("COM9", "sent")]

    assert (board.wire, other.wire) == ([], ["stopscan\n", "stopscan\n"])


def test_another_intent_that_says_anyway_is_refused_at_a_gate_in_doubt_as_before(
        ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    answer = ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "anyway": ["COM7"],
        "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})

    assert (answer.status_code, answer.get_json()["ports"]) == (409, ["COM7"])
    assert board.wire == []


# -- STOP ALL still goes to every other board, and its counts say which board got nothing -------

COUNTS = ("sent", "held", "failed", "unknown", "already_stopping", "skipped")


def test_stop_all_counts_a_board_held_back_apart_from_those_it_stopped(ws):  # noqa: F811
    portal_then_prompt(ws, silent=True)
    sure = ws.board("COM8", "marauder")
    other = ws.board("COM9", "marauder")
    ws.start()
    sure.emit(PROMPT)

    listed = {intent["verb"]: intent
              for intent in ws.client.get("/api/broadcast/intents").get_json()}["stop_all"]
    sent = stop_all(ws)

    # ready: the boards STOP ALL goes to as things stand; held: those a gate in doubt holds back.
    assert (listed["ready"], listed["held"]) == (1, 1)
    assert other.wire == ["stopscan\n"]
    assert [sent[count] for count in COUNTS] == [1, 1, 0, 0, 0, 1]


def test_the_summary_of_stop_all_counts_a_board_held_back(bench):  # noqa: F811
    bench.dm._prints_from_air = lambda port: ("its Sub-GHz chat",)
    bench.plug("COM4", "flipper").prints(PROMPT)
    bench.plug("COM5", "marauder")
    bus = _Bus()
    engine = BroadcastEngine(bench.dm, bus)

    engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert [payload for topic, payload in bus.events if topic == "broadcast.completed"] == [{
        "verb": "stop_all", "label": "STOP ALL", "sent": 1, "held": 1, "failed": 0,
        "unknown": 0, "skipped": 0}]


def test_another_intent_meeting_a_gate_in_doubt_after_its_plan_failed_and_was_not_held(
        ws):  # noqa: F811
    board = ws.lxveos()
    board.emit(PORTAL_UP)
    board.silent = True
    ws.start()
    plan = ws.hub.broadcast.plan(BroadcastVerb.FIND_APS)
    board.emit(PROMPT)

    result, = ws.hub.broadcast.dispatch(plan, confirmed=True, origin=Origin.PERSON)

    assert (result.status, result.written, result.detail) == ("failed", 0, REFUSED_IN_DOUBT)


def test_a_stop_held_back_after_its_first_line_went_says_what_went(ws):  # noqa: F811
    # The board prints the prompt in answer to the first line: the rest is held back there.
    board = ws.lxveos()
    board.emit(PORTAL_UP)
    del board.wire[:]
    board.answer = lambda text: [PROMPT]
    ws.start()

    result = stop_all(ws)["results"][0]

    assert board.wire == ["evilportal stop\n"]
    assert (result["status"], result["written"]) == ("failed", 1)
    assert result["detail"] == (
        f"1 of 3 commands went to COM7. The next was not sent: {REFUSED_IN_DOUBT} The rest were "
        "not sent.")


def test_a_one_line_stop_is_held_back_at_a_gate_in_doubt_too(ws):  # noqa: F811
    ws.dm._prints_from_air = lambda port: ("its scan", "its sniffer")
    board = ws.board("COM8", "marauder")
    ws.start()
    board.emit(PROMPT)

    held = stop_all(ws)["results"][0]

    assert board.wire == []
    assert held["detail"] == held_in_doubt("COM8", "its scan and its sniffer")


def test_a_stop_that_met_no_gate_says_nothing_of_one(ws):  # noqa: F811
    board = ws.lxveos()
    board.emit(PORTAL_UP)
    ws.start()

    result = stop_all(ws)["results"][0]

    assert board.wire[-3:] == STOP_LINES
    assert (result["status"], result["detail"]) == ("sent", "")


# -- every other write to a gate in doubt is refused, in words that say the doubt --------------

REFUSED_IN_DOUBT = f"{in_doubt('COM7', PORTAL)} {taken_away('COM7')}"
REFUSED_AT_GATE = ("COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock "
                   "the board first.")


def test_a_refusal_names_each_thing_the_board_was_running():
    refused = PortGated("COM7", doubt=(PORTAL, "the karma access point"))

    assert str(refused).startswith(
        "COM7 printed the Dead Man's Switch prompt while it was running the evil portal and the "
        "karma access point, which prints what other devices send.")


def typed(workspace, command, **fields):
    return workspace.post("/api/command", {"port": "COM7", "command": command, **fields})


def test_a_typed_stop_to_a_gate_in_doubt_is_refused_in_words_that_say_the_doubt(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    answer = typed(ws, "evilportal stop")

    assert answer.status_code == 409
    assert (answer.get_json()["error"], answer.get_json()["gated"]) == (REFUSED_IN_DOUBT, True)
    assert answer.get_json()["gate"]["why"] == REFUSED_IN_DOUBT
    assert board.wire == []


@pytest.mark.parametrize("yes", [True, "true", 1], ids=["a yes", "a string", "a number"])
def test_a_typed_line_that_still_says_anyway_is_refused_at_a_gate_in_doubt(
        ws, yes):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    answers = [typed(ws, "evilportal stop", anyway=yes) for _press in range(3)]

    assert [(a.status_code, a.get_json()["error"]) for a in answers] == [
        (409, REFUSED_IN_DOUBT)] * 3
    assert board.wire == []


def test_a_line_typed_in_the_terminal_that_says_anyway_is_refused_too(  # noqa: F811
        rig, socket_handlers, monkeypatch):  # noqa: F811
    rig.dm._prints_from_air = lambda port: ("its scan",)
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT)
    handler = socket_handlers["send_command"]

    for _press in range(3):
        said = rig.socket(handler, {"port": "COM7", "command": "stopscan", "anyway": True},
                          monkeypatch)
        assert said[-1][1]["line"].endswith("Until then, unplug COM7 to stop it.]")

    assert conn.wire == []


def test_a_routing_rule_s_line_to_a_gate_in_doubt_is_refused(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    assert ws.hub._route("COM7", "evilportal stop") == REFUSED_IN_DOUBT
    assert board.wire == []


def test_a_sure_gate_keeps_its_words(ws):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    board.emit(PROMPT)

    answer = ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_AT_GATE)
    with pytest.raises(PortGated, match="^COM7 is waiting at its Dead Man's Switch prompt"):
        ws.dm.send_text("COM7", "stopscan", origin=Origin.PERSON)


# -- what the routes give about a gate carries the doubt ---------------------------------------

def test_the_body_of_a_gate_says_whether_the_app_is_sure_of_it_and_why_not(ws):  # noqa: F811
    portal_then_prompt(ws)
    sure = ws.lxveos("COM8")
    ws.start()
    sure.emit(PROMPT)

    gates = ws.client.get("/api/safety-state").get_json()["gates"]
    refused = ws.post("/api/command", {"port": "COM7", "command": "status"}).get_json()

    assert [(g["port"], g["sure"], g["why"]) for g in gates] == [
        ("COM7", False, REFUSED_IN_DOUBT), ("COM8", True, "")]
    assert (refused["gate"]["sure"], refused["gate"]["why"]) == (False, REFUSED_IN_DOUBT)


def test_no_request_says_a_board_is_not_at_its_gate_and_its_body_offers_nothing(
        ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    gate = ws.client.get("/api/safety-state").get_json()["gates"][0]
    answer = ws.post("/api/device/not-at-gate", {"port": "COM7", "token": "x"})

    assert gate == {"port": "COM7", "prompt": PROMPT, "notice": "", "attempts_left": None,
                    "erase_asked": False, "sure": False, "why": REFUSED_IN_DOUBT}
    assert answer.status_code == 404
    assert ws.dm.gate("COM7") is not None and board.wire == []
    assert stop_all(ws)["results"][0]["status"] == "held"


def comes_back(board) -> None:
    """The serial link of *board* drops and comes back on the same connection, with no line
    read: a board on its chip's own USB that restarted prints its prompt before the port is
    open again (GateInput_serial.cpp:128-131)."""
    board.lose()
    board.is_connected = True
    board._now(ConnectionState.CONNECTED)


def test_a_gate_in_doubt_whose_link_dropped_and_came_back_is_a_gate_with_nothing_known(
        ws):  # noqa: F811
    # A board that restarted is the one case where a prompt read before may now be real.
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    comes_back(board)
    gate = ws.client.get("/api/safety-state").get_json()["gates"][0]
    typed_in = typed(ws, "evilportal stop").get_json()
    plan = ws.hub.broadcast.plan(BroadcastVerb.STOP_ALL)

    assert (gate["port"], gate["sure"], gate["why"]) == ("COM7", True, "")
    assert typed_in["error"] == REFUSED_AT_GATE
    assert plan.skipped == [("COM7", "lxveos", AT_GATE)] and not plan.concrete
    assert board.wire == []


def test_a_gate_whose_link_came_back_is_asked_again_when_it_shows_again(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    comes_back(board)
    board.emit(PORTAL_UP)

    board.emit(PROMPT)

    assert ws.dm.gate("COM7").doubt == (PORTAL,)


def test_a_gate_that_refused_the_person_s_unlock_is_not_in_doubt():
    watch = GateWatch("COM7", air=Air(PORTAL))
    watch.feed(PROMPT)

    said = watch.unlock("guess", lambda line: watch.feed(wrong_line(1)), timeout=0)

    assert said == REFUSED
    assert (watch.gated, watch.sure, watch.doubt, watch.attempts_left) == (True, True, (), 1)


@pytest.mark.parametrize("line", [wrong_line(1), "suicide-gate: locked for 0s."],
                         ids=["attempts left", "locked"])
def test_a_refusal_with_no_unlock_waiting_is_still_in_doubt(line):
    # Only the gate's answer to a line the person sent through its form says it is real. A
    # name can write a refusal too.
    watch = GateWatch("COM7", air=Air(PORTAL))
    watch.feed(PROMPT)

    watch.feed(line)

    assert (watch.gated, watch.doubt) == (True, (PORTAL,))


@pytest.mark.parametrize("line", [PROMPT, CONFIRM], ids=["prompt", "erase question"])
def test_another_line_of_the_gate_while_an_unlock_waits_leaves_it_in_doubt(line):
    # The gate prints its prompt once a boot (BootGate.cpp:210), and asks to confirm an erase
    # only after a line that begins with wipe or sm_, never after one that begins with unlock
    # (GateInput_serial.cpp:305-328). Neither answers the line the form sent.
    watch = GateWatch("COM7", air=Air(PORTAL))
    watch.feed(PROMPT)

    watch.unlock("guess", lambda sent: watch.feed(line), timeout=0)

    assert (watch.gated, watch.doubt) == (True, (PORTAL,))


def test_the_body_of_a_gate_in_doubt_that_refused_an_unlock_says_the_attempts_left(
        rig, monkeypatch):  # noqa: F811
    rig.dm._prints_from_air = lambda port: ("its scan",)
    conn = _gate_board(rig, monkeypatch)
    in_doubt_before = rig.dm.gate("COM7").doubt

    body = rig.post("/api/device/gate-unlock", {"port": "COM7", "password": "guess"}).get_json()

    assert in_doubt_before == ("its scan",)
    assert body["status"] == "refused"
    assert (body["gate"]["sure"], body["gate"]["why"], body["gate"]["attempts_left"]) == (
        True, "", 4)
    assert conn.board.attempts_spent == 1


def test_the_gate_of_a_node_behind_a_gateway_in_doubt_names_the_gateway(ws):  # noqa: F811
    # A node link writes through its gateway's port, so the gateway's gate is the node's too.
    gateway = portal_then_prompt(ws, silent=True)
    link = types.SimpleNamespace(port="node:9", gateway_port="COM7", is_connected=True, wire=[])
    link.write = link.wire.append
    ws.dm.attach_connection(Device(port="node:9", firmware="node"), link)
    ws.start()

    gates = ws.client.get("/api/safety-state").get_json()["gates"]
    typed_in = ws.post("/api/command", {"port": "node:9", "command": "status"}).get_json()

    assert [(gate["port"], gate["sure"], gate["why"]) for gate in gates] == [
        ("COM7", False, REFUSED_IN_DOUBT), ("node:9", False, REFUSED_IN_DOUBT)]
    assert (typed_in["error"], typed_in["gate"]["port"]) == (REFUSED_IN_DOUBT, "node:9")
    with pytest.raises(PortGated, match="^COM7 printed"):
        ws.dm.send_text("node:9", "status", origin=Origin.PERSON)
    assert (link.wire, gateway.wire) == ([], [])


def test_a_broadcast_refused_at_a_gate_carries_each_gate_s_body(ws):  # noqa: F811
    portal_then_prompt(ws, silent=True)
    sure = ws.board("COM8", "marauder")
    ws.start()
    sure.emit(PROMPT)

    typed_out = ws.post("/api/broadcast", {"command": "status", "ports": ["COM7", "COM8"]})
    intent = ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})

    for answer in (typed_out, intent):
        assert answer.status_code == 409
        assert [(g["port"], g["sure"], g["why"]) for g in answer.get_json()["gates"]] == [
            ("COM7", False, REFUSED_IN_DOUBT), ("COM8", True, "")]


# -- a disarm is a stop ------------------------------------------------------------------------

def armed_portal_then_prompt(workspace):
    """An armed LxveOS board runs its portal. A visitor's text prints the gate's prompt, and
    the board says nothing more, as a board at its gate would."""
    board = workspace.lxveos()
    workspace.start()
    step(workspace, "request")
    step(workspace, "confirm", code=CODE)
    board.emit(PORTAL_UP)
    board.silent = True
    board.emit(PROMPT)
    del board.wire[:]
    return board


def test_neither_a_disarm_nor_stop_all_goes_on_its_own_to_a_board_whose_prompt_is_in_doubt(
        ws, waits):  # noqa: F811
    # A board that browned out and came back at its real gate looks the same to the app, and
    # the gate erases it after as few as one wrong line (SPEC.md:143, :175-177).
    board = armed_portal_then_prompt(ws)

    disarmed = step(ws, "disarm")
    stopped = stop_all(ws)

    assert board.wire == []
    assert disarmed.status_code == 409
    assert stopped["results"][0]["written"] == 0


@pytest.mark.parametrize("yes", [None, True, "true"], ids=["no field", "a yes", "a string"])
def test_a_disarm_held_back_says_so_whatever_its_request_carries(ws, waits, yes):  # noqa: F811
    board = armed_portal_then_prompt(ws)
    fields = {} if yes is None else {"anyway": yes}

    answers = [step(ws, "disarm", **fields) for _press in range(3)]

    assert board.wire == []
    assert [(a.status_code, a.get_json()["error"], a.get_json()["gated"]) for a in answers] == [
        (409, HELD, True)] * 3


@pytest.mark.parametrize("name, fields", [
    ("request", {}), ("confirm", {"code": CODE}), ("status", {})])
def test_the_other_steps_of_the_arm_gate_are_refused_at_a_gate_in_doubt(
        ws, waits, name, fields):  # noqa: F811
    board = armed_portal_then_prompt(ws)

    answer = step(ws, name, **fields)

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_IN_DOUBT)
    assert board.wire == []


def test_stop_all_s_presses_are_held_back_at_a_flipper_whose_gate_is_in_doubt(
        bench):  # noqa: F811
    bench.dm._prints_from_air = lambda port: ("its Sub-GHz chat",)
    flipper_board = bench.plug("COM4", "flipper")
    flipper_board.prints(PROMPT)
    engine = BroadcastEngine(bench.dm, _Bus())

    with pytest.raises(PortGated):
        bench.dm.send_interrupt("COM4", 3, origin=Origin.PERSON)
    held, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert flipper_board.wire == []
    assert (held.status, held.written, held.detail) == (
        "held", 0, held_in_doubt("COM4", "its Sub-GHz chat"))


def test_a_disarm_to_a_sure_gate_is_refused_as_before(ws, waits):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    board.emit(PROMPT)

    answer = step(ws, "disarm")

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_AT_GATE)
    assert board.wire == []


def test_a_board_that_prints_a_line_of_the_gate_s_own_stays_held_as_the_words_say(
        ws):  # noqa: F811
    # The held words promise a lift only on a line that is not the gate's own: a name the
    # portal prints can write those lines too.
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    for line in ('SM>{"cmd":"STATUS"}', "suicide-gate: hi", "  "):
        board.emit(line)
        assert stop_all(ws)["results"][0]["status"] == "held"
    board.emit("  user='alice' pass='hunter2'")     # lxveos_cli.c:1944, 3b1c401
    assert stop_all(ws)["results"][0]["status"] == "sent"


def test_a_typed_line_to_a_gate_in_doubt_that_asks_to_confirm_an_erase_is_told_of_the_erase(
        ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    board.emit(CONFIRM)

    answer = typed(ws, "unlock hunter2")

    assert (answer.status_code, answer.get_json()["error"]) == (409, (
        "COM7 is asking for its password to confirm an erase. Nothing was sent. Restart the board "
        "to get its unlock prompt back."))
    assert answer.get_json()["gate"]["why"] == answer.get_json()["error"]
    assert board.wire == []


# -- an air rule that fails leaves the gate shut, and sure -------------------------------------

def air_that_fails(port: str) -> tuple[str, ...]:
    raise KeyError(port)


@pytest.mark.parametrize("line", [PROMPT, wrong_line(1), CONFIRM],
                         ids=["prompt", "refusal", "erase question"])
def test_a_gate_read_while_the_air_rule_fails_is_shut_and_sure_and_said_once(line, caplog):
    watch = GateWatch("COM7", air=air_that_fails)

    with caplog.at_level(logging.ERROR, logger="src.core.deadman_auth"):
        watch.feed(line)
        watch.feed(line)

    assert (watch.gated, watch.sure, watch.doubt, watch.gatings) == (True, True, (), 1)
    assert [r.getMessage() for r in caplog.records] == [
        "the air rule failed for COM7: its gate is taken as one the app is sure of"]


def test_a_board_whose_air_rule_fails_takes_no_line_at_its_prompt(rig):  # noqa: F811
    rig.dm._prints_from_air = air_that_fails
    conn = rig.open()

    conn.emit(PROMPT)

    with pytest.raises(PortGated, match="^COM7 is waiting at its Dead Man's Switch prompt"):
        rig.dm.send_text("COM7", "stopscan", origin=Origin.PERSON)
    assert conn.wire == []
