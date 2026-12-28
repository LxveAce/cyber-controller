"""A STOP ALL that waits for its port still goes out when the board gets another name meanwhile:
in the words of the name the board has when the port is let go."""
from __future__ import annotations

from contextlib import nullcontext

import pytest

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb, waiting_stop_sends
from src.core.device_manager import Origin
from src.protocols import PROTOCOLS
from tests.test_broadcast import _Bus, joined_to_the_end  # noqa: F401
from tests.test_firmware_choice_stop_lock import LineBoard
from tests.test_target_action_run import Bench
from tests.test_web_broadcast_intents import send, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

PORT = "TEST_PORT"


def test_the_activity_record_has_the_line_that_went(ws, monkeypatch, joined_to_the_end):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    board = ws.open("COM7", "marauder")
    ws.start()
    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        assert send(ws, "stop_all").get_json()["owed"] == 1
        assert ws.dm.set_firmware("COM7", "ghost-esp", forced=True)

    assert board.wire == ["stop\n"]
    (went,), (line,) = ([facts for action, facts in ws.audit.records if action == kept]
                        for kept in ("stop_all_owed_sent", "broadcast_intent"))
    assert (went["firmware"], went["firmware_chosen"], went["written"], went["of"]) == (
        "ghost-esp", True, 1, 1)
    assert (line["command"], line["status"], line["written"]) == ("stop", "sent", 1)


def test_a_name_does_not_cut_a_waiting_stop_between_its_lines(monkeypatch, joined_to_the_end):  # noqa: F811
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "lxveos", board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    named = []

    def name_it(_binding):
        named.append(bench.dm.set_firmware(PORT, "marauder", forced=True))

    with bench.dm.hold(PORT, bench.dm.bind(PORT)):
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
        monkeypatch.setattr(bench.dm, "wait_for_answer", name_it)

    stop, = bench.dm.owed_stops()
    assert named == [False, False]
    assert board.wire == ["evilportal stop", "badble stop", "disarm"]
    assert (stop["state"], stop["firmware"], stop["written"], stop["of"]) == (
        "sent", "lxveos", 3, 3)
    assert bench.dm.set_firmware(PORT, "marauder", forced=True)


OWN = {"marauder": ["stopscan"], "ghost-esp": ["stop"], "bw16": ["AT+STOP"],
       "flipper": ["\x03" * 3], "lxveos": ["evilportal stop", "badble stop", "disarm"],
       "quartermaster-node": ["#STOP"]}
NODE = ("lxvenode", "LxveNode", "lxve-node")
TAKES_NO_TEXT = ("bluejammer", "csi-sensor", "drone-mesh", "esp32-div", "flock-you", "halehound",
                 "meshtastic", "nrf-bluenullifier2")


@pytest.mark.parametrize("pressed", ["marauder", "lxveos"])
def test_what_a_waiting_stop_writes_under_every_name(
        monkeypatch, joined_to_the_end, pressed):  # noqa: F811
    """What the reviews, the route and the older page say of a waiting stop, read at the wire."""
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    wire, foretold, why = {}, {}, {}
    for name in dict.fromkeys((*PROTOCOLS, *NODE, "", "never-heard-of")):
        bench = Bench(monkeypatch)
        board = bench.plug(PORT, pressed, board=LineBoard(PORT), known=False)
        monkeypatch.setattr(bench.dm, "wait_for_answer", lambda _binding: None)
        engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
        with bench.dm.hold(PORT, bench.dm.bind(PORT)):
            engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
            assert bench.dm.set_firmware(PORT, name, forced=False)
            foretold[name] = list(waiting_stop_sends(bench.dm, PORT)[1])
        wire[name] = [line.decode() if isinstance(line, bytes) else line for line in board.wire]
        why[name] = bench.dm.owed_stops()[0]["detail"]
        bench.dm.close_connection(PORT)

    assert {name: wire[name] for name in NODE} == dict.fromkeys(NODE, [])
    assert {name: wire[name] for name in OWN} == OWN
    others = wire.keys() - OWN.keys() - set(NODE)
    assert {name: wire[name] for name in others if not set(wire[name]) <= set(OWN[pressed])} == {}
    assert wire[""] == wire["never-heard-of"] == OWN[pressed]
    assert {name: wire[name] for name in TAKES_NO_TEXT} == dict.fromkeys(TAKES_NO_TEXT, [])
    assert foretold == wire
    assert {why[name] for name in NODE} == {"The port belongs to a node now. Nothing was sent."}
    assert {why[name] for name in TAKES_NO_TEXT} == {
        f"The device on {PORT} has no text command channel. Nothing was sent."}


