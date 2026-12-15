"""What STOP ALL reports from a Flipper port after its presses go out."""

import queue
import threading

import pytest

from src.core.broadcast import CHOSEN_STOP_IDENTIFIED, BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from src.core.serial_handler import SerialConnection
from src.protocols import flipper
from src.ui.web.broadcast_api import _sent
from tests.test_broadcast import _Bus
from tests.test_flipper_stop_lines import LINES
from tests.test_serial_handler import _run_reader
from tests.test_stop_all_reaches_a_flipper import FlipperBoard, says_it_stopped
from tests.test_target_action_run import Bench, not_written
from tests.test_web_broadcast_intents import (  # noqa: F401
    marauder_and_flipper,
    safety_settings,
    send,
    ws,
)


class QueuedSerial:
    is_open = True

    def __init__(self):
        self.chunks = queue.Queue()

    @property
    def in_waiting(self):
        return 0

    def read(self, _n):
        return self.chunks.get()

    def feed(self, text):
        data = text.encode()
        for at in range(0, len(data), 64):
            self.chunks.put(data[at:at + 64])


@pytest.mark.parametrize("line,meaning", LINES)
@pytest.mark.parametrize("whole", [False, True], ids=["chat-row", "line-cut-by-cr"])
def test_a_chat_message_reaches_the_listener_through_the_serial_reader(
        monkeypatch, line, meaning, whole):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    serial = QueuedSerial()
    reader = SerialConnection("TEST-FRAME")
    reader._serial = serial
    done = threading.Event()
    expected = line if whole else " " + line

    def forward(text):
        board.prints(text)
        if text == expected:
            done.set()

    reader.on_line(forward)
    thread = _run_reader(reader)
    board.on_write = lambda: (serial.feed("\r" + " " * 80 + "\r " +
                                          ("name\r" if whole else "") + line + "\n"),
                              done.wait())
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0,
                             prints_from_air=lambda port: None)
    try:
        result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
    finally:
        reader._stop_event.set()
        serial.chunks.put(b"")
        thread.join()

    assert result.status == "sent"
    assert not says_it_stopped({"status": result.status, "detail": result.detail})
    if whole:
        assert result.said == flipper.without_colour(line)
        assert result.detail == flipper.STOP_ALL_PRINTED.format(
            port="COM4", meaning=meaning, air=flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR
        ) + " " + CHOSEN_STOP_IDENTIFIED
    else:
        assert result.said is None
        assert result.detail == (flipper.STOP_ALL_PRINTED_NOTHING.format(port="COM4", n=0)
                                 + " " + CHOSEN_STOP_IDENTIFIED)


@pytest.mark.parametrize("line,meaning", LINES)
@pytest.mark.parametrize("position", ["first", "middle", "last"])
def test_the_first_matching_line_wins_wherever_a_chat_line_arrives(
        monkeypatch, line, meaning, position):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    serial = QueuedSerial()
    reader = SerialConnection("TEST-FRAME")
    reader._serial = serial
    done = threading.Event()

    def forward(text):
        board.prints(text)
        if text == line:
            done.set()

    reader.on_line(forward)
    thread = _run_reader(reader)

    def print_after_write():
        if position != "first":
            board.prints("Reading stopped")
        serial.feed("\r" + " " * 80 + "\r name\r" + line + "\n")
        done.wait()
        if position != "last":
            board.prints("Exit chat")

    board.on_write = print_after_write
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0,
                             prints_from_air=lambda port: None)
    try:
        result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
    finally:
        reader._stop_event.set()
        serial.chunks.put(b"")
        thread.join()

    first = line if position == "first" else "Reading stopped"
    first_meaning = meaning if position == "first" else "its RFID read ends"
    assert result.said == flipper.without_colour(first)
    assert result.detail == flipper.STOP_ALL_PRINTED.format(
        port="COM4", meaning=first_meaning, air=flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR
    ) + " " + CHOSEN_STOP_IDENTIFIED


def test_a_marauder_sends_its_stop_while_a_flipper_listens(monkeypatch):
    bench = Bench(monkeypatch)
    marauder = bench.plug("COM3", "marauder")
    flipper_board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    pressed = threading.Event()
    marauder_sent = threading.Event()
    flipper_board.on_write = lambda: (pressed.set(), marauder_sent.wait())
    observed = []

    def marauder_write():
        pressed.wait()
        observed.append(any(cb.__name__ == "on_line" for cb in flipper_board._listeners))
        marauder_sent.set()

    marauder.on_write = marauder_write
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    results = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert observed == [True]
    assert [(r.port, r.status) for r in results] == [("COM3", "sent"), ("COM4", "sent")]


