"""The probe on connect reads its setting from a file, and no send waits for that read.

STOP ALL is the one thing in the app that must always go. The setting "Identify boards as soon
as they connect" lives in the settings file, which can be slow to read, or damaged and then
moved aside. The boards stand in at ports of the real device manager. The setting stands in too,
and it waits for the test: the hand-over between the threads is made by events, with no clock.
"""
from __future__ import annotations

import threading

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin, SendRefused
from tests.ports import PERSON
from tests.test_broadcast import _Bus, bench  # noqa: F401

#: How long a join may take before the test fails. It is never what the test measures.
NEVER = 60


def test_a_send_and_a_stop_all_to_another_board_go_while_the_setting_is_read(
        bench):  # noqa: F811
    bench.plug("COM3", "marauder", known=False)
    other = bench.plug("COM4", "marauder")
    reading, read = threading.Event(), threading.Event()

    def setting() -> bool:
        if threading.current_thread() is connecting:
            reading.set()
            assert read.wait(NEVER)
        return False
    bench.dm._identify_on_connect = setting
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
    assert refused == [
        "COM3 was not identified on connect: that is turned off in Settings, Safety."]
