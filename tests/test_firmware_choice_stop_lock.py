"""STOP ALL must never wait for firmware change listeners. A choice waits at most for the
current STOP ALL write.
"""
from __future__ import annotations

import threading

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def test_stop_all_finishes_while_a_choice_listener_is_stuck(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    inside, release = threading.Event(), threading.Event()

    def stuck(_device):
        inside.set()
        release.wait(30)

    bench.dm.on_device_changed(stuck)
    chooser = threading.Thread(target=lambda: bench.dm.set_firmware(
        PORT, "ghost-esp", forced=True, require_live=True), daemon=True)
    chooser.start()
    assert inside.wait(10)

    done = []
    stopper = threading.Thread(target=lambda: done.extend(
        engine.dispatch(plan, origin=Origin.BROADCAST)), daemon=True)
    stopper.start()
    stopper.join(20)
    alive = stopper.is_alive()
    release.set()
    chooser.join(10)
    assert not alive
    assert board.wire == ["stop"] and done[0].status == "sent"


def test_a_choice_waits_for_the_one_write_in_flight_then_cuts_the_rest(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "lxveos", board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    writing, finish = threading.Event(), threading.Event()
    chosen = []

    def slow_first_write():
        writing.set()
        finish.wait(30)

    board.on_write = slow_first_write
    stopper = threading.Thread(target=lambda: chosen.append(
        engine.dispatch(plan, origin=Origin.BROADCAST)), daemon=True)
    stopper.start()
    assert writing.wait(10)
    chooser = threading.Thread(target=lambda: chosen.append(bench.dm.set_firmware(
        PORT, "ghost-esp", forced=True, require_live=True)), daemon=True)
    chooser.start()
    chooser.join(0.5)
    waited = chooser.is_alive()  # it waits on the write in flight
    finish.set()
    chooser.join(10)
    stopper.join(30)
    assert waited and not chooser.is_alive() and not stopper.is_alive()
    result = next(r for r in chosen if isinstance(r, list))[0]
    assert board.wire == ["evilportal stop"]
    assert result.written == 1 and "may still be transmitting" in result.detail
