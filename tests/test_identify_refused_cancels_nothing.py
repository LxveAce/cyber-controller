"""An identify that is refused takes nothing from one that waits for its turn.

Each identify of a port takes the port's turn from any older one still in flight, and the older
one then writes nothing. An identify that is refused before it writes (the probe on connect
with its setting off, or for a Flipper that answered on this connection, a board at its Dead
Man's Switch prompt, a probe of the app's own to a board it has not identified) has no turn
to take.
The board stands in at a port of the real device manager, and the waits are handed over
between the threads, with no clock.
"""
from __future__ import annotations

import threading

import pytest

from src.core.device_manager import NotIdentified, Origin, PortGated, SendRefused
from src.models.device import BoardType, Device
from tests.support.sim_gate import PROMPT
from tests.test_device_manager_dtr import WatchedLock
from tests.test_identify_flipper import MARAUDER_HELP, Noting, plug_noting
from tests.test_stop_all_reaches_a_flipper import HandedIn


def waiting_behind_a_run(dm):
    """A person's identify of COM7, which goes once the test holds the port and starts it, and
    then waits for the port's write lock. Gives the event set when it waits, the thread and the
    list its result goes in."""
    results: list = []
    person = threading.Thread(target=lambda: results.append(
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)))
    waiting = threading.Event()
    wire = dm._wires["COM7"]
    wire.lock = WatchedLock(wire.lock, person, waiting)
    return waiting, person, results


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
    waiting, person, results = waiting_behind_a_run(dm)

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


def test_an_identify_on_connect_refused_at_the_gate_leaves_a_waiting_identify_its_turn(
        monkeypatch):
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board, board_type=BoardType.ESP32)
    dm._identify_on_connect = lambda: True
    waiting, person, results = waiting_behind_a_run(dm)

    with dm.hold("COM7", dm.bind("COM7")):
        person.start()
        assert waiting.wait(60)
        # The board drops to its Dead Man's Switch prompt while the person's identify waits.
        board.emit(PROMPT)
        with pytest.raises(PortGated):
            dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)
    person.join(60)

    [result] = results
    # Not overtaken: its own write was refused at the gate, and it says so.
    assert (result.gated, result.stale, result.note) == (True, False, "")
    assert board.wire == []


def test_an_automatic_identify_of_a_board_not_identified_leaves_a_waiting_identify_its_turn(
        monkeypatch):
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board, board_type=BoardType.ESP32)
    waiting, person, results = waiting_behind_a_run(dm)

    with dm.hold("COM7", dm.bind("COM7")):
        person.start()
        assert waiting.wait(60)
        with pytest.raises(NotIdentified):
            dm.identify("COM7", origin=Origin.AUTOMATIC, timeout=0, settle=0)
    person.join(60)

    [result] = results
    assert (result.identified, result.stale, result.note) == (True, False, "")
    assert board.wire[:1] == ["help"]


@pytest.mark.parametrize("gateway", ["", "COM7"],
                         ids=["handed in", "a link that rides a Flipper's port"])
def test_the_probe_on_connect_asks_a_connection_the_manager_did_not_open(
        monkeypatch, gateway):
    # Such a connection has no DTR line and no answer of a Flipper of its own. A Flipper that
    # answered on the port a link rides says nothing of the node behind the link.
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board)
    wire = dm._wires["COM7"]
    wire.answered_on = wire.epoch
    dm._identify_on_connect = lambda: True
    link = HandedIn()
    link.gateway_port = gateway
    dm.attach_connection(Device(port="NODE1"), link)

    dm.identify("NODE1", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert link.wire[:1] == ["help"]
    assert board.wire == []
