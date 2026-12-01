"""An identify that is refused takes nothing from one that waits for its turn.

Each identify of a port takes the port's turn from any older one still in flight, and the older
one then writes nothing. An identify that is refused before it writes (the probe on connect
with its setting off, or for a Flipper that answered on this connection) has no turn to take.
The board stands in at a port of the real device manager, and the waits are handed over
between the threads, with no clock.
"""
from __future__ import annotations

import threading

import pytest

from src.core.device_manager import Origin, SendRefused
from src.models.device import BoardType
from tests.test_device_manager_dtr import WatchedLock
from tests.test_identify_flipper import MARAUDER_HELP, Noting, plug_noting


@pytest.mark.parametrize("setting, answered, refusal", [
    (False, False, "COM7 was not identified on connect: that is turned off in Settings, Safety."),
    (True, True, "COM7 answered as a Flipper Zero on this connection, so it was not asked "
                 "again on connect. Nothing was sent."),
], ids=["the setting is off", "a Flipper answered on this connection"])
def test_an_identify_refused_on_connect_leaves_a_waiting_identify_its_turn(
        monkeypatch, setting, answered, refusal):
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board, board_type=BoardType.ESP32)
    dm._identify_on_connect = lambda: setting
    wire = dm._wires["COM7"]
    if answered:
        wire.answered_on = wire.epoch
    results: list = []
    person = threading.Thread(target=lambda: results.append(
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)))
    waiting = threading.Event()
    wire.lock = WatchedLock(wire.lock, person, waiting)

    # A run holds the port, and the person's identify waits behind it for its write.
    with dm.hold("COM7", dm.bind("COM7")):
        person.start()
        assert waiting.wait(60)
        with pytest.raises(SendRefused) as refused:
            dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)
    person.join(60)

    assert str(refused.value) == refusal
    [result] = results
    assert (result.identified, result.stale, result.note) == (True, False, "")
    assert board.wire[:1] == ["help"]
    assert dm.get_device("COM7").firmware == "marauder"
