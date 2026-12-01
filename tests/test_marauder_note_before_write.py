"""The parser is told what the host sends before the board can answer it.

A Marauder numbers its access points from the start line of a scan, and the parser trusts that
line only behind the echo of a ``scanall`` the host sent. The app used to tell the parser once
the write had returned. A board on a fast link echoes before that, and the scan then got no
numbers. The note is now taken before the first byte goes out, and taken back if none did.
"""
from __future__ import annotations

import pytest

from src.core import device_manager as dm_module
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin, SendRefused
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import get_protocol
from src.protocols.marauder import MarauderProtocol
from tests.marauder_lines import SCANALL_START

PERSON = Origin.PERSON
PORT = "COM7"
AP_A = "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04"
AP_B = "-50 Ch: 6 02:00:00:aa:bb:0b ESSID: B 31 04"


class Board:
    """A serial port whose board answers a command before the write returns, as a board on a
    fast link can. ``events`` keeps the order of what happened."""

    def __init__(self, port=PORT, baud=115200, line_ending="\n"):
        self.port = port
        self.line_ending = line_ending
        self.is_connected = False
        self.events: list[str] = []
        self.fails = False
        self._cbs: list = []

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._cbs:
            self._cbs.remove(cb)

    def on_state_change(self, cb):
        pass

    def connect(self):
        self.is_connected = True

    def disconnect(self):
        self.is_connected = False

    def feed(self, *lines):
        for line in lines:
            for cb in list(self._cbs):
                cb(line)

    def write(self, text):
        if self.fails:
            raise OSError("the port went away")
        self.events.append("write " + text)
        if text == "scanall":
            self.feed("#scanall", SCANALL_START)
        else:
            self.feed("#" + text)


@pytest.fixture
def rig(monkeypatch):
    board = Board()
    monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: board)
    manager = DeviceManager(identify_on_connect=lambda: False)
    pool = TargetPool(EventBus())
    hub = CrossCommHub(manager, EventBus(), pool)
    manager.add_device(Device(port=PORT, firmware="marauder"))
    manager.open_connection(PORT)
    return manager, board, pool, hub


def numbers(pool):
    return {target.mac: target.extra.get("index") for target in pool.all()}


# ── through the device manager ────────────────────────────────────────

def test_a_scan_whose_echo_comes_back_inside_the_write_is_numbered(rig):
    manager, board, pool, _hub = rig

    manager.send_text(PORT, "scanall", origin=PERSON)
    board.feed(AP_A, AP_B)

    assert numbers(pool) == {"02:00:00:aa:bb:0a": 0, "02:00:00:aa:bb:0b": 1}


def test_the_parser_is_told_before_the_first_byte_and_the_rest_follows_the_write(rig):
    manager, board, _pool, hub = rig
    parser = hub.ingestor.parser_for(PORT)
    note, sent = parser.note_command, hub.ingestor.note_command_sent
    parser.note_command = lambda command: (board.events.append("note " + command), note(command))
    hub.ingestor.note_command_sent = lambda port, command: (
        board.events.append("sent " + command), sent(port, command))

    manager.send_text(PORT, "scanall", origin=PERSON)

    assert board.events == ["note scanall", "write scanall", "sent scanall"]


def test_a_write_that_fails_leaves_no_note(rig):
    manager, board, pool, _hub = rig
    board.fails = True
    with pytest.raises(OSError):
        manager.send_text(PORT, "scanall", origin=PERSON)

    # Text from the air that looks like the echo and the start line. The host sent nothing.
    board.feed("#scanall", SCANALL_START, AP_A)

    assert numbers(pool) == {"02:00:00:aa:bb:0a": None}


def test_a_command_that_is_refused_leaves_no_note(rig, monkeypatch):
    manager, board, pool, _hub = rig

    class NoText:
        def deliver_text(self, conn, dev, command):
            return False

    monkeypatch.setattr(dm_module, "driver_for", lambda dev: NoText())
    with pytest.raises(SendRefused):
        manager.send_text(PORT, "scanall", origin=PERSON)

    board.feed("#scanall", SCANALL_START, AP_A)

    assert board.events == [] and numbers(pool) == {"02:00:00:aa:bb:0a": None}


def test_one_send_is_one_note(rig):
    manager, board, pool, _hub = rig
    manager.send_text(PORT, "scanall", origin=PERSON)
    board.feed(AP_A)

    # The same two lines again, with no command from the host: a second note would let them
    # start the count again while the board's list stayed as it was.
    board.feed("#scanall", SCANALL_START, AP_B)

    assert numbers(pool) == {"02:00:00:aa:bb:0a": 0, "02:00:00:aa:bb:0b": 1}


def test_a_listener_that_raises_does_not_stop_the_write(rig):
    manager, board, _pool, _hub = rig
    manager.on_command_writing(lambda port, command: 1 / 0)

    manager.send_text(PORT, "stopscan", origin=PERSON)

    assert board.events == ["write stopscan"]


def test_a_listener_can_be_removed(rig):
    manager, board, _pool, _hub = rig
    seen = []
    listener = lambda port, command: seen.append(command)  # noqa: E731
    manager.on_command_writing(listener)
    manager.send_text(PORT, "stopscan", origin=PERSON)

    manager.remove_command_writing_callback(listener)
    manager.send_text(PORT, "stopscan", origin=PERSON)

    assert seen == ["stopscan"]


# ── the ingestor and the parser ───────────────────────────────────────

def wire():
    pool = TargetPool(EventBus())
    ingest = TargetIngestor(pool)
    board = Board()
    ingest.attach(board, get_protocol("marauder"))
    return ingest, board, pool


def test_the_note_belongs_to_the_write_and_not_to_what_follows_it():
    ingest, board, pool = wire()

    ingest.note_command_sent(PORT, "scanall")           # no write was announced
    board.feed("#scanall", SCANALL_START, AP_A)

    assert numbers(pool) == {"02:00:00:aa:bb:0a": None}


def test_taking_a_note_back_leaves_the_ones_before_it():
    ingest, board, pool = wire()
    ingest.note_command_writing(PORT, "scanall")
    take_back = ingest.note_command_writing(PORT, "scanall")

    take_back()
    board.feed("#scanall", SCANALL_START, AP_A)         # the first one was written
    board.feed("#scanall", SCANALL_START, AP_B)         # the second never was

    assert numbers(pool) == {"02:00:00:aa:bb:0a": 0, "02:00:00:aa:bb:0b": 1}


class _KeepsNoNotes:
    """A parser that keeps no note of what the app writes. Every parser of the app keeps one in
    its record of the connection, so this one is a stand-in."""

    protocol_name = "stand-in"

    def parse_line(self, _line):
        return None


def test_a_port_with_no_parser_or_a_parser_that_keeps_no_notes_is_left_alone():
    ingest, _board, _pool = wire()

    assert ingest.note_command_writing("COM_NONE", "scanall") is None
    other = TargetIngestor(TargetPool(EventBus()))
    other.attach(Board("COM9"), _KeepsNoNotes())
    assert other.note_command_writing("COM9", "scanall") is None


def test_the_parser_forgets_the_newest_note_of_that_command_only():
    parser = MarauderProtocol()
    parser.note_command("scanall")
    parser.note_command("stopscan")
    parser.note_command("scanall")

    parser.forget_command("  ScanAll ")
    parser.forget_command("list -a")                    # never noted: nothing happens

    assert [note[0] for note in parser._sent] == ["scanall", "stopscan"]
