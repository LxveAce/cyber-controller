"""A Flipper reads one interrupt at a time and checks for three during RAW file transmission.
STOP ALL sends them in one write. A trailing newline would count as the next key. The app and
hub use fake boards.
"""
from __future__ import annotations

import hashlib
import json
import threading

import pytest

from src.core import broadcast
from src.core.action_resolver import send_held
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import CTRL_C, DeviceManager, Presses, SendRefused
from src.core.wardrive import scan_commands_for
from src.models.device import BoardType, Device
from src.protocols import flipper
from tests.ports import PERSON
from tests.support.sim_gate import PROMPT
from tests.test_broadcast import Released, _Bus, bench, plugged, released  # noqa: F401
from tests.test_ctrl_c_press import Port, managed, real_connection
from tests.test_identify_flipper import Noting, plug_noting
from tests.test_target_action_run import Board
from tests.test_web_broadcast_intents import (  # noqa: F401
    intents,
    marauder_and_flipper,
    page,
    records,
    send,
    ws,
)
from tests.test_web_send_gate import HDR
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

PRESSES = b"\x03\x03\x03"


def test_a_flipper_s_stop_is_three_presses_of_ctrl_c_and_nothing_else():
    assert flipper.BROADCAST_CAPABILITIES[BroadcastVerb.STOP_ALL] == ((), "\x03\x03\x03")


def test_stop_all_writes_three_presses_to_a_flipper_in_one_write_and_asks_nothing(
        bench):  # noqa: F811
    boards = plugged(bench, ("COM3", "marauder"), ("COM4", "flipper"))
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [(c.port, c.lines, c.danger) for c in plan.concrete] == [
        ("COM3", ("stopscan",), ""), ("COM4", ("\x03\x03\x03",), "")]
    assert plan.skipped == []
    assert [(r.port, r.status, r.written, r.of) for r in results] == [
        ("COM3", "sent", 1, 1), ("COM4", "sent", 1, 1)]
    assert (boards["COM3"].wire, boards["COM4"].wire) == (["stopscan"], [PRESSES])


def test_stop_all_from_the_workspace_reaches_a_marauder_and_a_flipper(ws):  # noqa: F811
    marauder, flipper_board = marauder_and_flipper(ws)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    said = answer.get_json()
    assert (said["sent"], said["failed"], said["unknown"], said["skipped"]) == (2, 0, 0, 0)
    assert said["skipped_boards"] == []
    assert (marauder.wire, flipper_board.wire) == (["stopscan\n"], [PRESSES])


SHOWN = "Ctrl+C Ctrl+C Ctrl+C"


def test_the_list_of_intents_shows_the_key_and_signs_the_presses_themselves(ws):  # noqa: F811
    marauder_and_flipper(ws)

    stop = intents(ws)["stop_all"]

    assert stop["plan"]["boards"] == [
        {"port": "COM7", "firmware": "marauder", "lines": ["stopscan"], "danger": ""},
        {"port": "COM8", "firmware": "flipper", "lines": [SHOWN], "danger": ""}]
    boards = [["COM7", "marauder", ["stopscan"], 1], ["COM8", "flipper", ["\x03\x03\x03"], 2]]
    assert stop["signature"] == hashlib.sha256(
        json.dumps(["stop_all", boards]).encode("utf-8")).hexdigest()
    assert "\x03" not in json.dumps(stop["plan"], ensure_ascii=False)


def test_what_a_person_is_asked_about_shows_the_key(bench):  # noqa: F811
    plugged(bench, ("COM3", "marauder"), ("COM4", "flipper"))

    plan = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0).plan(BroadcastVerb.STOP_ALL)

    assert plan.to_send == f"STOP ALL\nCOM3 (marauder): stopscan\nCOM4 (flipper): {SHOWN}"


