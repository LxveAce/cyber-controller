"""STOP ALL to a Flipper Zero: three presses of Ctrl+C in one write.

A Flipper's command line ends a running command on the byte 0x03, read one at a time, and a RAW
file sent with ``subghz tx_from_file`` looks for it three times before it ends. A line end after
the presses would be read as the next key. The boards are stand-ins on ports of the real device
manager, and the routes go through the real app and hub.
"""
from __future__ import annotations

import hashlib
import io
import json
import threading

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import CTRL_C, DeviceManager
from src.core.wardrive import scan_commands_for
from src.core.wardrive_multi import MultiWardriveController
from src.models.device import BoardType, Device
from src.protocols import flipper
from tests.ports import PERSON, identified
from tests.test_broadcast import _Bus, bench, plugged, released  # noqa: F401
from tests.test_ctrl_c_press import real_connection
from tests.test_target_action_run import Board
from tests.test_web_broadcast_intents import (  # noqa: F401
    intents,
    marauder_and_flipper,
    records,
    send,
    ws,
)
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

PRESSES = b"\x03\x03\x03"


# -- the row ----------------------------------------------------------------------------------

def test_a_flipper_s_stop_is_three_presses_of_ctrl_c_and_nothing_else():
    assert flipper.BROADCAST_CAPABILITIES[BroadcastVerb.STOP_ALL] == ((), "\x03\x03\x03")


def test_stop_all_writes_three_presses_to_a_flipper_in_one_write_and_asks_nothing(bench):
    boards = plugged(bench, ("COM3", "marauder"), ("COM4", "flipper"))
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [(c.port, c.lines, c.danger) for c in plan.concrete] == [
        ("COM3", ("stopscan",), ""), ("COM4", ("\x03\x03\x03",), "")]
    assert plan.skipped == []
    assert [(r.port, r.status, r.written, r.of) for r in results] == [
        ("COM3", "sent", 1, 1), ("COM4", "sent", 1, 1)]
    assert (boards["COM3"].wire, boards["COM4"].wire) == (["stopscan"], [PRESSES])


def test_stop_all_from_the_workspace_reaches_a_marauder_and_a_flipper(ws):
    marauder, flipper_board = marauder_and_flipper(ws)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    said = answer.get_json()
    assert (said["sent"], said["failed"], said["unknown"], said["skipped"]) == (2, 0, 0, 0)
    assert said["skipped_boards"] == []
    assert (marauder.wire, flipper_board.wire) == (["stopscan\n"], [PRESSES])


# -- the presses are shown as the key ---------------------------------------------------------

SHOWN = "Ctrl+C Ctrl+C Ctrl+C"


def test_the_list_of_intents_shows_the_key_and_signs_the_presses_themselves(ws):
    marauder_and_flipper(ws)

    stop = intents(ws)["stop_all"]

    assert stop["plan"]["boards"] == [
        {"port": "COM7", "firmware": "marauder", "lines": ["stopscan"], "danger": ""},
        {"port": "COM8", "firmware": "flipper", "lines": [SHOWN], "danger": ""}]
    boards = [["COM7", "marauder", ["stopscan"], 1], ["COM8", "flipper", ["\x03\x03\x03"], 2]]
    assert stop["signature"] == hashlib.sha256(
        json.dumps(["stop_all", boards]).encode("utf-8")).hexdigest()
    assert "\x03" not in json.dumps(stop["plan"], ensure_ascii=False)


def test_what_a_person_is_asked_about_shows_the_key(bench):
    plugged(bench, ("COM3", "marauder"), ("COM4", "flipper"))

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert plan.to_send == f"STOP ALL\nCOM3 (marauder): stopscan\nCOM4 (flipper): {SHOWN}"


def test_the_answer_the_record_and_the_event_show_the_key_and_no_byte_of_it(ws):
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


# -- what the app says of a Flipper it sent its stop ------------------------------------------

def sent_words(port):
    return (
        f"Ctrl+C went to {port} three times. Whether the Flipper stopped is not known: the app "
        "does not read its answer. Ctrl+C ends a command running at its command line, such as "
        "subghz rx, rfid emulate or ir rx. It does not close an app open on the Flipper, and it "
        "does not leave the nfc shell. To leave an app, press Back on the Flipper. In a Sub-GHz "
        "chat the Flipper sends its leave message before it stops.")


