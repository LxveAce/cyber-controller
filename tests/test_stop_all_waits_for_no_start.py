"""A slow start must leave STOP ALL free to reach every other service."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread

import pytest

from src.core import stop_gate
from src.core.alerts.recon import _Boards
from tests.test_recon_mode import BOARD, ctx, recon  # noqa: F401


class Stall:
    def __init__(self):
        self.entered = Event()
        self.release = Event()

    def hold(self):
        self.entered.set()
        assert self.release.wait(30)

    def press_during(self, ctx, service, start, *, named, halt=None):
        with ThreadPoolExecutor(max_workers=2) as pool:
            def press():
                nonlocal running, cancelled
                with stop_gate.pressing():
                    ctx.stops += 1
                running = service.running()
                cancelled = pool.submit(service.cancel_all)

            running = cancelled = None
            answer = pool.submit(start)
            button = Thread(target=press)
            try:
                assert self.entered.wait(5)
                button.start()
                button.join(5)
                assert not button.is_alive(), "STOP ALL waited for the start"
                assert running is named
                if halt is not None:
                    assert halt.wait(5)
            finally:
                self.release.set()
                if button.ident is not None:
                    button.join(5)
            cancelled.result(timeout=10)
            return answer.result(timeout=10)


@pytest.fixture
def stall(monkeypatch):
    monkeypatch.setattr(stop_gate, "WAIT_SECONDS", 60)
    return Stall()


def test_board_feed_is_named_before_it_listens(ctx, stall, monkeypatch):  # noqa: F811
    listen = ctx.feed.on

    def slow(*args, **kwargs):
        stall.hold()
        return listen(*args, **kwargs)

    monkeypatch.setattr(ctx.feed, "on", slow)
    source = _Boards(ctx, "survey", ("COM7",))
    answer = stall.press_during(ctx, ctx.services["boards"], lambda: source.start(ctx.admit()),
                                named=True)
    assert [look.state for look in answer.values()] == ["running"]
    assert not ctx.feed.handlers() and not ctx.services["boards"].running()


def on_thread_start(monkeypatch, name, action):
    start = Thread.start

    def intercepted(thread):
        if thread.name == name:
            action()
        return start(thread)

    monkeypatch.setattr(Thread, "start", intercepted)


def test_survey_is_named_before_its_worker_starts(ctx, recon, stall, monkeypatch):  # noqa: F811
    on_thread_start(monkeypatch, "recon-survey", stall.hold)
    answer = stall.press_during(ctx, recon, lambda: recon.admit(BOARD), named=True)
    state = recon.state()
    assert answer["ok"] and answer["id"] == state["id"] != ""
    assert not recon.running() and (state["why"], state["started"]) == ("stop_all", None)


def test_survey_worker_failure_restores_the_previous_survey(recon, monkeypatch):  # noqa: F811
    def fail():
        raise RuntimeError("no worker")

    assert recon.start(BOARD)["ok"]
    recon.stop()
    previous = recon._survey
    with monkeypatch.context() as patch:
        on_thread_start(patch, "recon-survey", fail)
        with pytest.raises(RuntimeError, match="no worker"):
            recon.admit(BOARD)
    assert recon._survey is previous and not recon.running()
    assert recon.start(BOARD)["ok"]


BLUETOOTH_STOPPED = ("STOP ALL was pressed before this Bluetooth scan could start. "
                     "It was not started and sent nothing.")


@pytest.fixture
def opened(ctx, monkeypatch):  # noqa: F811
    from unittest.mock import AsyncMock

    from bleak import BleakScanner

    start = AsyncMock()
    monkeypatch.setattr(BleakScanner, "start", start)
    return start


@pytest.mark.parametrize("step", ["available", "thread", "drive"])
def test_bluetooth_does_not_hold_stop(ctx, stall, monkeypatch, step, opened):  # noqa: F811
    bluetooth = ctx.services["host_ble"]
    radio = ctx.services["hostradio"]
    if step == "available":
        available = bluetooth.available

        def check():
            # The first check is for status, before the call to start.
            if next(checks, False):
                stall.hold()
            return available()

        checks = iter([False, True])
        monkeypatch.setattr(bluetooth, "available", check)
    else:
        on_thread_start(monkeypatch, "Bluetooth LE", stall.hold)

    def start():
        return radio.start("survey", {"wifi": False, "ble": True},
                           stopped=None if step == "drive" else ctx.admit())

    answer = stall.press_during(ctx, bluetooth, start, named=False)
    if step == "drive":
        return
    assert answer == {"ok": False, "stopped": True, "reason": BLUETOOTH_STOPPED}
    bluetooth._thread.join(5)
    assert not bluetooth._thread.is_alive() and not bluetooth.running()
    opened.assert_not_awaited()
    assert start()["ok"] and bluetooth.running()


def test_bluetooth_refused_before_the_ask_never_opens(ctx, opened):  # noqa: F811
    from tests.test_stop_gate import Press

    bluetooth = ctx.services["host_ble"]
    press = Press(bluetooth.running, asks=0)
    press.thread.start()
    assert not press.found_it_begun()
    assert bluetooth.start(stopped=press) == {
        "ok": False, "stopped": True, "reason": BLUETOOTH_STOPPED}
    bluetooth._thread.join(5)
    assert not bluetooth._thread.is_alive() and not bluetooth.running()
    opened.assert_not_awaited()