def test_the_answer_the_record_and_the_event_show_the_key_and_no_byte_of_it(ws):  # noqa: F811
    marauder_and_flipper(ws)
    events = []
    ws.bus.subscribe("action.executed", lambda topic, payload: events.append(payload))

    answer = send(ws, "stop_all")

    shown_flipper = [result for result in answer.get_json()["results"] if result["port"] == "COM8"]
    assert [(result["lines"], result["status"]) for result in shown_flipper] == [
        ([SHOWN], "sent")]
    assert [(record["port"], record["command"], record["status"])
            for record in records(ws)] == [("COM7", "stopscan", "sent"), ("COM8", SHOWN, "sent")]
    assert sorted((event["port"], event["command"]) for event in events) == [
        ("COM7", "stopscan"), ("COM8", SHOWN)]
    for said in (answer.get_json(), records(ws), events):
        assert "\x03" not in json.dumps(said, ensure_ascii=False)


def test_presses_that_may_have_gone_are_recorded_as_the_key(ws):  # noqa: F811
    _marauder, flipper_board = marauder_and_flipper(ws)

    def lost(payload):
        raise OSError("the port went away")

    flipper_board.write_bytes = lost

    answer = send(ws, "stop_all")

    assert [(result["status"], result["lines"]) for result in answer.get_json()["results"]
            if result["port"] == "COM8"] == [("unknown", [SHOWN])]
    assert [(record["command"], record["not_known"], record["status"])
            for record in records(ws) if record["port"] == "COM8"] == [("", SHOWN, "unknown")]


def sent_words(port):
    return (
        f"Ctrl+C went to {port} three times. Whether the Flipper stopped is not known. Within 0 "
        "seconds its port printed none of the lines a Flipper prints when a command ends or its "
        "prompt takes a press. Ctrl+C ends a command running at its command line, such as "
        "subghz rx, rfid emulate or ir rx. It does not close an app open on the Flipper, and it "
        "does not leave the nfc shell. To leave an app, press Back on the Flipper. In a Sub-GHz "
        "chat the Flipper sends its leave message before it stops.")


def not_proven(words, port):
    """*words*, then that the app has no proof the board on *port* runs a Flipper's firmware."""
    return words + " " + broadcast.UNPROVEN_STOP.format(port=port, firmware="Flipper Zero")


def chosen_words(words, *, unverified=False):
    proof = " and is unverified" if unverified else ""
    return (words + f" The firmware was chosen by you{proof}. "
            "The app cannot tell whether the board stopped transmitting.")


def says_it_stopped(result: dict) -> bool:
    """Check for a claim that the Flipper stopped, excluding warnings about uncertainty."""
    words = (result["detail"]
             .replace("Whether the Flipper stopped is not known", "")
             .replace("The app cannot tell whether the board stopped transmitting", ""))
    return result["status"] == "stopped" or "stopped" in words.lower()


def marked_a_flipper(ws, port="COM8"):  # noqa: F811
    """The person said the board on *port* is a Flipper Zero, so its DTR line is high."""
    ws.dm.set_firmware(port, "flipper", forced=True)
    ws.hub.broadcast._answer_seconds = 0
    assert ws.conns[port].dtr is True


def test_a_flipper_sent_its_stop_is_said_to_have_been_sent_it_and_no_more(ws):  # noqa: F811
    marauder_and_flipper(ws)
    marked_a_flipper(ws)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    assert answer.get_json()["results"] == [
        {"port": "COM7", "firmware": "marauder", "lines": ["stopscan"], "status": "sent",
         "written": 1, "of": 1, "detail": ""},
        {"port": "COM8", "firmware": "flipper", "lines": [SHOWN], "status": "sent",
         "written": 1, "of": 1, "detail": chosen_words(sent_words("COM8")),
         "firmware_chosen": True}]
    assert not any(says_it_stopped(result) for result in answer.get_json()["results"])


class FlipperBoard(Board):
    """A Flipper's port: what reached it, and its DTR line as the app last set it."""

    dtr = False

    def set_dtr(self, value: bool) -> None:
        self.dtr = value


def a_flipper(bench, port="COM4", *, marked=True) -> FlipperBoard:  # noqa: F811
    """A Flipper on *port*, connected and identified. *marked*: a person said it is a Flipper
    Zero, so its DTR line is high."""
    board = bench.plug(port, "flipper", board=FlipperBoard(port))
    if marked:
        bench.dm.set_firmware(port, "flipper", forced=True)
        assert board.dtr is True
    return board


