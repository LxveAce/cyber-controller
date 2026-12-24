"""A port read before its first byte, a firmware that names no wait for its number check, and a
failing arrival listener each say what happened instead of failing in a way nobody sees."""
from __future__ import annotations

import logging

import pytest

from src.core.serial_handler import SerialConnection
from src.models.device import Device
from src.protocols import marauder
from tests.test_target_action_run import CHECK, DEAUTH, Bench


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def test_a_connection_never_heard_says_so():
    assert SerialConnection("COM-TEST").heard_at is None


def test_a_number_check_runs_for_a_firmware_that_names_no_wait(bench, monkeypatch):
    board = bench.plug()
    monkeypatch.delattr(marauder, "NUMBER_CHECK_WAIT_S")

    run = bench.run()

    assert run.outcome == "sent" and board.wire == [CHECK, *DEAUTH]


def test_a_failing_arrival_listener_is_logged_with_its_traceback(bench, caplog):
    def fails(device):
        raise RuntimeError("listener broke")

    bench.dm.on_device_arrived(fails)
    with caplog.at_level(logging.ERROR, logger="src.core.device_manager"):
        bench.dm._fire_arrived(Device(port="COM9", firmware="marauder"))

    [record] = [r for r in caplog.records if "on_arrived" in r.getMessage()]
    assert record.exc_info is not None and record.exc_info[0] is RuntimeError
