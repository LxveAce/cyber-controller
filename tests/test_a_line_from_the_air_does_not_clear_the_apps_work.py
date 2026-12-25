"""A line that a nearby device can make a Flipper print never ends the app's record of what it
started on that Flipper.

A Sub-GHz chat prints what it receives as it came, a carriage return among it, on the console
the Flipper answers on (subghz_cli.c, the chat's receive loop). So a device in the chat can
write a whole line that reads as the prompt taking a press, or as a command ending. The record
of what the app started, and the lamp's "not seen to stop", stay until the app has a reason
the air cannot give.
"""

import time

import pytest

from src.core import arm_gate, broadcast
from src.core.broadcast import BroadcastEngine, BroadcastStatus, BroadcastVerb
from src.core.target_ingest import TargetIngestor
from src.protocols import flipper
from tests.ports import PERSON
from tests.test_broadcast import joined_to_the_end  # noqa: F401
from tests.test_stop_all_reaches_a_flipper import FlipperBoard
from tests.test_target_action_run import Bench

PORT = "COM4"
WORK = "rfid emulate EM4100 0102030405"
# What a device in the chat sends: its own name, a carriage return, then the prompt after a
# press. The serial reader cuts the line at the return, so the board hands this line whole.
FROM_THE_AIR = ">: ^C"


@pytest.fixture
def bench(monkeypatch):
    bench = Bench(monkeypatch)
    # The hub's ingestor knows the device manager, and through it whether a Flipper's command
    # line answered on this connection; the bench's own does not.
    bench.ingestor = TargetIngestor(bench.pool, devices=bench.dm)
    bench.dm.on_command_writing(bench.ingestor.note_command_writing)
    return bench


def _flipper_with_work(bench):
    """A Flipper marked by hand whose command line then answered Identify on this connection,
    which is what lets its record say that nothing printing from the air runs there."""
    board = bench.plug(PORT, "flipper", board=FlipperBoard(PORT))
    bench.dm.set_firmware(PORT, "flipper", forced=True)
    wire = bench.dm.bind(PORT).wire
    wire.answered_on = wire.epoch
    device = bench.dm.get_device(PORT)
    arm_gate.note_sent(device, WORK, time.monotonic())
    assert device.app_work is not None
    engine = BroadcastEngine(bench.dm, bench.bus, answer_seconds=0,
                             prints_from_air=bench.ingestor.prints_from_air)
    return board, device, engine


def _in_a_chat(bench):
    bench.dm.send_text(PORT, "subghz chat 433920000", origin=PERSON)
    assert bench.ingestor.prints_from_air(PORT) is None


def _lamp_says_not_seen_to_stop(device) -> bool:
    rows = arm_gate.lamp([device], time.monotonic()).get("app_work", [])
    return any(row["port"] == PORT and "not seen to stop" in row["words"] for row in rows)


def _work_kept(device) -> None:
    assert device.app_work is not None, (
        "a line a device in the chat can write ended the record of what the app started")
    assert device.app_work.last_command == WORK
    assert device.app_work.stop_sent_time is not None
    assert _lamp_says_not_seen_to_stop(device)


def test_a_line_from_the_air_with_no_stop_asked_leaves_the_work(bench):
    board, device, engine = _flipper_with_work(bench)

    for line in (FROM_THE_AIR, "Emulation stopped", "Exit chat", "Packets received 3"):
        board.prints(line)

    assert device.app_work is not None
    assert device.app_work.last_command == WORK
    assert _lamp_says_not_seen_to_stop(device)


def test_a_line_from_the_air_after_stop_all_leaves_the_work(bench):
    board, device, engine = _flipper_with_work(bench)
    _in_a_chat(bench)
    board.on_write = lambda: board.prints(FROM_THE_AIR)

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert result.status == "sent"
    assert result.said == FROM_THE_AIR
    assert flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR in result.detail
    _work_kept(device)


def test_a_line_from_the_air_after_an_owed_stop_leaves_the_work(
        bench, monkeypatch, joined_to_the_end):  # noqa: F811
    board, device, engine = _flipper_with_work(bench)
    _in_a_chat(bench)
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    with bench.dm.hold(PORT, bench.dm.bind(PORT)):
        [owed] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
        assert owed.status is BroadcastStatus.OWED
        board.on_write = lambda: board.prints(FROM_THE_AIR)

    [stop] = bench.dm.owed_stops()
    assert stop["state"] == "sent"
    assert flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR in stop["detail"]
    _work_kept(device)


