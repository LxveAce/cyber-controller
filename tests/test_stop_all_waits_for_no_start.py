"""A slow start must leave STOP ALL free to reach every other service."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread

import pytest

from src.core import stop_gate
from src.core.alerts.recon import _Boards
from tests.test_recon_mode import ctx  # noqa: F401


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
