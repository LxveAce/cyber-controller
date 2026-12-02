"""A thread of Qt's that a test starts is held until its thread has ended (``tests/conftest.py``).

Qt ends the process when a thread object is destroyed before its thread has ended, and prints
"QThread: Destroyed while thread is still running" on its way out. So the first test here does
not fail when the guard is gone: it takes the run down with it.
"""
from __future__ import annotations

import threading
from pathlib import Path

import conftest
import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5 import sip  # noqa: E402
from PyQt5.QtCore import QObject, QThread  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

STILL = "threads of Qt that a test started were still running when the run ended: "


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class Waits(QThread):
    """A thread that ends when it is told to, or after ten seconds."""

    def __init__(self, go: threading.Event, parent=None) -> None:
        super().__init__(parent)
        self.go, self.ran = go, False

    def run(self) -> None:
        self.go.wait(10)
        self.ran = True


def held(kind: str) -> list:
    return [thread for thread in conftest._qt_threads()[kind] if isinstance(thread, Waits)]


def the_end_of_a_run(monkeypatch) -> tuple:
    """What the end of a run says, and how the run ends. The throwaway home is not removed
    here, which is the other thing the end of a run does."""
    said: list = []

    class Reporter:
        def write_line(self, line, **_how):
            said.append(line)

    class Plugins:
        def get_plugin(self, name):
            return Reporter() if name == "terminalreporter" else None

    class Config:
        pluginmanager = Plugins()

    class Session:
        config, exitstatus = Config(), 0

    monkeypatch.setitem(conftest._device_guards(), "rmtree", lambda *args, **kwargs: None)
    conftest.pytest_sessionfinish(Session, 0)
    return said, Session.exitstatus


def test_a_thread_dropped_in_the_line_that_started_it_does_not_end_the_run(qapp):
    """It has not been given the interpreter yet, so nothing but the guard holds it."""
    go = threading.Event()

    Waits(go).start()

    (thread,) = held("fresh")
    assert thread.isRunning()
    go.set()
    assert thread.wait(10000) and thread.ran


def test_a_thread_that_has_ended_is_let_go(qapp):
    go = threading.Event()
    go.set()
    thread = Waits(go)
    thread.start()
    assert thread.wait(10000)

    conftest.reap_qt_workers()

    assert held("fresh") == [] and held("stuck") == []


def test_the_end_of_a_test_waits_for_a_thread_that_still_runs(qapp):
    go = threading.Event()
    thread = Waits(go)
    thread.start()
    threading.Timer(0.2, go.set).start()

    conftest.reap_qt_workers()

    assert thread.ran and not thread.isRunning(), "it was waited for"
    assert held("fresh") == [] and held("stuck") == []


def test_threads_are_waited_for_where_there_is_no_application(qapp, monkeypatch):
    """Code with no window starts threads too."""
    monkeypatch.setattr(QApplication, "instance", staticmethod(lambda: None))
    go = threading.Event()
    thread = Waits(go)
    thread.start()
    threading.Timer(0.2, go.set).start()

    conftest.reap_qt_workers()

    assert thread.ran and held("fresh") == []


def test_a_thread_that_does_not_end_in_time_stays_held_and_is_waited_for_once(qapp, monkeypatch):
    monkeypatch.setattr(conftest, "THREAD_WAIT_MS", 50)
    go = threading.Event()
    def wait_until_released(self):
        self.go.wait()
        self.ran = True

    monkeypatch.setattr(Waits, "run", wait_until_released)
    thread = Waits(go)
    thread.start()
    try:
        conftest.reap_qt_workers()

        assert held("stuck") == [thread] and held("fresh") == []
        assert thread.isRunning(), "it is not destroyed while it runs"
        assert the_end_of_a_run(monkeypatch) == ([STILL + "Waits"], 0), (
            "the run is told, and does not fail by it")

        waited = []
        monkeypatch.setattr(Waits, "wait", lambda *asked: waited.append(asked) or False)
        conftest.reap_qt_workers()
        assert waited == [] and held("stuck") == [thread], (
            "the next test does not wait for it again")
    finally:
        monkeypatch.undo()
        go.set()
        assert thread.wait(10000)

    assert conftest.threads_still_running() == "", "it has ended since, and is not named"
    conftest.reap_qt_workers()
    assert held("stuck") == []


def test_a_run_with_no_thread_left_has_nothing_to_say_of_threads(qapp, monkeypatch):
    conftest.reap_qt_workers()

    assert conftest.threads_still_running() == ""
    assert the_end_of_a_run(monkeypatch) == ([], 0)
    assert Path(conftest._temp_folder_of_the_run()["run"]).is_dir()


def test_a_thread_that_qt_destroyed_with_its_parent_is_forgotten(qapp):
    go = threading.Event()
    go.set()
    parent = QObject()
    thread = Waits(go, parent)
    thread.start()
    assert thread.wait(10000)
    sip.delete(parent)

    conftest.reap_qt_workers()

    assert not any(one is thread for kind in ("fresh", "stuck")
                   for one in conftest._qt_threads()[kind])


def test_a_thread_is_started_with_what_it_was_handed(qapp):
    go = threading.Event()
    thread = Waits(go)

    thread.start(QThread.LowPriority)

    assert thread.priority() == QThread.LowPriority
    go.set()
    assert thread.wait(10000) and thread.ran