def test_a_flipper_s_own_stop_all_is_the_same_presses_and_words(bench):  # noqa: F811
    board = a_flipper(bench)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    plan = eng.plan_for_port("COM4", BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, origin=PERSON)

    assert [(c.port, c.lines, c.danger) for c in plan.concrete] == [
        ("COM4", ("\x03\x03\x03",), "")]
    assert [(r.status, r.detail, r.written, r.of) for r in results] == [
        ("sent", chosen_words(sent_words("COM4")), 1, 1)]
    assert board.wire == [PRESSES]


@pytest.mark.parametrize("words", [
    "three times.", "went to COM4", "Whether the Flipper stopped is not known",
    "the app does not read its answer",
])
def test_a_sent_flipper_without_a_line_reader_keeps_its_account(bench, words):  # noqa: F811
    board = a_flipper(bench)
    board.on_line = None
    board.remove_line_callback = None
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan_for_port("COM4", BroadcastVerb.STOP_ALL), origin=PERSON)

    assert [(r.status, r.written, r.of) for r in results] == [("sent", 1, 1)]
    assert words in results[0].detail
    assert board.wire == [PRESSES]


@pytest.mark.parametrize("words", [
    "three times.", "went to COM4", "Whether the Flipper stopped is not known",
    "the app does not read its answer",
])
def test_a_sent_flipper_without_a_line_reader_keeps_its_account(bench, words):  # noqa: F811
    board = a_flipper(bench)
    board.on_line = None
    board.remove_line_callback = None
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan_for_port("COM4", BroadcastVerb.STOP_ALL), origin=PERSON)

    assert [(r.status, r.written, r.of) for r in results] == [("sent", 1, 1)]
    assert words in results[0].detail
    assert board.wire == [PRESSES]


def test_stop_all_named_for_a_flipper_alone_goes_to_it_alone(ws):  # noqa: F811
    marauder, flipper_board = marauder_and_flipper(ws)
    marked_a_flipper(ws)

    answer = send(ws, "stop_all", ports=["COM8"])

    assert [(result["port"], result["status"], result["detail"])
            for result in answer.get_json()["results"]] == [
        ("COM8", "sent", chosen_words(sent_words("COM8")))]
    assert (marauder.wire, flipper_board.wire) == ([], [PRESSES])


def test_a_flipper_whose_firmware_is_not_known_is_still_left_out(bench):  # noqa: F811
    board = bench.plug("COM4", "", board=FlipperBoard("COM4"))
    bench.dm.get_device("COM4").board_type = BoardType.FLIPPER_ZERO
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, origin=PERSON)

    assert (plan.concrete, plan.skipped, results) == (
        [], [("COM4", "(unknown)",
              "firmware unknown. STOP ALL sent this board nothing. "
              "The board may still be transmitting.")], [])
    assert board.wire == []


def test_stop_all_waits_for_a_run_that_holds_a_flipper_and_presses_after_it(
        bench, monkeypatch, released):  # noqa: F811
    board = a_flipper(bench)
    # The limit is handed in, and it is never reached here: the stop waits for the run.
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 3600.0)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    stops: list = []

    def stop_all() -> None:
        try:
            stops.append(eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON))
        finally:
            released.waiting.set()

    stopping = threading.Thread(target=stop_all)

    def stop_pressed_while_the_scan_holds_the_port() -> None:
        stopping.start()
        released.waiting.wait()

    board.on_write = stop_pressed_while_the_scan_holds_the_port

    scan = eng.dispatch(eng.plan(BroadcastVerb.SUBGHZ_SCAN), origin=PERSON)
    stopping.join()

    assert [(r.status, r.written) for r in scan] == [("sent", 1)]
    assert released.asked[-1] == 3600.0
    assert [(r.port, r.status, r.detail) for r in stops[0]] == [
        ("COM4", "sent", chosen_words(sent_words("COM4")))]
    assert board.wire == ["subghz rx", PRESSES]


