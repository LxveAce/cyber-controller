"""A STOP ALL that waits for its port still goes out when the board gets another name meanwhile:
in the words of the name the board has when the port is let go."""
from __future__ import annotations

import pytest

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from tests.test_broadcast import _Bus, joined_to_the_end  # noqa: F401
from tests.test_firmware_choice_stop_lock import LineBoard
from tests.test_target_action_run import Bench

PORT = "TEST_PORT"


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

    with bench.dm.hold(PORT, bench.dm.bind(PORT)):
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
        assert bench.dm.set_firmware(PORT, after, forced=forced)
        assert board.wire == []

    stop, = bench.dm.owed_stops()
    assert board.wire == wire
    assert (stop["state"], stop["firmware"]) == ("sent" if wire else "not_sent", whose)
    assert stop["written"] == len(wire)
    if wire:
        assert (list(stop["lines"]), stop["of"]) == (wire, len(wire))
