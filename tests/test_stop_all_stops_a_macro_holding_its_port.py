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


class _Parked:
    """A STOP ALL in progress for COM3 that is parked in the callback of the run it tells as it
    begins: that run has let go first, so the port is free while the STOP ALL is in progress."""

    def __init__(self, bench, bound, **stop_all):
        self.told = threading.Event()
        self.go = threading.Event()
        self.result: list = []
        inside, leave = threading.Event(), threading.Event()

        def holder_told():
            leave.set()
            holder.join(WAIT)
            self.told.set()
            self.go.wait(WAIT)

        def hold():
            with bench.dm.hold("COM3", bound, on_stop=holder_told):
                inside.set()
                leave.wait(WAIT)

        holder = threading.Thread(target=hold)
        holder.start()
        assert inside.wait(WAIT)

        def in_progress():
            try:
                self.result.append(_stop_all(bench, bound, **stop_all))
            except BaseException as error:  # noqa: BLE001 - the test reads what ended it
                self.result.append(error)

        self.thread = threading.Thread(target=in_progress)
        self.thread.start()
        assert self.told.wait(WAIT)

    def end(self):
        self.go.set()
        self.thread.join(WAIT)
        return self.result[0]


def _not_told_now(bench, bound) -> bool:
    """Whether a run that takes COM3 now is let in without being told to stop."""
    told: list[str] = []
    run = _Run(bench, bound, told, "later", stays=True)
    assert run.inside.wait(WAIT)
    run.done()
    return told == []


def test_a_run_let_in_while_a_stop_all_is_in_progress_is_told_on_entry(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    parked = _Parked(bench, bound)
    told: list[str] = []

    run = _Run(bench, bound, told, "run", stay=1)
    assert run.inside.wait(WAIT)
    run.thread.join(WAIT)

    assert told == ["run"]
    assert parked.end() is True
    assert _not_told_now(bench, bound)


def test_a_run_let_in_after_an_owed_stop_went_while_another_stop_all_runs_is_told(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    bench.dm.set_owed_stop_sender(lambda _stop: {"state": "sent", "detail": ""})
    inside, leave, parked, go = (threading.Event() for _ in range(4))

    def holder_told():
        # The STOP ALL that tells the holder is parked here, still in progress.
        parked.set()
        go.wait(WAIT)

    def hold():
        with bench.dm.hold("COM3", bound, on_stop=holder_told):
            inside.set()
            leave.wait(WAIT)

    holder = threading.Thread(target=hold)
    holder.start()
    assert inside.wait(WAIT)
    first = threading.Thread(target=_stop_all, args=(bench, bound))
    first.start()
    assert parked.wait(WAIT)
    # A second STOP ALL owes its stop to the holder's end, which sends it.
    assert _stop_all(bench, bound, wait=0) is False
    leave.set()
    holder.join(WAIT)
    assert [stop["state"] for stop in bench.dm.owed_stops()] == ["sent"]
    told: list[str] = []

    run = _Run(bench, bound, told, "run", stay=1)
    assert run.inside.wait(WAIT)
    run.thread.join(WAIT)

    assert told == ["run"]
    go.set()
    first.join(WAIT)
    assert _not_told_now(bench, bound)


def test_of_two_stop_alls_the_one_still_in_progress_keeps_a_run_told(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    parked = _Parked(bench, bound)
    told: list[str] = []

    assert _stop_all(bench, bound) is True
    run = _Run(bench, bound, told, "run", stay=1)
    assert run.inside.wait(WAIT)
    run.thread.join(WAIT)

    assert told == ["run"]
    assert parked.end() is True
    assert _not_told_now(bench, bound)


def test_a_run_whose_stop_word_breaks_off_its_entry_leaves_the_port_free(bench):
    from src.core.device_manager import PortRunning

    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    parked = _Parked(bench, bound)
    ended: list[BaseException] = []

    def interrupted():
        raise KeyboardInterrupt

    def run():
        try:
            with bench.dm.hold("COM3", bound, on_stop=interrupted):
                ended.append(AssertionError("the run's body ran"))
        except BaseException as error:  # noqa: BLE001 - the test reads what ended it
            ended.append(error)

    worker = threading.Thread(target=run)
    worker.start()
    worker.join(WAIT)

    assert [type(error) for error in ended] == [KeyboardInterrupt]
    try:
        with bench.dm.hold("COM3", bound, wait=0):
            pass
    except PortRunning:
        pytest.fail("the port stayed held after the run's entry broke off")
    assert parked.end() is True
    assert _not_told_now(bench, bound)


def test_a_holder_whose_stop_word_breaks_off_stop_all_leaves_nothing_wanted(bench):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    inside, leave = threading.Event(), threading.Event()

    def interrupted():
        raise KeyboardInterrupt

    def hold():
        with bench.dm.hold("COM3", bound, on_stop=interrupted):
            inside.set()
            leave.wait(WAIT)

    holder = threading.Thread(target=hold)
    holder.start()
    assert inside.wait(WAIT)

    with pytest.raises(KeyboardInterrupt):
        _stop_all(bench, bound)

    leave.set()
    holder.join(WAIT)
    assert bench.dm.owed_stops() == []
    assert _not_told_now(bench, bound)


def _ends_when_the_holder_ends(bench, bound, *, firmware: str = "marauder", owed_first=False):
    told: list[str] = []
    holder = _Run(bench, bound, told, "holder", stays=True)
    assert holder.inside.wait(WAIT)
    if owed_first:
        assert _stop_all(bench, bound, wait=0) is False
    from src.core.device_manager import PortRunning

    with bench.dm.preparing_owed_stop("COM3", bound, firmware, ("stopscan",), {}):
        try:
            with bench.dm.hold("COM3", bound, wait=0):
                pass
        except PortRunning:
            pass
    holder.done()


def _raises(error):
    def write():
        raise error
    return write


@pytest.mark.parametrize("way", [
    "its own hold ends", "a busy port, its stop owed", "a busy port, no stop owed",
    "it joins a pending owed stop", "an error before it is let in", "an error while writing",
    "an interruption while writing"])
def test_every_way_a_stop_all_ends_leaves_no_stop_wanted(bench, way):
    bench.plug("COM3", "marauder")
    bound = bench.dm.bind("COM3")
    bench.dm.set_owed_stop_sender(lambda _stop: {"state": "sent", "detail": ""})

    if way == "its own hold ends":
        assert _stop_all(bench, bound) is True
    elif way == "a busy port, its stop owed":
        _ends_when_the_holder_ends(bench, bound)
    elif way == "a busy port, no stop owed":
        _ends_when_the_holder_ends(bench, bound, firmware="flipper")
    elif way == "it joins a pending owed stop":
        _ends_when_the_holder_ends(bench, bound, owed_first=True)
    elif way == "an error before it is let in":
        holder = _Run(bench, bound, [], "holder", stays=True)
        assert holder.inside.wait(WAIT)
        with pytest.raises(TypeError):
            _stop_all(bench, bound, wait="never")
        holder.done()
    elif way == "an error while writing":
        with pytest.raises(OSError):
            _stop_all(bench, bound, write=_raises(OSError("the port went away")))
    else:
        with pytest.raises(KeyboardInterrupt):
            _stop_all(bench, bound, write=_raises(KeyboardInterrupt()))

    assert all(stop["state"] not in ("owed", "sending") for stop in bench.dm.owed_stops())
    assert _not_told_now(bench, bound)
