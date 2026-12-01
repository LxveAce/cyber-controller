"""A Dead Man's Switch prompt read while the board runs something that prints what other
devices send is in doubt.

A board at its gate runs nothing on the air: the gate runs before the radios (deadmans-switch
863bf3a, SPEC.md:37-39). A running evil portal prints what its visitors typed. So when the
prompt comes from a board the app saw start such a thing, a name may have written it.

Every line here is a line as the app's reader cuts it from what the firmware prints.
"""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from src.core.broadcast import AT_GATE, BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import Origin, PortGated, Stop
from src.ui.web.arm_api import NO_ANSWER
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


# -- a stop goes to a gate in doubt, and to no sure gate ---------------------------------------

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
def test_stop_all_goes_to_a_gate_in_doubt_and_not_to_a_sure_one(ws, silent):  # noqa: F811
    doubted = portal_then_prompt(ws, silent=silent)
    sure = ws.board("COM8", "marauder")
    ws.start()
    sure.emit(PROMPT)

    sent = stop_all(ws)

    assert doubted.wire == STOP_LINES
    assert sure.wire == []
    assert [(r["port"], r["status"], r["written"]) for r in sent["results"]] == [
        ("COM7", "sent", 3)]
    assert sent["skipped_boards"] == [{"port": "COM8", "firmware": "marauder",
                                       "reason": "waiting at its Dead Man's Switch prompt"}]


def test_a_plan_leaves_out_only_a_sure_gate(ws):  # noqa: F811
    portal_then_prompt(ws)
    sure = ws.board("COM8", "marauder")
    ws.start()
    sure.emit(PROMPT)

    plan = ws.hub.broadcast.plan(BroadcastVerb.STOP_ALL)

    assert [c.port for c in plan.concrete] == ["COM7"]
    assert plan.skipped == [("COM8", "marauder", AT_GATE)]


def test_a_typed_stop_and_another_intent_are_refused_at_a_gate_in_doubt(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    typed = ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})
    scan = ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})

    assert typed.status_code == 409
    assert scan.status_code == 200
    assert [(r["port"], r["status"], r["written"]) for r in scan.get_json()["results"]] == [
        ("COM7", "failed", 0)]
    assert board.wire == []


def test_a_stop_through_the_manager_passes_only_a_gate_in_doubt(ws):  # noqa: F811
    portal_then_prompt(ws, silent=True)
    sure = ws.board("COM8", "marauder")
    sure.emit(PROMPT)

    stopping = Stop()
    ws.dm.send_text("COM7", "evilportal stop", origin=Origin.PERSON, stop=stopping)
    with pytest.raises(PortGated):
        ws.dm.send_text("COM8", "stopscan", origin=Origin.PERSON, stop=Stop())
    with pytest.raises(PortGated):
        ws.dm.send_text("COM7", "evilportal stop", origin=Origin.PERSON)

    assert stopping.doubt == (PORTAL,)
    assert sure.wire == []


# -- the account of a stop that went to a gate in doubt says so --------------------------------

def went_in_doubt(port: str, names: str, counted: str) -> str:
    return (f"{port} printed the Dead Man's Switch prompt while it was running {names}, which "
            "prints what other devices send. It may not be at its gate, so the stop went to "
            f"it. If it is at its gate, {counted}")


def test_the_account_of_stop_all_to_a_gate_in_doubt_says_what_each_line_may_have_cost(
        ws):  # noqa: F811
    portal_then_prompt(ws, silent=True)
    ws.start()

    result = stop_all(ws)["results"][0]

    assert (result["status"], result["written"]) == ("sent", 3)
    assert result["detail"] == went_in_doubt(
        "COM7", PORTAL, "each of those 3 lines counted as one wrong password.")


def test_the_account_of_a_one_line_stop_says_that_line_may_have_cost_one_password(ws):  # noqa: F811
    ws.dm._prints_from_air = lambda port: ("its scan", "its sniffer")
    board = ws.board("COM8", "marauder")
    ws.start()
    board.emit(PROMPT)

    result = stop_all(ws)["results"][0]

    assert board.wire == ["stopscan\n"]
    assert result["detail"] == went_in_doubt(
        "COM8", "its scan and its sniffer", "that line counted as one wrong password.")


