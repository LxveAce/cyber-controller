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
from src.core.device_manager import Origin, PortGated, SendRefused, Stop
from src.ui.web.arm_api import NO_ANSWER
from tests.support.sim_gate import CONFIRM, PROMPT, wrong_line
from tests.test_broadcast import _Bus, bench  # noqa: F401
from tests.test_gate_lifted_by_output import ROW
from tests.test_web_send_gate import rig, settings, socket_handlers  # noqa: F401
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
    # STOP ALL plans it so that a person can say to send it anyway. It is held back at the send.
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

    stopping = Stop()
    with pytest.raises(PortGated) as held:
        ws.dm.send_text("COM7", "evilportal stop", origin=Origin.PERSON, stop=stopping)
    with pytest.raises(PortGated):
        ws.dm.send_interrupt("COM7", 3, origin=Origin.PERSON, stop=Stop())
    with pytest.raises(PortGated):
        ws.dm.send_text("COM8", "stopscan", origin=Origin.PERSON, stop=Stop())

    assert str(held.value) == REFUSED_IN_DOUBT
    assert stopping.doubt == ()
    assert (board.wire, sure.wire) == ([], [])


# -- a person can send the stop anyway, for that board, knowing the price ----------------------

def held_in_doubt(port: str, names: str, lines: str) -> str:
    return (f"{port} printed the Dead Man's Switch prompt while it was running {names}, which "
            "prints what other devices send. It may be at its gate. There every line the app "
            "sends counts as a wrong password, and the gate erases the board after 2 by default, "
            f"or as few as 1 wrong ones. So the stop was NOT sent to {port}, and it may still be "
            "transmitting. If it prints anything more, the app knows it is not at its gate and "
            f"STOP ALL will reach it. You can also unplug it. Or send the stop anyway: {lines}.")


def went_in_doubt(port: str, names: str, counted: str) -> str:
    return (f"{port} printed the Dead Man's Switch prompt while it was running {names}, which "
            "prints what other devices send. It may not be at its gate, and you said to send it "
            f"anyway. If it is at its gate, {counted}")


HELD = held_in_doubt("COM7", PORTAL, "3 lines")


def stop_all_anyway(workspace, *ports):
    answer = workspace.post("/api/broadcast/intent", {"verb": "stop_all", "anyway": list(ports)})
    assert answer.status_code == 200
    return answer.get_json()


