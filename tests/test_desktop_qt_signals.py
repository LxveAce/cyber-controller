"""SIGINT, SIGTERM and Ctrl+Break close the Qt window in an orderly way.

Qt's event loop runs outside the interpreter, so a Python signal handler alone would never run
while the window is open. The shell installs handlers that ask the application to quit and starts
a timer whose ticks give them the chance to run. These tests use no Qt: the timer is a double.
"""
from __future__ import annotations

import signal

import pytest

from src.ui.web import desktop_qt

SIGNALS = [signal.SIGINT, signal.SIGTERM] + (
    [signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])


class Pump:
    def __init__(self):
        self.running = False
        self.starts = self.stops = 0

    def start(self):
        self.running = True
        self.starts += 1
        return self.stop

    def stop(self):
        self.running = False
        self.stops += 1


def _raise(signum):
    assert signal.getsignal(signum) not in (signal.SIG_DFL, signal.default_int_handler), \
        "no handler of the shell is installed, so the signal would end this process"
    signal.raise_signal(signum)
    for _ in range(100_000):    # a Python-level handler runs between bytecodes
        pass


@pytest.mark.parametrize("signum", SIGNALS)
def test_a_termination_signal_asks_the_window_to_quit(signum):
    quits, pump = [], Pump()
    before = {s: signal.getsignal(s) for s in SIGNALS}

    with desktop_qt.quit_on_termination(lambda: quits.append(signum), pump.start):
        assert pump.running, "without the timer no handler would ever run inside the Qt loop"
        _raise(signum)
        assert quits == [signum]

    assert not pump.running and (pump.starts, pump.stops) == (1, 1)
    assert {s: signal.getsignal(s) for s in SIGNALS} == before, "the handlers were not put back"


def test_signal_exits_past_a_held_person_close_and_reaches_teardown():
    pump = Pump()
    events = []

    class Application:
        def quit(self):
            events.append("loop ended")

        def close(self):
            events.append("app close held")

    class HeldWindow:
        def close(self):
            events.append("person close held")
            return False

    app, window = Application(), HeldWindow()
    with desktop_qt.quit_on_termination(lambda: desktop_qt.quit_for_signal(app), pump.start):
        assert window.close() is False
        _raise(signal.SIGTERM)
    events.append("teardown")
    assert events == ["person close held", "loop ended", "teardown"]


def test_the_handlers_and_the_timer_are_removed_when_the_window_fails():
    pump = Pump()
    before = {s: signal.getsignal(s) for s in SIGNALS}

    with pytest.raises(RuntimeError, match="window failed"):
        with desktop_qt.quit_on_termination(lambda: None, pump.start):
            raise RuntimeError("window failed")

    assert not pump.running and pump.stops == 1
    assert {s: signal.getsignal(s) for s in SIGNALS} == before


def test_a_timer_that_cannot_start_leaves_no_handler_behind():
    before = {s: signal.getsignal(s) for s in SIGNALS}

    def broken():
        raise RuntimeError("no timer")

    with pytest.raises(RuntimeError, match="no timer"):
        with desktop_qt.quit_on_termination(lambda: None, broken):
            pass
    assert {s: signal.getsignal(s) for s in SIGNALS} == before


def test_off_the_main_thread_the_window_runs_without_handlers():
    import threading

    pump, ran = Pump(), []

    def body():
        with desktop_qt.quit_on_termination(lambda: None, pump.start):
            ran.append(True)

    thread = threading.Thread(target=body)
    thread.start()
    thread.join(5)
    assert ran == [True] and pump.starts == 0, "handlers can only be set on the main thread"
