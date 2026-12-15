"""A remembered firmware can be wrong after an ambiguous reply, a reconnect or a gate prompt.
Unless a person chose it or this connection confirms it, flag the stop result and warn that
the board may still be transmitting.
"""
from __future__ import annotations

import pytest

from src.core import action_resolver, broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import RELAY_STOP_HELD, Origin, PortRunning, PortState, stop_held
from src.protocols import PROTOCOL_DISPLAY_NAMES
from tests.support.sim_gate import PROMPT
from tests.test_broadcast import _Bus, joined_to_the_end  # noqa: F401
from tests.test_first_sighting_names_no_firmware_from_two import (
    BW16,
    CONTESTED,
    MARAUDER,
    _Answers,
    heard,
)
from tests.test_identify_a_name_through_the_reader import END_IDS, ENDS, PLACES, PORT
from tests.test_stop_all_reaches_a_flipper import (
    PRESSES,
    LineWatched,
    stop_all_line_low_words,
)
from tests.test_stop_chosen_firmware import ChoiceBoard
from tests.test_target_action_run import Bench, flush_failed, not_written
from tests.test_web_broadcast_intents import records, send, ws  # noqa: F401
from tests.test_web_target_actions import (  # noqa: F401
    _creds,
    fail_after_first_line,
    fail_every_line,
    safety_settings,
)

#: A second board, sent its stop beside the one a test is about.
OTHER = "OTHER-PORT-FOR-A-TEST"
CHOSEN = ("The firmware was chosen by you and is unverified. The app cannot tell whether the "
          "board stopped transmitting.")
CHOSEN_IDENTIFIED = ("The firmware was chosen by you. The app cannot tell whether the board "
                     "stopped transmitting.")
NOT_SENT = "STOP ALL sent this board nothing. The board may still be transmitting."
#: How a write the port took none of is refused, and a stop of three lines cut at its second.
REFUSED = "Serial write did not complete (serial_zero_write)"
CUT = (f"1 of 3 commands went to {PORT}. The next was not sent: Serial write did not complete "
       "(serial_zero_write). The rest were not sent.")


def unproven(port: str, firmware: str) -> str:
    return (f"STOP ALL sent {port} the stop line of {firmware}, the firmware the app remembered "
            f"for it. The app has no proof that the board runs {firmware} now, so the board may "
            "not have taken that line and may still be transmitting.")


@pytest.fixture
def bench(monkeypatch):
    # A board the app has not identified is given time to answer between its lines. None
    # passes here.
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: watch.gated)
    return Bench(monkeypatch)


def stop_all(bench, bus=None):
    engine = BroadcastEngine(bench.dm, bus or _Bus(), answer_seconds=0)
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    return plan, engine.dispatch(plan, origin=Origin.BROADCAST)


def account(result) -> tuple:
    return result.port, result.status, result.detail, result.written, result.of, result.unproven


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
def test_a_board_remembered_as_bw16_that_runs_marauder_is_told_bw16_s_stop_was_not_proven(
        bench, end, place):
    # A name holds BW16's line whole, cut out by a line end, in the board's answer to help.
    board = bench.plug(PORT, "bw16", board=_Answers(PORT, heard("marauder", "bw16", end, place)),
                       known=False)
    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)
    assert (result.identified, result.not_sure) == (False, "two")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN

    plan, (sent,) = stop_all(bench)

    assert plan.skipped == []
    assert (sent.status, sent.firmware, sent.lines, sent.written, sent.of) == (
        "sent", "bw16", ("AT+STOP",), 1, 1)
    assert sent.detail == unproven(PORT, BW16)
    assert sent.unproven is True
    assert board.wire == ["help", "status", "AT+STOP"]
    assert "stopped" not in sent.detail.replace("may still be transmitting", "")


@pytest.mark.parametrize("place", PLACES)
def test_a_name_that_holds_bw16_s_line_inside_its_row_leaves_no_doubt_to_say(bench, place):
    # Inside a row the line is no line of BW16's. The answer is Marauder's alone and proves it.
    board = bench.plug(PORT, "bw16", board=_Answers(PORT, heard("marauder", "bw16", b"", place)),
                       known=False)
    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)
    assert (result.identified, result.firmware) == (True, "marauder")

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == (PORT, "sent", "", 1, 1, False)
    assert board.wire == ["help", "status", "stopscan"]