def stop_all_line_low_words(port):
    return (
        f"Ctrl+C went to {port} three times while the Flipper's command line was not open on "
        "this connection, because the port's DTR line was low. A Flipper on firmware 1.3 or later "
        "has not taken it. Whether the Flipper stopped is not known. Press Identify while the "
        "Flipper is idle, or mark the board as a Flipper Zero, and press STOP ALL again. Or stop "
        "it at the Flipper: press Back to leave an app.")


def line_low_words(port):
    return (
        f"The Flipper's command line was not open on {port} when this was sent, because the "
        "port's DTR line was low. A Flipper on firmware 1.3 or later has not run it, and whether "
        "it runs it once the command line opens is not known. A Flipper on older firmware may "
        "have run it without answering. Press Identify while the Flipper is idle, or mark the "
        "board as a Flipper Zero, to open the command line. Before you send this again, check on "
        "the Flipper whether it already ran.")


class LineWatched(FlipperBoard):
    """A Flipper's port that notes each change of its DTR line among what reached it."""

    def set_dtr(self, value: bool) -> None:
        super().set_dtr(value)
        self.wire.append(("dtr", value))


def test_a_flipper_whose_line_is_low_is_pressed_and_told_its_line_was_low(
        bench):  # noqa: F811
    # A Flipper that fell silent is unknown again with its line low. A person's STOP ALL is
    # admitted to an unknown port, as a person's line is, and goes with the line as it is.
    board = bench.plug("COM4", "flipper", board=LineWatched("COM4"), known=False)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert [(r.status, r.detail, r.written, r.of) for r in results] == [
        ("sent", not_proven(stop_all_line_low_words("COM4"), "COM4"), 1, 1)]
    assert board.wire == [PRESSES]
    assert board.dtr is False


def test_a_flipper_whose_line_is_high_is_pressed_and_its_line_is_left_high(bench):  # noqa: F811
    board = bench.plug("COM4", "flipper", board=LineWatched("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert [(r.status, r.detail) for r in results] == [
        ("sent", chosen_words(sent_words("COM4")))]
    assert board.wire == [("dtr", True), PRESSES]


def test_a_flipper_whose_write_is_refused_is_written_nothing_and_told_why(bench):  # noqa: F811
    board = a_flipper(bench)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    plan = eng.plan(BroadcastVerb.STOP_ALL)
    board.prints(PROMPT)

    results = eng.dispatch(plan, origin=PERSON)

    assert [(r.status, r.detail, r.written) for r in results] == [
        ("failed", chosen_words("COM4 is waiting at its Dead Man's Switch prompt. "
                                "Nothing was sent. Unlock the board first.",
                                unverified=True), 0)]
    assert board.wire == []


def gated_after_the_plan(ws, flipper_board):  # noqa: F811
    """The Flipper drops to its Dead Man's Switch prompt once its STOP ALL is planned."""
    dispatch = ws.hub.broadcast.dispatch

    def gated(plan, confirmed=False, *, origin):
        flipper_board.emit(PROMPT)
        return dispatch(plan, confirmed, origin=origin)
    ws.hub.broadcast.dispatch = gated
    return ("COM8 is waiting at its Dead Man's Switch prompt. Nothing was sent. "
            "Unlock the board first.")


def write_refused(ws, flipper_board):  # noqa: F811
    """The Flipper's write is refused before a byte goes."""
    def refused(payload):
        raise SendRefused("The connection on COM8 was closed. Nothing was sent.")
    flipper_board.write_bytes = refused
    return "The connection on COM8 was closed. Nothing was sent."


@pytest.mark.parametrize("refuse", [gated_after_the_plan, write_refused],
                         ids=["at its prompt after the plan", "its write refused"])
def test_stop_all_refused_to_a_flipper_is_said_not_to_have_gone(ws, refuse):  # noqa: F811
    marauder, flipper_board = marauder_and_flipper(ws)
    marked_a_flipper(ws)
    refusal = refuse(ws, flipper_board)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    said = answer.get_json()
    assert (said["sent"], said["failed"], said["unknown"]) == (1, 1, 0)
    [result] = [result for result in said["results"] if result["port"] == "COM8"]
    assert result == {"port": "COM8", "firmware": "flipper", "lines": [SHOWN],
                      "status": "failed", "written": 0, "of": 1,
                      "detail": chosen_words(refusal, unverified=refuse is gated_after_the_plan),
                      "firmware_chosen": True,
                      **({"firmware_unproven": True} if refuse is gated_after_the_plan else {})}
    assert "Ctrl+C went" not in json.dumps(said)
    assert [record["port"] for record in records(ws)] == ["COM7"]
    assert (marauder.wire, flipper_board.wire) == (["stopscan\n"], [])


def test_stop_all_from_the_workspace_waits_for_a_run_that_holds_a_flipper(
        ws, monkeypatch):  # noqa: F811
    marauder, flipper_board = marauder_and_flipper(ws)
    marked_a_flipper(ws)
    ws.dm._released = watched = Released(ws.dm._lock)
    # The limit is handed in, and it is never reached here: the stop waits for the run.
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 3600.0)
    answers: list = []
    stopping = threading.Thread(target=lambda: answers.append(page(ws).post(
        "/api/broadcast/intent", json={"verb": "stop_all"}, headers=HDR)))

    with ws.dm.hold("COM8", ws.dm.bind("COM8")):
        stopping.start()
        assert watched.waiting.wait(60)
        held_wire = list(flipper_board.wire)
    stopping.join(60)

    assert held_wire == []
    [answer] = answers
    assert [(result["port"], result["status"], result["detail"])
            for result in answer.get_json()["results"]] == [
        ("COM7", "sent", ""), ("COM8", "sent", chosen_words(sent_words("COM8")))]
    assert watched.asked == [3600.0]
    assert (marauder.wire, flipper_board.wire) == (["stopscan\n"], [PRESSES])