@pytest.mark.parametrize("held", [False, True], ids=["port free", "port held"])
def test_what_a_new_press_writes_under_every_name(
        monkeypatch, joined_to_the_end, held):  # noqa: F811
    """The row, the reviews and the route say this of a press of STOP ALL, read at the wire."""
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    wire, left = {}, {}
    for name in dict.fromkeys((*PROTOCOLS, *NODE, "", "never-heard-of")):
        bench = Bench(monkeypatch)
        board = bench.plug(PORT, name, board=LineBoard(PORT), known=False)
        monkeypatch.setattr(bench.dm, "wait_for_answer", lambda _binding: None)
        engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
        with bench.dm.hold(PORT, bench.dm.bind(PORT)) if held else nullcontext():
            engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
            assert not (held and board.wire)
            left[name] = waiting_stop_sends(bench.dm, PORT) is not None
        wire[name] = [line.decode() if isinstance(line, bytes) else line for line in board.wire]
        bench.dm.close_connection(PORT)

    assert {name: lines for name, lines in wire.items() if lines} == OWN
    assert {name for name, waits in left.items() if waits} == (set(OWN) if held else set())


@pytest.mark.parametrize("before, after, forced, wire, whose", [
    ("marauder", "ghost-esp", True, ["stop"], "ghost-esp"),
    ("marauder", "lxveos", True, ["evilportal stop", "badble stop", "disarm"], "lxveos"),
    ("lxveos", "marauder", True, ["stopscan"], "marauder"),
    ("marauder", "", False, ["stopscan"], "marauder"),
    ("marauder", "bruce", False, ["stopscan"], "marauder"),
    ("marauder", "lxvenode", False, [], "marauder"),
], ids=["one line", "more lines", "fewer lines", "no name", "a name with no stop line",
        "a node, whose port takes no stop"])
def test_a_new_name_does_not_lose_an_owed_stop(
        monkeypatch, joined_to_the_end, before, after, forced, wire, whose):  # noqa: F811
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, before, board=LineBoard(PORT), known=False)
    bus = _Bus()
    engine = BroadcastEngine(bench.dm, bus, answer_seconds=0)
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    assert waiting_stop_sends(bench.dm, PORT) is None
    with bench.dm.hold(PORT, bench.dm.bind(PORT)):
        plan = engine.plan(BroadcastVerb.STOP_ALL)
        engine.dispatch(plan, origin=Origin.PERSON)
        assert waiting_stop_sends(bench.dm, PORT) == (before, plan.concrete[0].lines)
        foretold = waiting_stop_sends(bench.dm, PORT, after)
        assert bench.dm.set_firmware(PORT, after, forced=forced)
        assert waiting_stop_sends(bench.dm, PORT) == foretold == (whose, tuple(wire))
        assert board.wire == []
    assert waiting_stop_sends(bench.dm, PORT) is None

    stop, = bench.dm.owed_stops()
    assert board.wire == wire
    assert (stop["state"], stop["firmware"]) == ("sent" if wire else "not_sent", whose)
    assert stop["written"] == len(wire)
    if wire:
        assert (list(stop["lines"]), stop["of"]) == (wire, len(wire))