def test_a_board_never_asked_on_this_connection_is_told_its_stop_was_not_proven(bench):
    board = bench.plug(PORT, "marauder", known=False)

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == (PORT, "sent", unproven(PORT, MARAUDER), 1, 1, True)
    assert board.wire == ["stopscan"]


def test_a_board_proven_then_gated_and_lifted_is_told_its_stop_was_not_proven(bench):
    board = bench.plug(PORT, "ghost-esp")
    board.prints(PROMPT)
    assert bench.dm.port_state(PORT) is PortState.GATED
    board.prints("ordinary output")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == (PORT, "sent", unproven(PORT, "Ghost ESP"), 1, 1, True)
    assert board.wire == ["stop"]


def test_a_board_whose_choice_was_cleared_is_told_its_stop_was_not_proven(bench):
    board = bench.plug(PORT, "marauder", board=ChoiceBoard(PORT), known=False)
    bench.dm.set_firmware(PORT, "ghost-esp", forced=True)
    assert bench.dm.clear_firmware_choice(PORT) == "marauder"

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == (PORT, "sent", unproven(PORT, MARAUDER), 1, 1, True)
    assert board.wire == ["stopscan"]


def test_a_flipper_not_chosen_and_not_proven_gets_its_own_words_then_the_doubt(bench):
    board = bench.plug("COM4", "flipper", board=LineWatched("COM4"), known=False)

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == ("COM4", "sent", stop_all_line_low_words("COM4") + " "
                             + unproven("COM4", "Flipper Zero"), 1, 1, True)
    assert board.wire == [PRESSES]