def test_a_line_that_falls_as_the_presses_go_is_not_said_to_be_low(bench):  # noqa: F811
    # The line that counts is the one the presses went on.
    board = a_flipper(bench)
    board.on_write = lambda: bench.dm.set_firmware("COM4", "flipper", forced=False)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert board.dtr is False
    assert [(r.status, r.detail) for r in results] == [
        ("sent", chosen_words(sent_words("COM4")))]


def test_a_line_that_rises_as_the_presses_go_is_said_to_have_been_low(bench):  # noqa: F811
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"), known=False)
    board.on_write = lambda: bench.dm.set_firmware("COM4", "flipper", forced=True)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert board.dtr is True
    assert [(r.status, r.detail) for r in results] == [
        ("sent", not_proven(stop_all_line_low_words("COM4"), "COM4"))]
    assert "press STOP ALL again" in results[0].detail


def test_any_intent_to_a_flipper_whose_line_is_low_says_so(bench):  # noqa: F811
    low = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"), known=False)
    high = a_flipper(bench, "COM5")
    marauder = bench.plug("COM6", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = eng.dispatch(eng.plan(BroadcastVerb.SUBGHZ_SCAN), origin=PERSON)

    assert [(r.port, r.status, r.detail) for r in results] == [
        ("COM4", "sent", line_low_words("COM4")), ("COM5", "sent", "")]
    assert (low.wire, high.wire, marauder.wire) == (["subghz rx"], ["subghz rx"], [])


def test_a_run_any_line_of_which_went_with_the_line_low_says_so(bench, monkeypatch):  # noqa: F811
    # Marking the board while the run waits raises DTR between the initial line and the
    # interrupts. The wait uses no real time.
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"), known=False)

    def marked_while_waiting(watch, timeout):
        bench.dm.set_firmware("COM4", "flipper", forced=True)
        return watch.gated
    monkeypatch.setattr(GateWatch, "wait_for_prompt", marked_while_waiting)

    run = send_held(bench.dm, "COM4", bench.dm.bind("COM4"), ("subghz rx", CTRL_C * 3), PERSON)

    assert run == ("sent", 2, line_low_words("COM4"))
    assert board.wire == ["subghz rx", PRESSES] and board.dtr is True


def test_a_marauder_is_never_said_to_have_a_low_line_whatever_its_line(bench):  # noqa: F811
    board = bench.plug("COM6", "marauder", known=False)

    run = send_held(bench.dm, "COM6", bench.dm.bind("COM6"), ("stopscan",), PERSON)

    assert (run, board.dtr) == (("sent", 1, ""), False)


def test_no_text_for_a_low_line_says_the_flipper_did_not_hear(bench):  # noqa: F811
    # A Flipper on firmware up to 1.2.0 reads what the host sends whether DTR is high or not,
    # and runs it without answering. So no text says it did not hear, and none says to send
    # again without saying that it may already have run.
    bench.plug("COM4", "flipper", board=FlipperBoard("COM4"), known=False)
    eng = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    texts = [result.detail for verb in (BroadcastVerb.SUBGHZ_SCAN, BroadcastVerb.STOP_ALL)
             for result in eng.dispatch(eng.plan(verb), origin=PERSON)]

    assert texts == [line_low_words("COM4"),
                     not_proven(stop_all_line_low_words("COM4"), "COM4")]
    for text in texts:
        assert "not have heard" not in text and "did not hear" not in text
        assert "firmware 1.3 or later" in text
    assert "check on the Flipper whether it already ran" in texts[0]


class RefusesDtr(Port):
    """A port that does not take a DTR line, such as one that is going away."""

    @property
    def dtr(self) -> bool:
        return False

    @dtr.setter
    def dtr(self, value: bool) -> None:
        raise OSError("the port did not take the line")


@pytest.mark.parametrize("port, detail", [
    (Port(), ""), (RefusesDtr(), line_low_words("COM-TEST"))],
    ids=["the port took the line", "the port did not take the line"])
def test_the_line_is_read_as_the_port_took_it(port, detail):
    # Report the DTR state the port accepted, even if the app requested a different one.
    conn = real_connection()
    conn._serial = port
    dm = managed(conn)
    dm.set_firmware(conn.port, "flipper", forced=True)
    assert conn.dtr is True

    run = send_held(dm, conn.port, dm.bind(conn.port), (CTRL_C * 3,), PERSON)

    assert run == ("sent", 1, detail)
    assert port.written == [PRESSES]


def test_a_line_the_port_took_low_is_read_low():
    conn = real_connection()
    dm = managed(conn)
    dm.set_firmware(conn.port, "flipper", forced=True)
    dm.set_firmware(conn.port, "flipper", forced=False)
    assert conn.dtr is False

    run = send_held(dm, conn.port, dm.bind(conn.port), (CTRL_C * 3,), PERSON)

    assert run == ("sent", 1, line_low_words("COM-TEST"))


@pytest.mark.parametrize("line", ["subghz rx", CTRL_C * 3], ids=["a typed line", "three presses"])
@pytest.mark.parametrize("after", [False, True], ids=["low after it", "high after it"])
@pytest.mark.parametrize("during", [False, True], ids=["low at the write", "high at the write"])
def test_the_line_as_the_write_went_says_whether_the_command_line_was_open(during, after, line):
    conn = real_connection()
    dm, port = managed(conn), conn._serial
    conn.set_dtr(during)
    write = port.write

    def and_the_line_moves(payload):
        size = write(payload)
        conn.set_dtr(after)
        return size
    port.write = and_the_line_moves

    run = send_held(dm, conn.port, dm.bind(conn.port), (line,), PERSON)

    assert run == ("sent", 1, "" if during else line_low_words("COM-TEST"))
    assert conn.dtr_taken is after and len(port.written) == 1


@pytest.mark.parametrize("moves_back", [False, True], ids=["and stays", "and moves back after it"])
@pytest.mark.parametrize("at_write", [False, True], ids=["it fell", "it rose"])
def test_a_line_that_moves_just_before_the_write_is_read_as_the_write_went(at_write, moves_back):
    conn = real_connection()
    dm, port = managed(conn), conn._serial
    conn.set_dtr(not at_write)
    dm.on_command_writing(lambda _port, _line: conn.set_dtr(at_write))
    write = port.write

    def and_the_line_moves_back(payload):
        size = write(payload)
        conn.set_dtr(not at_write)
        return size
    if moves_back:
        port.write = and_the_line_moves_back

    run = send_held(dm, conn.port, dm.bind(conn.port), ("subghz rx",), PERSON)

    assert run == ("sent", 1, "" if at_write else line_low_words("COM-TEST"))
    assert conn.dtr_taken is (at_write is not moves_back)


@pytest.mark.parametrize("what", ["subghz rx", Presses(3)], ids=["a typed line", "three presses"])
@pytest.mark.parametrize("during", [False, True], ids=["low at the write", "high at the write"])
def test_a_line_sent_by_the_confirmation_does_not_answer_for_the_one_it_confirms(during, what):
    conn = real_connection()
    dm = managed(conn)
    conn.set_dtr(during)
    inner = []

    def confirm():
        conn.set_dtr(not during)
        inner.append(dm.send(conn.port, "help", origin=PERSON))

    outer = dm.send(conn.port, what, origin=PERSON, before_write=lambda: confirm)

    assert (outer.delivered, outer.line_open) == (True, during)
    assert [(result.delivered, result.line_open) for result in inner] == [(True, not during)]
    assert len(conn._serial.written) == 2


class HandedIn:
    """A connection the manager did not open, such as a link to a node that rides another
    port: it has no DTR line of its own, and no ``dtr``."""

    is_connected = True
    line_ending = "\n"

    def __init__(self) -> None:
        self.wire: list = []

    def on_line(self, cb) -> None:
        pass

    def remove_line_callback(self, cb) -> None:
        pass

    def write(self, text: str) -> None:
        self.wire.append(text)

    def write_bytes(self, payload: bytes) -> None:
        self.wire.append(payload)


def test_a_connection_handed_in_has_no_line_of_its_own_to_be_low():
    dm = DeviceManager(identify_on_connect=lambda: False)
    link = HandedIn()
    dm.attach_connection(Device(port="NODE1", firmware="flipper"), link)

    run = send_held(dm, "NODE1", dm.bind("NODE1"), ("subghz rx", CTRL_C * 3), PERSON)

    assert run == ("sent", 2, "")
    assert link.wire == ["subghz rx", PRESSES]


def test_no_case_of_a_flipper_s_stop_says_it_stopped(ws):  # noqa: F811
    marauder_and_flipper(ws)

    low = send(ws, "stop_all").get_json()["results"]
    marked_a_flipper(ws)
    high = send(ws, "stop_all").get_json()["results"]

    assert [result["detail"] for result in (*low, *high) if result["port"] == "COM8"] == [
        stop_all_line_low_words("COM8"), chosen_words(sent_words("COM8"))]
    assert not any(says_it_stopped(result) for result in (*low, *high))


#: Marauder v1.20.0 answers help with its head and its commands, scanall among them, and lists
#: networks as ``[i][CH:c] essid rssi`` (CommandLine.cpp: ``help``, ``list -a``). Two networks
#: nearby are named ">: x", the Flipper's prompt with a letter after it.
MARAUDER_NEAR_PROMPT_NAMES = [
    "============ Commands ============", "scanall", "[0][CH:6] >: x -40", "[1][CH:11] >: x -71"]


def test_a_board_whose_answer_held_rows_like_a_flipper_s_prompt_gets_its_own_stop(monkeypatch):
    board = Noting(MARAUDER_NEAR_PROMPT_NAMES)
    dm = plug_noting(monkeypatch, board, board_type=BoardType.ESP32)

    assert dm.identify("COM7", origin=PERSON, timeout=0, settle=0).identified
    plan = BroadcastEngine(dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert dm.get_device("COM7").firmware == "marauder"
    assert [(c.port, c.firmware, c.lines) for c in plan.concrete] == [
        ("COM7", "marauder", ("stopscan",))]
    assert True not in board.lines_set


def test_a_wardrive_takes_a_flipper_s_presses_as_its_stop():
    assert scan_commands_for("flipper").stop == CTRL_C * 3
