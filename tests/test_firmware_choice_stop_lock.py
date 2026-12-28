"""STOP ALL must never wait for firmware change listeners. A choice waits at most for the
current STOP ALL write, and is refused while a stop has lines to come.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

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


def during_the_first_write(monkeypatch, firmware, act, *, forced=False):
    """A STOP ALL whose first write is slow, and *act* on the device manager asked for in that
    write. Gives the board, whether *act* waited, what it returned and the stop's result."""
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "" if forced else firmware, board=LineBoard(PORT), known=False)
    if forced:
        assert bench.dm.set_firmware(PORT, firmware, forced=True)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    writing, finish = threading.Event(), threading.Event()
    results, answers = [], []

    def slow_first_write():
        writing.set()
        finish.wait(30)

    board.on_write = slow_first_write
    stopper = threading.Thread(target=lambda: results.extend(
        engine.dispatch(plan, origin=Origin.BROADCAST)), daemon=True)
    stopper.start()
    assert writing.wait(10)
    chooser = threading.Thread(target=lambda: answers.append(act(bench.dm)), daemon=True)
    chooser.start()
    chooser.join(0.5)
    waited = chooser.is_alive()
    finish.set()
    chooser.join(10)
    stopper.join(30)
    assert not chooser.is_alive() and not stopper.is_alive()
    return bench, board, waited, answers[0], results[0]


def named(name, transition=None):
    return lambda dm: dm.set_firmware(PORT, name, forced=True, require_live=True,
                                      transition=transition)


LXVEOS = ["evilportal stop", "badble stop", "disarm"]


def test_a_choice_waits_for_the_one_write_in_flight_and_does_not_cut_the_rest(monkeypatch):
    transition = {}
    bench, board, waited, taken, result = during_the_first_write(
        monkeypatch, "lxveos", named("ghost-esp", transition))
    assert (waited, taken, transition) == (True, False, {"refused": "stop"})
    assert bench.dm.get_device(PORT).firmware == "lxveos"
    assert board.wire == LXVEOS
    assert (result.status, result.written, result.of) == ("sent", 3, 3)
    assert bench.dm.set_firmware(PORT, "ghost-esp", forced=True), "the stop has ended"


def test_no_choice_comes_in_as_the_first_line_lets_the_name_go(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "lxveos", board=LineBoard(PORT), known=True)
    firmware_choice, answers = bench.dm.firmware_choice, []

    @contextmanager
    def named_at_once(port):
        with firmware_choice(port):
            yield
        if board.wire and not answers:
            answers.append(None)
            answers[0] = bench.dm.set_firmware(port, "ghost-esp", forced=True)

    monkeypatch.setattr(bench.dm, "firmware_choice", named_at_once)
    engine = BroadcastEngine(bench.dm, _Bus())
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)
    assert answers == [False]
    assert (board.wire, result.status) == (LXVEOS, "sent")


def test_a_choice_is_not_removed_between_the_lines_of_a_stop(monkeypatch):
    transition = {}
    bench, board, waited, restored, result = during_the_first_write(
        monkeypatch, "lxveos",
        lambda dm: dm.clear_firmware_choice(PORT, transition=transition), forced=True)
    assert (waited, restored, transition) == (True, None, {"refused": "stop"})
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("lxveos", True)
    assert board.wire == LXVEOS
    assert (result.status, result.written, result.of) == ("sent", 3, 3)
    assert bench.dm.clear_firmware_choice(PORT) == "", "the stop has ended"


def test_a_choice_during_a_stop_of_one_line_waits_for_it_and_is_taken(monkeypatch):
    bench, board, waited, taken, result = during_the_first_write(
        monkeypatch, "marauder", named("ghost-esp"))
    assert (waited, taken) == (True, True)
    assert bench.dm.get_device(PORT).firmware == "ghost-esp"
    assert (board.wire, result.status) == (["stopscan"], "sent")


def test_a_name_is_taken_again_after_a_stop_that_broke_on_its_second_line(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "lxveos", board=LineBoard(PORT), known=True)
    board.fails(2, OSError("the port went"))
    engine = BroadcastEngine(bench.dm, _Bus())
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)
    assert result.written == 1 and board.wire == LXVEOS[:1]
    assert bench.dm.set_firmware(PORT, "ghost-esp", forced=True)