def test_the_firmware_named_is_the_one_whose_line_went_and_not_the_planned_one(bench):
    # The firmware is set again between the plan and the send. The line of the new one goes,
    # and the account names it.
    board = bench.plug(PORT, "marauder", board=ChoiceBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    bench.dm.set_firmware(PORT, "ghost-esp")

    (sent,) = engine.dispatch(plan, origin=Origin.BROADCAST)

    assert account(sent) == (PORT, "sent", unproven(PORT, "Ghost ESP"), 1, 1, True)
    assert board.wire == ["stop"]


def test_a_firmware_with_no_display_name_is_named_as_the_app_has_it(bench, monkeypatch):
    monkeypatch.delitem(PROTOCOL_DISPLAY_NAMES, "ghost-esp")
    bench.plug(PORT, "ghost-esp", known=False)

    _plan, (sent,) = stop_all(bench)

    assert sent.detail == unproven(PORT, "ghost-esp")


def beside(bench, case: str):
    """The plan, the account of the board on *case*'s port, and that of an unproven board
    beside it."""
    bench.plug(OTHER, "marauder", known=False)
    plan, results = stop_all(bench)
    by_port = {result.port: result for result in results}
    return plan, by_port.get(case), by_port[OTHER]


def told_beside(other) -> None:
    """The warning must also reach the second unverified board."""
    assert account(other) == (OTHER, "sent", unproven(OTHER, MARAUDER), 1, 1, True)


def test_a_proven_board_not_chosen_reads_as_before(bench):
    board = bench.plug(PORT, "marauder")
    _plan, sent, other = beside(bench, PORT)
    assert account(sent) == (PORT, "sent", "", 1, 1, False)
    assert board.wire == ["stopscan"]
    told_beside(other)


def test_a_chosen_board_not_proven_says_it_was_chosen_and_nothing_more(bench):
    bench.plug(PORT, "marauder", board=ChoiceBoard(PORT), known=False)
    bench.dm.set_firmware(PORT, "marauder", forced=True)
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    _plan, sent, other = beside(bench, PORT)
    assert account(sent) == (PORT, "sent", " " + CHOSEN, 1, 1, False)
    told_beside(other)


def test_a_chosen_board_proven_says_it_was_chosen_and_nothing_more(bench):
    bench.plug(PORT, "marauder", board=ChoiceBoard(PORT))
    bench.dm.set_firmware(PORT, "marauder", forced=True)
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    _plan, sent, other = beside(bench, PORT)
    assert account(sent) == (PORT, "sent", " " + CHOSEN_IDENTIFIED, 1, 1, False)
    told_beside(other)


def test_a_board_with_no_firmware_is_left_out_as_before(bench):
    board = bench.plug(PORT, "", known=False)
    plan, sent, other = beside(bench, PORT)
    assert sent is None
    assert plan.skipped == [(PORT, "(unknown)", "firmware unknown. " + NOT_SENT)]
    assert board.wire == []
    told_beside(other)


def test_a_board_at_a_gate_in_doubt_is_held_as_before(bench):
    bench.dm._prints_from_air = lambda port: ("its Sub-GHz chat",)
    board = bench.plug(PORT, "marauder", known=False)
    board.prints(PROMPT)
    _plan, held, other = beside(bench, PORT)
    assert account(held) == (PORT, "held", stop_held(PORT, ("its Sub-GHz chat",)), 0, 1, False)
    assert board.wire == []
    told_beside(other)


def test_a_port_held_by_another_run_the_whole_wait_did_not_go_as_before(
        bench, monkeypatch, joined_to_the_end):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    board = bench.plug(PORT, "marauder", known=False)
    real = bench.dm.hold

    def hold(port, binding, *, wait=0.0):
        if port == PORT:
            raise PortRunning(port)
        return real(port, binding, wait=wait)

    monkeypatch.setattr(bench.dm, "hold", hold)
    _plan, failed, other = beside(bench, PORT)
    assert account(failed) == (PORT, "failed", (
        f"STOP ALL did not go to {PORT}: another action held it for the whole 0 seconds. "
        "Send it again."), 0, 1, False)
    assert board.wire == []
    told_beside(other)


def test_a_refused_write_says_its_refusal_as_before(bench):
    board = bench.plug(PORT, "marauder", known=False)
    board.fails(1, not_written("stopscan"))
    _plan, failed, other = beside(bench, PORT)
    assert account(failed) == (PORT, "failed", REFUSED, 0, 1, False)
    assert board.wire == []
    told_beside(other)


def test_a_write_not_known_says_so_as_before(bench):
    board = bench.plug(PORT, "marauder", known=False)
    board.fails(1, flush_failed("stopscan"))
    _plan, unknown, other = beside(bench, PORT)
    assert account(unknown) == (PORT, "unknown", (
        f"The app cannot tell whether command 1 of 1 reached {PORT}: Serial write did not "
        "complete (serial_flush_error). Nothing after it was sent."), 0, 1, False)
    assert board.wire == []
    told_beside(other)


def test_a_stop_cut_part_way_says_what_went_as_before(bench):
    board = bench.plug(PORT, "lxveos", known=False)
    board.fails(2, not_written("badble stop"))
    _plan, partly, other = beside(bench, PORT)
    assert account(partly) == (PORT, "failed", CUT, 1, 3, False)
    assert board.wire == ["evilportal stop"]
    told_beside(other)


def test_a_relay_at_its_gate_is_held_back_as_before(bench, monkeypatch):
    bench.plug(PORT, "marauder", known=False)
    real = bench.dm.gate

    class Relay:
        relay = True
        doubt = ()

    monkeypatch.setattr(bench.dm, "gate", lambda port: Relay() if port == PORT else real(port))
    plan, sent, other = beside(bench, PORT)
    assert sent is None
    assert plan.skipped == [(PORT, "marauder", RELAY_STOP_HELD.format(port=PORT))]
    told_beside(other)


def test_another_intent_to_a_board_not_proven_says_nothing_of_proof(bench):
    bench.plug(PORT, "marauder", known=False)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    (sent,) = engine.dispatch(engine.plan(BroadcastVerb.FIND_APS), origin=Origin.BROADCAST)

    assert account(sent) == (PORT, "sent", "", 1, 1, False)


def test_a_result_made_without_a_send_is_not_marked(bench):
    bench.plug(PORT, "marauder", known=False)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    (asked,) = engine.dispatch(engine.plan(BroadcastVerb.DEAUTH_ALL), origin=Origin.BROADCAST)

    assert (asked.status, asked.unproven) == ("needs-confirm", False)


def test_a_stop_all_that_failed_in_the_app_while_sending_is_not_marked(bench, monkeypatch):
    board = bench.plug(PORT, "marauder", known=False)

    def fails(*args, **kwargs):
        raise LookupError("the app went wrong.")

    monkeypatch.setattr(action_resolver, "send_chosen_stop", fails)

    _plan, (failed,) = stop_all(bench)

    assert account(failed) == (PORT, "unknown", (
        f"The app failed while sending to {PORT}: the app went wrong. It cannot tell which "
        "commands reached the board."), 0, 1, False)
    assert board.wire == []


#: The keys of the route's answer, as they were before.
KEYS = {"verb", "label", "sent", "held", "failed", "unknown", "already_stopping", "skipped",
        "results", "skipped_boards"}


def test_stop_all_through_the_route_says_the_board_s_firmware_was_not_proven(ws):  # noqa: F811
    # A board remembered as BW16 whose answer to help two firmwares claim.
    conn = ws.open("COM7", "bw16", reply=CONTESTED)
    result = ws.dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)
    assert (result.identified, result.not_sure) == (False, "two")
    ws.start()
    events: list = []
    ws.bus.subscribe("action.executed", lambda topic, payload: events.append((topic, payload)))
    ws.bus.subscribe("broadcast.completed",
                     lambda topic, payload: events.append((topic, payload)))

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    body = answer.get_json()
    assert set(body) == KEYS
    assert body["sent"] == 1
    assert (body["results"][0]["port"], body["results"][0]["status"],
            body["results"][0]["lines"]) == ("COM7", "sent", ["AT+STOP"])
    assert body["results"][0]["detail"] == unproven("COM7", BW16)
    assert conn.wire[-1] == "AT+STOP\n"
    assert conn.wire.count("AT+STOP\n") == 1
    assert [payload["detail"] for topic, payload in events
            if topic == "action.executed" and payload["port"] == "COM7"] == [
        unproven("COM7", BW16)]
    assert [payload for topic, payload in events if topic == "broadcast.completed"] == [{
        "verb": "stop_all", "label": "STOP ALL", "sent": 1, "held": 0, "failed": 0,
        "unknown": 0, "skipped": 0}]