def test_a_stop_that_met_no_gate_says_nothing_of_one(ws):  # noqa: F811
    board = ws.lxveos()
    board.emit(PORTAL_UP)
    ws.start()

    result = stop_all(ws)["results"][0]

    assert board.wire[-3:] == STOP_LINES
    assert (result["status"], result["detail"]) == ("sent", "")


# -- every other write to a gate in doubt is refused, in words that say the doubt --------------

REFUSED_IN_DOUBT = (
    "COM7 printed the Dead Man's Switch prompt while it was running the evil portal, which "
    "prints what other devices send. It may be at its gate, and a line typed there counts as a "
    "wrong password, so nothing was sent. STOP ALL still reaches it. Check the gate to know "
    "more.")
REFUSED_AT_GATE = ("COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock "
                   "the board first.")


def test_a_refusal_names_each_thing_the_board_was_running():
    refused = PortGated("COM7", doubt=(PORTAL, "the karma access point"))

    assert str(refused).startswith(
        "COM7 printed the Dead Man's Switch prompt while it was running the evil portal and the "
        "karma access point, which prints what other devices send.")


@pytest.mark.parametrize("written, counted", [
    (0, "that line counted as one wrong password."),
    (1, "that line counted as one wrong password."),
    (2, "each of those 2 lines counted as one wrong password."),
    (3, "each of those 3 lines counted as one wrong password."),
])
def test_a_stop_s_account_counts_each_line_it_wrote(written, counted):
    assert Stop((PORTAL,)).words("COM7", written) == went_in_doubt("COM7", PORTAL, counted)
    assert Stop().words("COM7", written) == ""


def test_a_typed_stop_to_a_gate_in_doubt_is_refused_in_words_that_say_the_doubt(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    answer = ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})

    assert answer.status_code == 409
    assert (answer.get_json()["error"], answer.get_json()["gated"]) == (REFUSED_IN_DOUBT, True)
    assert board.wire == []


def test_another_intent_s_account_at_a_gate_in_doubt_says_the_doubt(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    answer = ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})

    assert answer.get_json()["results"][0]["detail"] == REFUSED_IN_DOUBT
    assert board.wire == []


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


def test_a_disarm_and_stop_all_reach_an_armed_board_whose_prompt_came_from_its_portal(
        ws, waits):  # noqa: F811
    board = armed_portal_then_prompt(ws)

    disarmed = step(ws, "disarm")
    stopped = stop_all(ws)

    assert board.wire == ["disarm\n", *STOP_LINES]
    assert (disarmed.status_code, disarmed.get_json()["words"]) == (200, " ".join((
        went_in_doubt("COM7", PORTAL, "that line counted as one wrong password."), NO_ANSWER)))
    assert stopped["results"][0]["detail"] == went_in_doubt(
        "COM7", PORTAL, "each of those 3 lines counted as one wrong password.")


@pytest.mark.parametrize("name, fields", [
    ("request", {}), ("confirm", {"code": CODE}), ("status", {})])
def test_the_other_steps_of_the_arm_gate_are_refused_at_a_gate_in_doubt(
        ws, waits, name, fields):  # noqa: F811
    board = armed_portal_then_prompt(ws)

    answer = step(ws, name, **fields)

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_IN_DOUBT)
    assert board.wire == []


def test_stop_all_s_presses_reach_a_flipper_whose_gate_is_in_doubt_and_a_persons_do_not(
        bench):  # noqa: F811
    bench.dm._prints_from_air = lambda port: ("its Sub-GHz chat",)
    flipper_board = bench.plug("COM4", "flipper")
    flipper_board.prints(PROMPT)
    engine = BroadcastEngine(bench.dm, _Bus())

    with pytest.raises(PortGated):
        bench.dm.send_interrupt("COM4", 3, origin=Origin.PERSON)
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert flipper_board.wire == [b"\x03\x03\x03"]
    assert (result.status, result.written) == ("sent", 1)
    assert result.detail.startswith(went_in_doubt(
        "COM4", "its Sub-GHz chat", "that line counted as one wrong password. "))


def test_a_disarm_to_a_sure_gate_is_refused_as_before(ws, waits):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    board.emit(PROMPT)

    answer = step(ws, "disarm")

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_AT_GATE)
    assert board.wire == []
