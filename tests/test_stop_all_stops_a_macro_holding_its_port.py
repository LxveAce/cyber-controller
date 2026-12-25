"""STOP ALL from any screen stops a macro that holds the board's port, and the board's stop
line follows when the macro lets go, not when its delay would have ended."""
from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench
from tests.test_web_broadcast_intents import send, ws  # noqa: F401
from tests.test_web_target_actions import safety_settings  # noqa: F401

WAIT = 5
LONG = Macro("long", device_protocol="marauder",
             steps=[MacroStep("scanap"), MacroStep("info", delay_ms=60_000)])


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def _until(check) -> None:
    deadline = time.monotonic() + WAIT
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _wire(board) -> list[str]:
    return [line.decode() if isinstance(line, bytes) else line for line in board.wire]


def _playing(bench, tmp_path):
    """A macro on COM3 that sent its first line and waits a minute before its second."""
    board = bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    recorder = MacroRecorder(macros_dir=tmp_path)
    ended: list[tuple[bool, str]] = []
    assert recorder.play(
        LONG, lambda text: bench.dm.send_text("COM3", text, origin=Origin.STEP, bound=bound),
        complete_callback=lambda ok, message: ended.append((ok, message)),
        port="COM3", hold=lambda on_stop: bench.dm.hold("COM3", bound, on_stop=on_stop),
        firmware="marauder")
    _until(lambda: any("scanap" in line for line in _wire(board)))
    return board, ended


def _stopped_and_stop_line_followed(board, ended, began) -> None:
    _until(lambda: ended and any("stopscan" in line for line in _wire(board)))
    assert time.monotonic() - began < WAIT
    assert ended[0][0] is False and "Stopped during delay" in ended[0][1]
    lines = _wire(board)
    assert "scanap" in lines[0] and "stopscan" in lines[-1]
    assert not any("info" in line for line in lines)


def test_stop_all_through_the_broadcast_engine_stops_the_macro(bench, tmp_path):
    board, ended = _playing(bench, tmp_path)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    began = time.monotonic()

    engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    _stopped_and_stop_line_followed(board, ended, began)


def test_stop_all_from_the_desktop_broadcast_tab_stops_the_macro(bench, tmp_path, monkeypatch):
    pytest.importorskip("PyQt5.QtWidgets")
    from PyQt5.QtWidgets import QApplication, QMessageBox

    from src.ui.qt.broadcast_tab import BroadcastBar

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Yes))
    board, ended = _playing(bench, tmp_path)
    tab = BroadcastBar(BroadcastEngine(bench.dm, _Bus(), answer_seconds=0), bench.dm, _Bus())
    began = time.monotonic()

    tab._on_verb_clicked(BroadcastVerb.STOP_ALL)

    _stopped_and_stop_line_followed(board, ended, began)
    assert app is not None


def test_stop_from_the_desktop_ble_scan_stops_the_macro(bench, tmp_path):
    from src.ui.qt.ble_analyzer_tab import BleScanController

    board, ended = _playing(bench, tmp_path)
    began = time.monotonic()

    BleScanController(BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)).stop()

    _stopped_and_stop_line_followed(board, ended, began)


def test_stop_all_from_the_web_page_stops_the_macro(ws, tmp_path):  # noqa: F811
    board = ws.board("COM7", "marauder")
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.save_macro(LONG)
    ws.start(macro_recorder=recorder)
    assert ws.post("/api/macros/run", {"name": "long", "port": "COM7"}).status_code == 202
    _until(lambda: any("scanap" in line for line in _wire(board)))
    began = time.monotonic()

    answer = send(ws, "stop_all")

    assert answer.get_json()["macro_stopped"] is True
    _until(lambda: any("stopscan" in line for line in _wire(board)))
    assert time.monotonic() - began < WAIT
    assert not any("info" in line for line in _wire(board))


def test_a_hold_that_gives_no_stop_keeps_the_port_and_the_stop_is_owed(bench):
    from src.core.device_manager import PortRunning

    board = bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    inside, leave = threading.Event(), threading.Event()

    def flash():
        with bench.dm.hold("COM3", bound):
            inside.set()
            leave.wait(WAIT)

    worker = threading.Thread(target=flash)
    worker.start()
    assert inside.wait(WAIT)
    with bench.dm.preparing_owed_stop("COM3", bound, "marauder", ("stopscan",), {}):
        with pytest.raises(PortRunning):
            with bench.dm.hold("COM3", bound):
                pass

    assert worker.is_alive() and not leave.is_set()
    assert not any("stopscan" in line for line in _wire(board))
    leave.set()
    worker.join(WAIT)


def test_a_run_that_takes_the_port_while_the_last_holder_is_told_is_told_too(bench):
    from src.core.device_manager import PortRunning

    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    inside_one, leave_one = threading.Event(), threading.Event()
    inside_two, leave_two = threading.Event(), threading.Event()
    told_two: list[int] = []

    def run_one():
        with bench.dm.hold("COM3", bound, on_stop=leave_one.set):
            inside_one.set()
            leave_one.wait(WAIT)

    def run_two():
        def stop_two():
            told_two.append(1)
            leave_two.set()
        with bench.dm.hold("COM3", bound, wait=WAIT, on_stop=stop_two):
            inside_two.set()
            leave_two.wait(WAIT)

    one = threading.Thread(target=run_one)
    one.start()
    assert inside_one.wait(WAIT)
    two = threading.Thread(target=run_two)

    def told_one():
        # The first run lets go and a second takes the port after the first was picked to be
        # told and before it was.
        leave_one.set()
        one.join(WAIT)
        two.start()
        assert inside_two.wait(WAIT)

    with bench.dm._released:
        made, _ = bench.dm._hold_on_stop["COM3"]
        bench.dm._hold_on_stop["COM3"] = (made, told_one)
    try:
        with bench.dm.preparing_owed_stop("COM3", bound, "marauder", ("stopscan",), {}):
            with bench.dm.hold("COM3", bound, wait=WAIT):
                pass
    except PortRunning:
        pass
    finally:
        leave_two.set()
        two.join(WAIT)

    assert told_two == [1]