def test_the_record_of_stop_all_marks_only_a_board_whose_firmware_was_not_proven(
        ws, monkeypatch):  # noqa: F811
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: watch.gated)
    ws.open("COM7", "marauder")
    ws.board("COM8", "marauder")
    ws.board("COM9", "ghost-esp")
    ws.dm.set_firmware("COM9", "ghost-esp", forced=True)
    fail_after_first_line(ws.open("COM10", "lxveos"), not_written("badble stop"))
    fail_every_line(ws.open("COM11", "marauder"), flush_failed("stopscan"))
    ws.start()

    assert send(ws, "stop_all").status_code == 200

    same = {"user": "admin", "verb": "stop_all", "label": "STOP ALL", "offensive": False,
            "boards": 5}
    assert {record["port"]: record for record in records(ws)} == {
        "COM7": {**same, "port": "COM7", "command": "stopscan", "status": "sent", "written": 1,
                 "of": 1, "firmware_unproven": True},
        "COM8": {**same, "port": "COM8", "command": "stopscan", "status": "sent", "written": 1,
                 "of": 1},
        "COM9": {**same, "port": "COM9", "command": "stop", "status": "sent", "written": 1,
                 "of": 1},
        "COM10": {**same, "port": "COM10", "command": "evilportal stop", "status": "failed",
                  "written": 1, "of": 3},
        "COM11": {**same, "port": "COM11", "command": "", "not_known": "stopscan",
                  "status": "unknown", "written": 0, "of": 1},
    }

def test_the_record_of_a_stop_all_that_failed_in_the_app_is_not_marked(
        ws, monkeypatch):  # noqa: F811
    ws.open("COM7", "marauder")
    ws.start()

    def fails(engine, plan, confirmed=False, *, origin):
        raise RuntimeError("the app went wrong")

    monkeypatch.setattr(BroadcastEngine, "dispatch", fails)

    assert send(ws, "stop_all").status_code == 200

    assert records(ws) == [{
        "user": "admin", "port": "COM7", "verb": "stop_all", "label": "STOP ALL",
        "offensive": False, "status": "unknown", "written": 0, "of": 1, "boards": 1,
        "command": "", "not_known": "stopscan"}]



def test_stop_all_to_a_proven_board_through_the_route_answers_as_before(ws):  # noqa: F811
    ws.board("COM7", "marauder")
    ws.start()

    answer = send(ws, "stop_all")

    assert answer.get_json() == {
        "verb": "stop_all", "label": "STOP ALL", "sent": 1, "held": 0, "failed": 0, "unknown": 0,
        "already_stopping": 0, "skipped": 0,
        "results": [{"port": "COM7", "firmware": "marauder", "lines": ["stopscan"],
                     "status": "sent", "written": 1, "of": 1, "detail": ""}],
        "skipped_boards": []}