def test_stop_all_held_back_at_a_gate_in_doubt_says_what_it_would_cost(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    result = stop_all(ws)["results"][0]

    assert board.wire == []
    assert (result["status"], result["written"], result["detail"]) == ("held", 0, HELD)


def test_the_same_stop_all_with_a_yes_for_that_board_sends_every_line_and_says_the_cost(
        ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    stop_all(ws)

    result = stop_all_anyway(ws, "COM7")["results"][0]

    assert board.wire == STOP_LINES
    assert (result["status"], result["written"]) == ("sent", 3)
    assert result["detail"] == went_in_doubt(
        "COM7", PORTAL, "each of those 3 lines counted as one wrong password.")


def test_a_yes_the_app_did_not_ask_for_is_asked_first(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    result = stop_all_anyway(ws, "COM7")["results"][0]

    assert board.wire == []
    assert (result["status"], result["detail"]) == ("held", HELD)


def test_a_yes_counts_once(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    stop_all(ws)
    stop_all_anyway(ws, "COM7")
    del board.wire[:]

    result = stop_all_anyway(ws, "COM7")["results"][0]

    assert board.wire == []
    assert (result["status"], result["detail"]) == ("held", HELD)


def test_a_yes_to_words_that_changed_since_is_asked_again(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    stop_all(ws)
    # lxveos_cli.c:2007, as the reader cuts it: the board printed on, then the prompt again.
    board.emit('karma AP up as "Home" — captive login at http://192.168.4.1/ (armed)')
    board.emit(PROMPT)

    result = stop_all_anyway(ws, "COM7")["results"][0]

    assert board.wire == []
    assert (result["status"], result["detail"]) == (
        "held", held_in_doubt("COM7", f"{PORTAL} and the karma access point", "3 lines"))


def test_a_yes_for_one_board_sends_nothing_to_another_in_doubt(ws):  # noqa: F811
    first = portal_then_prompt(ws, silent=True)
    second = portal_then_prompt(ws, "COM8", silent=True)
    ws.start()
    stop_all(ws)

    sent = stop_all_anyway(ws, "COM7")

    assert (first.wire, second.wire) == (STOP_LINES, [])
    assert [(r["port"], r["status"]) for r in sent["results"]] == [
        ("COM7", "sent"), ("COM8", "held")]


def test_a_doubt_that_changed_between_the_yes_and_the_line_holds_the_line_back(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)

    stopping = Stop(anyway=("the karma access point",))
    with pytest.raises(PortGated):
        ws.dm.send_text("COM7", "evilportal stop", origin=Origin.PERSON, stop=stopping)
    went = Stop(anyway=(PORTAL,))
    ws.dm.send_text("COM7", "evilportal stop", origin=Origin.PERSON, stop=went)

    assert (stopping.held, stopping.doubt, went.held, went.doubt) == ((PORTAL,), (), (), (PORTAL,))
    assert board.wire == ["evilportal stop\n"]


@pytest.mark.parametrize("anyway", [[], "COM7", ["COM7", 7], ["COM99"]],
                         ids=["none", "one name", "a number", "a port not known"])
def test_a_yes_that_names_no_known_board_is_refused_and_nothing_is_sent(ws, anyway):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    answer = ws.post("/api/broadcast/intent", {"verb": "stop_all", "anyway": anyway})

    assert answer.status_code == 400
    assert board.wire == []


def test_another_intent_takes_no_yes(ws):  # noqa: F811
    portal_then_prompt(ws, silent=True)
    ws.start()

    answer = ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "anyway": ["COM7"],
        "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})

    assert answer.status_code == 400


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
    sent_anyway = stop_all_anyway(ws, "COM7")

    # ready: the boards STOP ALL goes to as things stand; held: those a gate in doubt holds back.
    assert (listed["ready"], listed["held"]) == (1, 1)
    assert other.wire == ["stopscan\n", "stopscan\n"]
    assert [sent[count] for count in COUNTS] == [1, 1, 0, 0, 0, 1]
    assert [sent_anyway[count] for count in COUNTS] == [2, 0, 0, 0, 0, 1]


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
    assert result["detail"].startswith("1 of 3 commands went to COM7. The next was not sent: ")


def test_a_one_line_stop_is_held_back_at_a_gate_in_doubt_too(ws):  # noqa: F811
    ws.dm._prints_from_air = lambda port: ("its scan", "its sniffer")
    board = ws.board("COM8", "marauder")
    ws.start()
    board.emit(PROMPT)

    held = stop_all(ws)["results"][0]
    sent = stop_all_anyway(ws, "COM8")["results"][0]

    assert board.wire == ["stopscan\n"]
    assert held["detail"] == held_in_doubt("COM8", "its scan and its sniffer", "1 line")
    assert sent["detail"].startswith(went_in_doubt(
        "COM8", "its scan and its sniffer", "that line counted as one wrong password."))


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
    "prints what other devices send. It may be at its gate. There every line the app sends "
    "counts as a wrong password, and the gate erases the board after 2 by default, or as few "
    "as 1 wrong ones. So nothing was sent to COM7. If it prints anything more, the app knows "
    "it is not at its gate.")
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
    assert Stop(doubt=(PORTAL,)).words("COM7", written) == went_in_doubt("COM7", PORTAL, counted)
    assert Stop().words("COM7", written) == ""


def test_a_typed_stop_to_a_gate_in_doubt_is_refused_in_words_that_say_the_doubt(ws):  # noqa: F811
    board = portal_then_prompt(ws)
    ws.start()

    answer = ws.post("/api/command", {"port": "COM7", "command": "evilportal stop"})

    assert answer.status_code == 409
    assert (answer.get_json()["error"], answer.get_json()["gated"]) == (TYPED_IN_DOUBT, True)
    assert answer.get_json()["gate"]["why"] == REFUSED_IN_DOUBT
    assert board.wire == []


# -- a person's own typed line: refused, and sent with a yes for that port ---------------------

TYPED_IN_DOUBT = REFUSED_IN_DOUBT + " Or send this line anyway: 1 line."


def typed(workspace, command, **fields):
    return workspace.post("/api/command", {"port": "COM7", "command": command, **fields})


def test_a_typed_line_to_a_gate_in_doubt_says_its_price_and_how_to_send_it_anyway(
        ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    refused = typed(ws, "evilportal stop")
    sent = typed(ws, "evilportal stop", anyway=True)
    again = typed(ws, "evilportal stop", anyway=True)

    assert (refused.status_code, refused.get_json()["error"]) == (409, TYPED_IN_DOUBT)
    assert (sent.status_code, sent.get_json()["words"]) == (200, went_in_doubt(
        "COM7", PORTAL, "that line counted as one wrong password."))
    assert again.status_code == 409
    assert board.wire == ["evilportal stop\n"]


def test_the_same_typed_line_without_a_yes_is_refused_again(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    typed(ws, "evilportal stop")

    again = typed(ws, "evilportal stop")

    assert (again.status_code, again.get_json()["error"]) == (409, TYPED_IN_DOUBT)
    assert board.wire == []


@pytest.mark.parametrize("yes", ["true", 1], ids=["a string", "a number"])
def test_only_a_literal_yes_sends_a_typed_line_anyway(ws, yes):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    typed(ws, "evilportal stop")

    answer = typed(ws, "evilportal stop", anyway=yes)

    assert answer.status_code == 409
    assert board.wire == []


def test_a_yes_to_one_typed_line_sends_no_other_line(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    typed(ws, "evilportal stop")
    other = typed(ws, "badble stop", anyway=True)
    unasked = typed(ws, "status", anyway=True)

    assert (other.status_code, unasked.status_code) == (409, 409)
    assert board.wire == []


def test_a_yes_spent_on_a_line_that_asks_for_its_danger_first_still_stands(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    typed(ws, "evilportal karma")

    asked = typed(ws, "evilportal karma", anyway=True)
    sent = typed(ws, "evilportal karma", anyway=True, confirm=True)

    assert (asked.status_code, sent.status_code) == (403, 200)
    assert board.wire == ["evilportal karma\n"]


def test_a_yes_does_not_open_a_gate_the_app_is_sure_of(ws):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    board.emit(PROMPT)
    typed(ws, "status")

    answer = typed(ws, "status", anyway=True)

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_AT_GATE)
    assert board.wire == []


def test_a_line_typed_in_the_terminal_goes_with_a_yes_too(  # noqa: F811
        rig, socket_handlers, monkeypatch):  # noqa: F811
    rig.dm._prints_from_air = lambda port: ("its scan",)
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT)
    handler = socket_handlers["send_command"]

    refused = rig.socket(handler, {"port": "COM7", "command": "stopscan"}, monkeypatch)
    sent = rig.socket(handler, {"port": "COM7", "command": "stopscan", "anyway": True},
                      monkeypatch)

    assert conn.wire == ["stopscan\n"]
    assert refused[-1][1]["line"].endswith("Or send this line anyway: 1 line.]")
    assert [data["line"] for _event, data in sent][:2] == ["> stopscan", "[" + (
        "COM7 printed the Dead Man's Switch prompt while it was running its scan, which prints "
        "what other devices send. It may not be at its gate, and you said to send it anyway. If "
        "it is at its gate, that line counted as one wrong password.]")]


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


def test_a_stop_that_wrote_nothing_keeps_no_doubt(rig):  # noqa: F811
    # A board with no text command channel takes no line, so no line counted at its gate.
    rig.dm._prints_from_air = lambda port: ("its jammer",)
    conn = rig.open(firmware="bluejammer")
    conn.emit(PROMPT)
    stopping = Stop(anyway=("its jammer",))

    with pytest.raises(SendRefused, match="no text command channel"):
        rig.dm.send_text("COM7", "stop", origin=Origin.PERSON, stop=stopping)

    assert (stopping.doubt, stopping.words("COM7", 0), conn.wire) == ((), "", [])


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


def test_a_disarm_held_back_says_so_and_goes_with_a_yes_for_that_board(ws, waits):  # noqa: F811
    board = armed_portal_then_prompt(ws)

    held = step(ws, "disarm")
    disarmed = step(ws, "disarm", anyway=True)
    again = step(ws, "disarm", anyway=True)

    assert board.wire == ["disarm\n"]
    assert (held.status_code, held.get_json()["error"], held.get_json()["gated"]) == (
        409, held_in_doubt("COM7", PORTAL, "1 line"), True)
    assert (disarmed.status_code, disarmed.get_json()["words"]) == (200, " ".join((
        went_in_doubt("COM7", PORTAL, "that line counted as one wrong password."), NO_ANSWER)))
    assert again.status_code == 409


def test_a_yes_sent_with_another_step_is_not_spent(ws, waits):  # noqa: F811
    board = armed_portal_then_prompt(ws)
    step(ws, "disarm")

    asked = step(ws, "status", anyway=True)
    disarmed = step(ws, "disarm", anyway=True)

    assert (asked.status_code, disarmed.status_code) == (409, 200)
    assert board.wire == ["disarm\n"]


@pytest.mark.parametrize("yes", [False, "true", 1], ids=["no", "a string", "a number"])
def test_only_a_literal_yes_sends_a_disarm_anyway(ws, waits, yes):  # noqa: F811
    board = armed_portal_then_prompt(ws)
    step(ws, "disarm")

    answer = step(ws, "disarm", anyway=yes)

    assert answer.status_code == 409
    assert board.wire == []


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
    sent, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON,
                            anyway=["COM4"])

    assert flipper_board.wire == [b"\x03\x03\x03"]
    assert (held.status, held.written, held.detail) == (
        "held", 0, held_in_doubt("COM4", "its Sub-GHz chat", "1 line"))
    assert (sent.status, sent.written) == ("sent", 1)
    assert sent.detail.startswith(went_in_doubt(
        "COM4", "its Sub-GHz chat", "that line counted as one wrong password. "))


def test_a_disarm_to_a_sure_gate_is_refused_as_before(ws, waits):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    board.emit(PROMPT)

    answer = step(ws, "disarm")

    assert (answer.status_code, answer.get_json()["error"]) == (409, REFUSED_AT_GATE)
    assert board.wire == []
