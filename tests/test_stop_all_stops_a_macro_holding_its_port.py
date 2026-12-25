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


class _Run:
    """A run that holds COM3 on its own thread for at most *stay* seconds, keeping each time it
    is told to stop, and leaving when told unless *stays*."""

    def __init__(self, bench, bound, told: list[str], name: str, *, stays: bool = False,
                 stay: float = WAIT, order: list[str] | None = None):
        from src.core.device_manager import PortRunning

        self.inside, self.leave = threading.Event(), threading.Event()

        def on_stop():
            told.append(name)
            if not stays:
                self.leave.set()

        def body():
            try:
                with bench.dm.hold("COM3", bound, wait=WAIT, on_stop=on_stop):
                    if order is not None:
                        order.append(name)
                    self.inside.set()
                    self.leave.wait(stay)
            except PortRunning:
                pass

        self.thread = threading.Thread(target=body)
        self.thread.start()

    def done(self) -> None:
        self.leave.set()
        self.thread.join(WAIT)


def _stop_all(bench, bound, *, wait: float = WAIT, write=None) -> bool:
    """STOP ALL for COM3 as the broadcast engine sends it: whether its line went now."""
    from src.core.device_manager import PortRunning

    with bench.dm.preparing_owed_stop("COM3", bound, "marauder", ("stopscan",), {}):
        try:
            with bench.dm.hold("COM3", bound, wait=wait):
                if write is not None:
                    write()
        except PortRunning:
            return False
    return True


def test_every_run_that_takes_the_port_while_stop_all_waits_is_told_once(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    told: list[str] = []
    runs: list[_Run] = []

    def first_told():
        # STOP ALL calls this between marking its stop and waiting for the port: the first run
        # lets go, and twelve more take the port one after another before STOP ALL waits.
        told.append("first")
        first.done()
        for number in range(12):
            run = _Run(bench, bound, told, f"run {number}", stay=0.3)
            runs.append(run)
            assert run.inside.wait(WAIT)
            run.thread.join(WAIT)

    inside, leave = threading.Event(), threading.Event()

    class _First:
        def done(self):
            leave.set()
            holder.join(WAIT)

    first = _First()

    def hold_first():
        with bench.dm.hold("COM3", bound, on_stop=first_told):
            inside.set()
            leave.wait(WAIT)

    holder = threading.Thread(target=hold_first)
    holder.start()
    assert inside.wait(WAIT)

    assert _stop_all(bench, bound) is True

    assert told == ["first", *(f"run {number}" for number in range(12))]
    # The stop went, so a run that takes the port now is not told.
    later = _Run(bench, bound, told, "later", stays=True)
    assert later.inside.wait(WAIT)
    later.done()
    assert told[-1] != "later" and bench.dm.owed_stops() == []


def test_a_run_is_told_once_however_many_times_stop_all_comes(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    told: list[str] = []
    run = _Run(bench, bound, told, "run", stays=True)
    assert run.inside.wait(WAIT)

    assert _stop_all(bench, bound, wait=0) is False
    assert _stop_all(bench, bound, wait=0) is False

    assert told == ["run"]
    run.done()


def test_a_run_after_an_owed_stop_that_failed_to_send_is_not_told(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    told: list[str] = []

    def failing(_stop):
        raise OSError("the port went away")

    bench.dm.set_owed_stop_sender(failing)
    run = _Run(bench, bound, told, "run", stays=True)
    assert run.inside.wait(WAIT)
    assert _stop_all(bench, bound, wait=0) is False
    run.done()
    assert [stop["state"] for stop in bench.dm.owed_stops()] == ["unknown"]

    later = _Run(bench, bound, told, "later", stays=True)
    assert later.inside.wait(WAIT)
    later.done()
    assert told == ["run"]


def test_a_run_after_a_stop_all_whose_line_failed_is_not_told(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    told: list[str] = []

    def broken():
        raise OSError("the port went away")

    with pytest.raises(OSError):
        _stop_all(bench, bound, write=broken)

    later = _Run(bench, bound, told, "later", stays=True)
    assert later.inside.wait(WAIT)
    later.done()
    assert told == [] and bench.dm.owed_stops() == []


def _overlap(bench, bound) -> tuple[list[str], list[str]]:
    """Two STOP ALLs and a run wait for a held port, in that order of asking: who took the
    port in turn, and who was told."""
    told: list[str] = []
    order: list[str] = []
    holder = _Run(bench, bound, told, "holder", stays=True)
    assert holder.inside.wait(WAIT)

    def stop_all(name):
        assert _stop_all(bench, bound, write=lambda: order.append(name))

    first = threading.Thread(target=stop_all, args=("first",))
    first.start()
    _until(lambda: told == ["holder"])
    time.sleep(0.1)
    run = _Run(bench, bound, told, "run", stay=1, order=order)
    time.sleep(0.1)
    second = threading.Thread(target=stop_all, args=("second",))
    second.start()
    time.sleep(0.1)
    holder.done()
    for thread in (first, second, run.thread):
        thread.join(WAIT * 2)
    return order, told


def test_a_run_let_in_while_a_second_stop_all_still_waits_is_told(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    between = 0
    # Which waiter takes the port first is the system's choice, so the case comes in tries.
    for _ in range(10):
        order, told = _overlap(bench, bound)
        if order.index("run") == 1:
            # One STOP ALL wrote its line and let go while the other still waited.
            between += 1
            assert told == ["holder", "run"]
        assert bench.dm.owed_stops() == []
        if between >= 3:
            break
    assert between

    later_told: list[str] = []
    later = _Run(bench, bound, later_told, "later", stays=True)
    assert later.inside.wait(WAIT)
    later.done()
    assert later_told == [] and bench.dm.owed_stops() == []


def test_a_second_stop_all_that_gives_up_leaves_the_first_one_s_wish(bench):
    from src.core.device_manager import PortRunning

    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    told: list[str] = []
    holder = _Run(bench, bound, told, "holder", stays=True)
    assert holder.inside.wait(WAIT)
    first = threading.Thread(target=_stop_all, args=(bench, bound))
    first.start()
    _until(lambda: told == ["holder"])

    # A second STOP ALL for another firmware cannot owe its stop, so it gives up at once.
    with bench.dm.preparing_owed_stop("COM3", bound, "flipper", ("\x03",), {}):
        with pytest.raises(PortRunning):
            with bench.dm.hold("COM3", bound, wait=0):
                pass

    assert bench.dm._owed_stops["COM3"]["state"] == "waiting"
    holder.done()
    first.join(WAIT)
    assert "COM3" not in bench.dm._owed_stops and bench.dm.owed_stops() == []