def test_the_board_s_own_answer_with_nothing_printing_from_the_air_ends_the_work(bench):
    board, device, engine = _flipper_with_work(bench)
    assert bench.ingestor.prints_from_air(PORT) == ()
    board.on_write = lambda: board.prints("Emulation stopped")

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert result.status == "sent"
    assert result.detail.startswith(flipper.STOP_ALL_PRINTED.format(
        port=PORT, meaning="its RFID emulation ends",
        air=flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR))
    assert device.app_work is None
    assert not _lamp_says_not_seen_to_stop(device)


def test_the_board_s_own_answer_to_an_owed_stop_ends_the_work(
        bench, monkeypatch, joined_to_the_end):  # noqa: F811
    board, device, engine = _flipper_with_work(bench)
    assert bench.ingestor.prints_from_air(PORT) == ()
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    with bench.dm.hold(PORT, bench.dm.bind(PORT)):
        [owed] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
        assert owed.status is BroadcastStatus.OWED
        board.on_write = lambda: board.prints("Emulation stopped")

    [stop] = bench.dm.owed_stops()
    assert stop["state"] == "sent"
    assert flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR in stop["detail"]
    assert device.app_work is None
    assert not _lamp_says_not_seen_to_stop(device)


@pytest.mark.parametrize("started", ["subghz rx 433920000", "storage list /ext", "log"])
def test_after_the_app_started_something_that_prints_from_the_air_an_answer_ends_nothing(
        bench, started):
    # A Flipper prints no line that says these started, and nothing the app writes ends them
    # in its record, so for the rest of the connection no answer can be told from the air.
    board, device, engine = _flipper_with_work(bench)
    bench.dm.send_text(PORT, started, origin=PERSON)
    assert bench.ingestor.prints_from_air(PORT) is None
    board.on_write = lambda: board.prints(">: ^C")

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)

    assert result.status == "sent"
    _work_kept(device)


def _prints_before_the_presses(bench, monkeypatch, board, line):
    """*board* prints *line* once the STOP ALL listener is on and before the presses go: an
    earlier command's line that arrives late."""
    press = bench.dm.send_interrupt

    def late_line_then_press(*args, **kwargs):
        board.prints(line)
        return press(*args, **kwargs)

    monkeypatch.setattr(bench.dm, "send_interrupt", late_line_then_press)


def _stop_all(engine, bench, monkeypatch, *, owed, after_write=None):
    if not owed:
        if after_write is not None:
            bench.boards[PORT].on_write = after_write
        result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
        return result.status, result.said
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    with bench.dm.hold(PORT, bench.dm.bind(PORT)):
        [owed_result] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
        assert owed_result.status is BroadcastStatus.OWED
        if after_write is not None:
            bench.boards[PORT].on_write = after_write
    [stop] = bench.dm.owed_stops()
    return stop["state"], stop.get("said")


@pytest.mark.parametrize("owed", [False, True], ids=["live", "owed"])
def test_an_answer_heard_before_the_presses_went_ends_nothing(
        bench, monkeypatch, joined_to_the_end, owed):  # noqa: F811
    board, device, engine = _flipper_with_work(bench)
    assert bench.ingestor.prints_from_air(PORT) == ()
    _prints_before_the_presses(bench, monkeypatch, board, "Emulation stopped")

    state, said = _stop_all(engine, bench, monkeypatch, owed=owed)

    assert state == "sent"
    assert said is None
    _work_kept(device)


@pytest.mark.parametrize("owed", [False, True], ids=["live", "owed"])
def test_a_line_before_the_presses_and_one_after_end_the_work_on_the_second(
        bench, monkeypatch, joined_to_the_end, owed):  # noqa: F811
    board, device, engine = _flipper_with_work(bench)
    assert bench.ingestor.prints_from_air(PORT) == ()
    _prints_before_the_presses(bench, monkeypatch, board, "Reading stopped")

    state, said = _stop_all(engine, bench, monkeypatch, owed=owed,
                            after_write=lambda: board.prints("Emulation stopped"))

    assert state == "sent"
    assert said == "Emulation stopped"
    assert device.app_work is None
