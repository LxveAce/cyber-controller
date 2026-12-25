"""A line that a nearby device can make a Flipper print never ends the app's record of what it
started on that Flipper.

A Sub-GHz chat prints what it receives as it came, a carriage return among it, on the console
the Flipper answers on (subghz_cli.c, the chat's receive loop). So a device in the chat can
write a whole line that reads as the prompt taking a press, or as a command ending. The record
of what the app started, and the lamp's "not seen to stop", stay until the app has a reason
the air cannot give.
"""

import time

from src.core import arm_gate
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.protocols import flipper
from tests.ports import PERSON
from tests.test_stop_all_reaches_a_flipper import FlipperBoard
from tests.test_target_action_run import Bench

PORT = "COM4"
WORK = "rfid emulate EM4100 0102030405"
# What a device in the chat sends: its own name, a carriage return, then the prompt after a
# press. The serial reader cuts the line at the return, so the board hands this line whole.
FROM_THE_AIR = ">: ^C"


def _flipper_with_work(monkeypatch, prints_from_air=None):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "flipper", board=FlipperBoard(PORT))
    bench.dm.set_firmware(PORT, "flipper", forced=True)
    device = bench.dm.get_device(PORT)
    arm_gate.note_sent(device, WORK, time.monotonic())
    assert device.app_work is not None
    engine = BroadcastEngine(bench.dm, bench.bus, answer_seconds=0,
                             prints_from_air=prints_from_air or bench.ingestor.prints_from_air)
    return bench, board, device, engine


def _lamp_says_not_seen_to_stop(device) -> bool:
    rows = arm_gate.lamp([device], time.monotonic()).get("app_work", [])
    return any(row["port"] == PORT and "not seen to stop" in row["words"] for row in rows)


def test_a_line_from_the_air_with_no_stop_asked_leaves_the_work(monkeypatch):
    bench, board, device, engine = _flipper_with_work(monkeypatch)

    for line in (FROM_THE_AIR, "Emulation stopped", "Exit chat", "Packets received 3"):
        board.prints(line)

    assert device.app_work is not None
    assert device.app_work.last_command == WORK
    assert _lamp_says_not_seen_to_stop(device)


def test_a_line_from_the_air_after_stop_all_leaves_the_work(monkeypatch):
    bench, board, device, engine = _flipper_with_work(monkeypatch)
    bench.dm.send_text(PORT, "subghz chat 433920000", origin=PERSON)
    assert bench.ingestor.prints_from_air(PORT) != ()
    board.on_write = lambda: board.prints(FROM_THE_AIR)

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert result.status == "sent"
    assert result.said == FROM_THE_AIR
    assert device.app_work is not None, (
        "a line a device in the chat can write ended the record of what the app started")
    assert device.app_work.last_command == WORK
    assert device.app_work.stop_sent_time is not None
    assert _lamp_says_not_seen_to_stop(device)


def test_the_board_s_own_answer_with_nothing_printing_from_the_air_ends_the_work(monkeypatch):
    # The port's record says nothing that prints what other devices send runs on it, so the
    # line is the board's own.
    bench, board, device, engine = _flipper_with_work(monkeypatch, lambda port: ())
    board.on_write = lambda: board.prints("Emulation stopped")

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert result.status == "sent"
    assert result.detail.startswith(flipper.STOP_ALL_PRINTED.format(
        port=PORT, meaning="its RFID emulation ends",
        air=flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR)[:60])
    assert device.app_work is None
    assert not _lamp_says_not_seen_to_stop(device)
