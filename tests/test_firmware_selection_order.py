"""Firmware changes and STOP ALL keep a line's firmware and line state together."""
from __future__ import annotations

import threading

from src.core import action_resolver
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from src.models.device import BoardType, Device
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"
WORD = "qzxkvw"


class LineBoard(Board):
    def __init__(self, port):
        super().__init__(port)
        self.sent = []

    def set_dtr(self, value):
        self.dtr = value

    def write(self, text):
        self.sent.append((text, self.line_ending))
        super().write(text)

    def write_bytes(self, payload):
        self.sent.append((payload, self.dtr))
        super().write_bytes(payload)


def test_identify_cannot_change_the_firmware_between_stop_selection_and_write(monkeypatch):
    bench = Bench(monkeypatch)
    bench.dm._probe_word = lambda: WORD
    bench.dm.add_device(Device(port=PORT, firmware="marauder",
                               board_type=BoardType.FLIPPER_ZERO))
    board = bench.plug(PORT, board=LineBoard(PORT), known=False)
    asked = threading.Event()
    board.on_write = asked.set
    identified = []
    probe = threading.Thread(target=lambda: identified.append(
        bench.dm.identify(PORT, origin=Origin.PERSON, timeout=10, settle=0)), daemon=True)
    probe.start()
    assert asked.wait(10)

    engine = BroadcastEngine(bench.dm, _Bus())
    original = action_resolver._never_sent
    answered = []

    def answer_before_write(port, line):
        if not answered:
            answered.append(True)
            board.prints(f"could not find command `{WORD}`, try `help`")
            probe.join(0.1)
            assert probe.is_alive(), "Identify changed firmware inside the stop line"
        return original(port, line)

    monkeypatch.setattr(action_resolver, "_never_sent", answer_before_write)
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)
    probe.join(10)

    assert identified and identified[0].identified
    assert board.sent[-1] == ("stopscan", "\n")
    assert result.status == "sent" and result.firmware == "marauder"
    assert bench.dm.get_device(PORT).firmware == "flipper"


def test_a_chosen_flipper_line_is_high_before_stop_can_select_it(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    original = bench.dm._set_line
    finished = threading.Event()
    results = []
    stopper = None

    def try_stop_before_line_is_set(port):
        nonlocal stopper
        stopper = threading.Thread(target=lambda: (results.extend(
            engine.dispatch(plan, origin=Origin.BROADCAST)), finished.set()), daemon=True)
        stopper.start()
        assert not finished.wait(0.1), "STOP ALL selected before the line was set"
        return original(port)

    monkeypatch.setattr(bench.dm, "_set_line", try_stop_before_line_is_set)
    assert bench.dm.set_firmware(PORT, "flipper", forced=True, require_live=True)
    assert stopper is not None, "firmware choice must set its line before it returns"
    stopper.join(10)

    assert finished.is_set()
    assert board.sent[-1] == (b"\x03\x03\x03", True)
    assert results[0].status == "sent" and results[0].firmware == "flipper"


def test_replacement_record_waits_until_the_selected_stop_line_is_sent(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    original = action_resolver._never_sent
    replacing = []

    def replace_before_write(port, line):
        if not replacing:
            thread = threading.Thread(target=lambda: bench.dm.add_device(
                Device(port=PORT, firmware="flipper")), daemon=True)
            replacing.append(thread)
            thread.start()
            thread.join(0.1)
            assert thread.is_alive(), "a new record moved firmware under the stop line"
        return original(port, line)

    monkeypatch.setattr(action_resolver, "_never_sent", replace_before_write)
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)
    replacing[0].join(10)

    assert board.sent, result.detail
    assert board.sent[-1] == ("stopscan", "\n")
    assert result.status == "sent" and result.firmware == "marauder"
    assert bench.dm.get_device(PORT).firmware == "flipper"


def test_attached_replacement_waits_until_the_selected_stop_line_is_sent(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    original = action_resolver._never_sent
    replacing = []

    def attach_before_write(port, line):
        if not replacing:
            new_board = LineBoard(PORT)
            new_board.connect()
            thread = threading.Thread(target=lambda: bench.dm.attach_connection(
                Device(port=PORT, firmware="flipper"), new_board), daemon=True)
            replacing.append(thread)
            thread.start()
            thread.join(0.1)
            assert bench.dm.get_device(PORT).firmware == "marauder"
        return original(port, line)

    monkeypatch.setattr(action_resolver, "_never_sent", attach_before_write)
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)
    replacing[0].join(10)

    assert board.sent and board.sent[-1] == ("stopscan", "\n")
    assert result.status == "sent" and result.firmware == "marauder"
    assert bench.dm.get_device(PORT).firmware == "flipper"
