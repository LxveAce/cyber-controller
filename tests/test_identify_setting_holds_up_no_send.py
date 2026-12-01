"""The probe on connect reads its setting from a file, and no send waits for that read.

STOP ALL is the one thing in the app that must always go. The setting "Identify boards as soon
as they connect" lives in the settings file, which can be slow to read, or damaged and then
moved aside. The probe reads it twice: before it takes the port's turn, and for its line. The
boards stand in at ports of the real device manager. The setting stands in too, and it waits for
the test: the hand-over between the threads is made by events, with no clock.
"""
from __future__ import annotations

import threading

import pytest

from src.core import handshake
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin, SendRefused
from tests.ports import PERSON
from tests.test_broadcast import _Bus, bench  # noqa: F401
from tests.test_identify_flipper import Clock

#: How long a join may take before the test fails. It is never what the test measures.
NEVER = 60


@pytest.mark.parametrize("waits_at, setting", [(1, False), (2, True)],
                         ids=["the read before its turn", "the read for its line"])
def test_a_send_and_a_stop_all_to_another_board_go_while_the_setting_is_read(
        bench, monkeypatch, waits_at, setting):  # noqa: F811
    monkeypatch.setattr(handshake, "time", Clock())
    connected = bench.plug("COM3", "marauder", known=False)
    other = bench.plug("COM4", "marauder")
    reading, read = threading.Event(), threading.Event()
    reads: list = []

    def asked() -> bool:
        if threading.current_thread() is connecting:
            reads.append(setting)
            if len(reads) == waits_at:
                reading.set()
                assert read.wait(NEVER)
        return setting
    bench.dm._identify_on_connect = asked
    refused: list = []

    def connect() -> None:
        try:
            bench.dm.identify("COM3", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)
        except SendRefused as refusal:
            refused.append(str(refusal))

    connecting = threading.Thread(target=connect)
    engine = BroadcastEngine(bench.dm, _Bus())
    went: list = []

    def send_and_stop() -> None:
        went.append(bench.dm.send_text("COM4", "help", origin=PERSON))
        went.append([(result.port, result.status) for result in engine.dispatch(
            engine.plan_for_port("COM4", BroadcastVerb.STOP_ALL), origin=PERSON)])

    sending = threading.Thread(target=send_and_stop)
    connecting.start()
    try:
        assert reading.wait(NEVER)
        sending.start()
        sending.join(NEVER)
        held_up = sending.is_alive()
    finally:
        read.set()
        connecting.join(NEVER)
        sending.join(NEVER)

    assert not held_up, "a send waited for the setting of the probe on connect"
    assert went == [True, [("COM4", "sent")]]
    assert other.wire == ["help", "stopscan"]
    if setting:
        assert (refused, connected.wire[:1]) == ([], ["help"])
    else:
        assert (refused, connected.wire) == (
            ["COM3 was not identified on connect: that is turned off in Settings, Safety."], [])


def test_the_probe_writes_nothing_once_its_setting_is_turned_off(bench, monkeypatch):  # noqa: F811
    # The setting was on as the probe took the port's turn, and the person turned it off before
    # its line went.
    monkeypatch.setattr(handshake, "time", Clock())
    connected = bench.plug("COM3", "marauder", known=False)
    on = [True]
    bench.dm._identify_on_connect = lambda: bool(on) and on.pop()

    bench.dm.identify("COM3", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert on == []
    assert connected.wire == []
