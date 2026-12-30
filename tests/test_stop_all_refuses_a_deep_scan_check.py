"""A Windows deep scan must not borrow an adapter after STOP ALL overtook it."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.hostradio import deepscan, recovery, service
from tests.survey_rig import SPARE, WIFI
from tests.test_stop_all_app_work import WAIT, context, settle
from tests.test_stop_all_refuses_a_receiver_start import (
    host,  # noqa: F401
    press,
    radio,  # noqa: F401
    sentence,
    web,  # noqa: F401
)

SPARE_ONE = dict(SPARE, phy="", guid="first")


@pytest.fixture
def windows(host, monkeypatch):  # noqa: F811
    page, radios, _ = host
    radios.adapters = [WIFI, SPARE_ONE]
    wifi = page.ctx.service("hostradio")
    wifi.adapters(refresh=True)
    monkeypatch.setattr(deepscan, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(recovery, "_windows_mode", lambda guid: recovery.Mode("managed"))
    check = Mock(return_value=SimpleNamespace(code=0, stdout="data", seen_gone=True))
    monkeypatch.setattr(deepscan.tool_process, "capture", check)
    return SimpleNamespace(ctx=page.ctx, client=page.client, scan=page.ctx.service("deepscan"),
                           wifi=wifi, radios=radios, check=check)


def test_stop_before_the_claim_skips_the_check(windows):
    before = windows.ctx.admit()
    press(windows.ctx)
    result = windows.scan.start("balanced", windows.radios.adapters, stopped=before)
    windows.check.assert_not_called()
    assert service._owners.owner_of(service._radio(SPARE_ONE)) is None
    assert not windows.scan.readers() and not windows.radios.captures
    assert (result["ok"], result["reason"]) == (False, sentence("deep scan"))


def test_press_returns_while_the_claim_holds_the_owner_lock(windows):
    asked, go = Event(), Event()
    before = windows.ctx.admit()

    def stopped():
        asked.set()
        assert go.wait(WAIT)
        return before()

    with ThreadPoolExecutor(2) as pool:
        start = pool.submit(windows.scan.start, "balanced", windows.radios.adapters,
                            stopped=stopped)
        try:
            assert asked.wait(WAIT)
            assert service._owners._lock.locked()
            pool.submit(windows.ctx.ask_to_stop).result(WAIT)
        finally:
            go.set()
        result = start.result(WAIT)
    settle(windows.ctx)
    assert (result["ok"], result["reason"]) == (False, sentence("deep scan"))
    windows.check.assert_not_called()
    assert not windows.radios.captures


@pytest.mark.parametrize("released", [True, False])
def test_press_during_a_check_does_not_start_a_listener(windows, released):
    key = service._radio(SPARE_ONE)

    def press_during_check(command, *, whole):
        assert service._owners.owner_of(key) == "deepscan"
        windows.ctx.ask_to_stop()
        return SimpleNamespace(code=0, stdout="data", seen_gone=released)

    windows.check.side_effect = press_during_check
    result = windows.scan.start("balanced", windows.radios.adapters, stopped=windows.ctx.admit())
    settle(windows.ctx)
    windows.check.assert_called_once()
    assert not result["ok"] and not windows.radios.captures
    if released:
        assert service._owners.owner_of(key) is None
        assert result["reason"] == sentence("deep scan")
        assert not result["readers"]
    else:
        assert result["restoration_uncertain"]
        assert service._owners.owner_of(key) == "deepscan"
        assert not windows.scan.capabilities()[1]["available"]
        windows.check.assert_called_once()


def test_press_after_one_listener_stops_it_and_skips_the_next_check(windows, monkeypatch):
    windows.radios.adapters.append(dict(SPARE_ONE, interface="usb2", guid="second",
                                       mac="02:01:02:03:04:06"))
    # Leave the stop to start() so a separate cancellation cannot hide a missed stop.
    ctx = context()
    listeners = []

    class PressAfterStart(Thread):
        def start(self):
            super().start()
            first, = windows.scan.readers()
            assert first.ready.wait(WAIT)
            listeners.append(first)
            ctx.ask_to_stop()

    monkeypatch.setattr(deepscan, "Thread", PressAfterStart)
    result = windows.scan.start("balanced", windows.radios.adapters, stopped=ctx.admit())
    assert not result["ok"]
    assert result["reason"] == "STOP ALL was pressed while deep scan started. It was told to stop."
    windows.check.assert_called_once()
    assert windows.check.call_args.args[0][-1] == SPARE_ONE["interface"]
    first, = listeners
    assert first.stop.is_set() and not first.thread.is_alive()
    assert windows.radios.captures == 1


def test_press_while_the_view_waits_for_wifi_status(windows, monkeypatch):
    waiting, go = Event(), Event()
    status = windows.wifi.status

    def busy():
        waiting.set()
        assert go.wait(WAIT)
        return status()

    monkeypatch.setattr(windows.wifi, "status", busy)
    with ThreadPoolExecutor(1) as pool:
        post = pool.submit(windows.client.post, "/api/hostradio/deepscan", json={"action": "start"})
        try:
            assert waiting.wait(WAIT)
            windows.ctx.ask_to_stop()
        finally:
            go.set()
        reply = post.result(WAIT)
    settle(windows.ctx)
    assert (reply.status_code, reply.json["reason"]) == (409, sentence("deep scan"))
    windows.check.assert_not_called()
    assert not windows.radios.captures


@pytest.mark.parametrize("admitted", [True, False])
def test_start_can_still_check_and_listen(windows, admitted):
    stopped = windows.ctx.admit() if admitted else None
    result = windows.scan.start("balanced", windows.radios.adapters, stopped=stopped)
    assert result["ok"] and result["running"] and windows.radios.captures == 1
    windows.check.assert_called_once()


def test_refresh_and_a_new_start_can_check_after_a_press(windows):
    press(windows.ctx)
    assert windows.scan.capabilities()[1]["available"]
    windows.check.assert_called_once()
    result = windows.scan.start("balanced", windows.radios.adapters, stopped=windows.ctx.admit())
    assert result["ok"] and result["running"] and windows.check.call_count == 2