def test_a_manually_marked_board_can_print_a_flipper_prompt_without_stopping(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "marauder", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    board.on_write = lambda: board.prints(">: ^C")
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0,
                             prints_from_air=lambda port: None)

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert result.status == "sent" and result.said == ">: ^C"
    assert flipper.NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR in result.detail
    assert not says_it_stopped({"status": result.status, "detail": result.detail})


def test_the_first_flipper_line_is_shown_without_claiming_a_stop(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    board.on_write = lambda: [board.prints(line) for line in (
        "...", "Packets received 4", ">: ^C")]
    bus = _Bus()
    listeners = list(board._listeners)
    engine = BroadcastEngine(bench.dm, bus, answer_seconds=0,
                             prints_from_air=lambda port: ())

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert (result.status, result.said, result.detail) == (
        "sent", "Packets received 4",
        flipper.STOP_ALL_PRINTED.format(
            port="COM4", meaning="its Sub-GHz receive ends",
            air=flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR) + " " + CHOSEN_STOP_IDENTIFIED)
    assert not says_it_stopped({"status": result.status, "detail": result.detail})
    assert board._listeners == listeners
    event = next(payload for topic, payload in bus.events if topic == "action.executed")
    assert event["said"] == "Packets received 4"


def test_the_route_includes_the_line_the_flipper_port_printed(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    board.on_write = lambda: board.prints(">: ^C")
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    plan = engine.plan(BroadcastVerb.STOP_ALL)

    results = engine.dispatch(plan, origin=Origin.PERSON)

    assert _sent(plan, results)["results"][0]["said"] == ">: ^C"


def test_a_line_before_the_listener_does_not_enter_the_account(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    board.prints("Reading stopped")
    board.on_write = lambda: board.prints("Exit chat")
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert result.said == "Exit chat"


def test_a_failed_write_removes_the_listener_without_using_the_answer(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    listeners = list(board._listeners)
    board.fails(1, not_written("\x03\x03\x03"))
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert result.status == "failed" and result.said is None
    assert board._listeners == listeners


def test_no_answer_keeps_the_sent_status_and_leaves_no_listener(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    listeners = list(board._listeners)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert result.status == "sent" and result.said is None
    assert result.detail == (flipper.STOP_ALL_PRINTED_NOTHING.format(port="COM4", n=0)
                             + " " + CHOSEN_STOP_IDENTIFIED)
    assert board._listeners == listeners


def test_the_account_waits_for_a_line_after_the_write(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"))
    bench.dm.set_firmware("COM4", "flipper", forced=True)
    wrote = threading.Event()
    board.on_write = wrote.set
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=2)
    answer = []
    thread = threading.Thread(target=lambda: answer.extend(engine.dispatch(
        engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)))

    thread.start()
    wrote.wait()
    board.prints("Reading stopped")
    thread.join()

    assert answer[0].said == "Reading stopped"
    assert answer[0].status == "sent"


def test_the_hub_uses_the_proven_connection_air_record_in_its_words(ws):  # noqa: F811
    _marauder, board = marauder_and_flipper(ws)
    ws.dm.set_firmware("COM8", "flipper", forced=True)
    wire = ws.dm.bind("COM8").wire
    wire.answered_on = wire.epoch
    written = board.write_bytes

    def answer(payload):
        written(payload)
        board.emit("Reading stopped")

    board.write_bytes = answer
    assert ws.hub.ingestor.prints_from_air("COM8") == ()
    device = ws.dm.get_device("COM8")
    before = (device.arm_state, tuple(device.seen_running), ws.dm.gate("COM8"),
              ws.hub.ingestor.prints_from_air("COM8"),
              ws.hub.broadcast.plan(BroadcastVerb.STOP_ALL).signature)

    result = next(row for row in send(ws, "stop_all").get_json()["results"]
                  if row["port"] == "COM8")

    assert result["said"] == "Reading stopped"
    assert flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR in result["detail"]
    assert (device.arm_state, tuple(device.seen_running), ws.dm.gate("COM8"),
            ws.hub.ingestor.prints_from_air("COM8"),
            ws.hub.broadcast.plan(BroadcastVerb.STOP_ALL).signature) == before