def says_it_stopped(result: dict) -> bool:
    """Whether *result* says the Flipper stopped: as its status, or in its words other than
    the ones that say it is not known."""
    words = result["detail"].replace("Whether the Flipper stopped is not known", "")
    return result["status"] == "stopped" or "stopped" in words.lower()


def marked_a_flipper(ws, port="COM8"):
    """The person said the board on *port* is a Flipper Zero, so its DTR line is high."""
    ws.dm.set_firmware(port, "flipper", forced=True)
    assert ws.conns[port].dtr is True


def test_a_flipper_sent_its_stop_is_said_to_have_been_sent_it_and_no_more(ws):
    marauder_and_flipper(ws)
    marked_a_flipper(ws)

    answer = send(ws, "stop_all")

    assert answer.status_code == 200
    assert answer.get_json()["results"] == [
        {"port": "COM7", "firmware": "marauder", "lines": ["stopscan"], "status": "sent",
         "written": 1, "of": 1, "detail": ""},
        {"port": "COM8", "firmware": "flipper", "lines": [SHOWN], "status": "sent",
         "written": 1, "of": 1, "detail": sent_words("COM8")}]
    assert not any(says_it_stopped(result) for result in answer.get_json()["results"])


# -- every way to STOP ALL --------------------------------------------------------------------

class FlipperBoard(Board):
    """A Flipper's port: what reached it, and its DTR line as the app last set it."""

    dtr = False

    def set_dtr(self, value: bool) -> None:
        self.dtr = value


def a_flipper(bench, port="COM4", *, marked=True) -> FlipperBoard:
    """A Flipper on *port*, connected and identified. *marked*: a person said it is a Flipper
    Zero, so its DTR line is high."""
    board = bench.plug(port, "flipper", board=FlipperBoard(port))
    if marked:
        bench.dm.set_firmware(port, "flipper", forced=True)
        assert board.dtr is True
    return board


def test_a_flipper_s_own_stop_all_is_the_same_presses_and_words(bench):
    board = a_flipper(bench)
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan_for_port("COM4", BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, origin=PERSON)

    assert [(c.port, c.lines, c.danger) for c in plan.concrete] == [
        ("COM4", ("\x03\x03\x03",), "")]
    assert [(r.status, r.detail, r.written, r.of) for r in results] == [
        ("sent", sent_words("COM4"), 1, 1)]
    assert board.wire == [PRESSES]


def test_stop_all_named_for_a_flipper_alone_goes_to_it_alone(ws):
    marauder, flipper_board = marauder_and_flipper(ws)
    marked_a_flipper(ws)

    answer = send(ws, "stop_all", ports=["COM8"])

    assert [(result["port"], result["status"], result["detail"])
            for result in answer.get_json()["results"]] == [
        ("COM8", "sent", sent_words("COM8"))]
    assert (marauder.wire, flipper_board.wire) == ([], [PRESSES])


def test_a_flipper_whose_firmware_is_not_known_is_still_left_out(bench):
    board = bench.plug("COM4", "", board=FlipperBoard("COM4"))
    bench.dm.get_device("COM4").board_type = BoardType.FLIPPER_ZERO
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, origin=PERSON)

    assert (plan.concrete, plan.skipped, results) == (
        [], [("COM4", "(unknown)", "firmware unknown")], [])
    assert board.wire == []


def test_stop_all_waits_for_a_run_that_holds_a_flipper_and_presses_after_it(
        bench, monkeypatch, released):
    board = a_flipper(bench)
    # The limit is handed in, and it is never reached here: the stop waits for the run.
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 3600.0)
    eng = BroadcastEngine(bench.dm, _Bus())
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
        ("COM4", "sent", sent_words("COM4"))]
    assert board.wire == ["subghz rx", PRESSES]


# -- the end of a wardrive --------------------------------------------------------------------

def test_a_wardrive_takes_a_flipper_s_presses_as_its_stop():
    assert scan_commands_for("flipper").stop == CTRL_C * 3


def test_the_end_of_a_wardrive_writes_nothing_to_a_flipper_and_raises_nothing():
    conn = real_connection("COM4")
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port="COM4", firmware="flipper"), conn, owner="devices")
    identified(dm, "COM4")
    run = MultiWardriveController(dm, io.StringIO())
    run.add_board("COM4", firmware="flipper")
    run.start()
    assert run.errors == []
    conn._serial.written.clear()

    run.stop()

    # A line of presses is no line: the serial layer refuses it before it writes a byte.
    assert conn._serial.written == []
    assert conn.is_connected
