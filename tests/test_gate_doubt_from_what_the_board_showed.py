"""A gate is in doubt by what its board itself showed start on this connection.

Each time a gate shows, its watch asks the device manager what on the port prints what other
devices send. The cross-comm hub hands the manager its ingestor's answer
(``TargetIngestor.prints_from_air``), which names a thing only when the board's own line showed
it start on this connection since the last sign of a restart. Not known and nothing runs are the
same for a gate: a prompt that is the first line of a connection is read before the ingestor has
attached anything, it is most likely a real gate, and the app must be sure of it.

Every line goes through the device manager's real ``SerialConnection`` over a stand-in for
``serial.Serial``: no port is opened. The LxveOS lines are as lxveos_cli.c of 3b1c401 prints
them, and the boot ROM's as the Arduino core's examples show them, as unit E3ja's tests take them.
"""
from __future__ import annotations

import pytest

from src.core import serial_handler
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin
from src.models.device import Device
from tests.support.sim_gate import PROMPT
from tests.test_identify_flipper import Recorder
from tests.test_prints_from_air_by_port import PORTAL, PORTAL_UP, REBOOTING, ROM

# An LxveNode base's own line, naming the firmware of the board it relays (lxvenode.py).
NODE = "LXVENODE/1 node role=base fw=0.1.0 target=lxveos"


class Board:
    """A board on COM7 behind the app's real reader, with its manager and, unless left out, the
    hub the app builds on that manager."""

    def __init__(self, monkeypatch, firmware="lxveos", hub=True, **record):
        self.serial = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: self.serial)
        self.dm = DeviceManager(identify_on_connect=lambda: False)
        self.hub = CrossCommHub(self.dm) if hub else None
        self.dm.add_device(Device(port="COM7", firmware=firmware, **record))

    def open(self) -> Board:
        self.dm.open_connection("COM7")
        return self

    def prints(self, *lines: str) -> None:
        """The board prints *lines*, and each reaches every listener before this returns."""
        self.serial.print("".join(line + "\r\n" for line in lines))
        assert self.serial.wait_read_out(), "what the board printed was never read"

    def gate(self) -> tuple[bool, bool, tuple[str, ...]]:
        watch = self.dm._wires["COM7"].watch
        return watch.gated, watch.sure, watch.doubt

    def close(self) -> None:
        self.dm.close_connection("COM7")
        if self.hub is not None:
            self.hub.close()


@pytest.fixture
def boards(monkeypatch):
    made: list[Board] = []

    def make(**kwargs) -> Board:
        made.append(Board(monkeypatch, **kwargs))
        return made[-1]

    yield make
    for board in made:
        board.close()


def test_a_board_that_showed_its_portal_start_gives_a_gate_in_doubt_that_names_it(boards):
    board = boards().open()

    board.prints(PORTAL_UP, PROMPT)

    assert board.gate() == (True, False, (PORTAL,))


def test_the_same_board_after_the_app_wrote_reboot_gives_a_sure_gate(boards):
    board = boards().open()
    board.prints(PORTAL_UP)

    board.dm.send_text("COM7", "reboot", origin=Origin.PERSON)
    board.prints(REBOOTING, PROMPT)

    assert board.serial.written() == b"reboot\n"
    assert board.gate() == (True, True, ())


@pytest.mark.parametrize("rom", ROM)
def test_the_same_board_after_a_boot_rom_line_gives_a_sure_gate(boards, rom):
    board = boards().open()

    board.prints(PORTAL_UP, rom, PROMPT)

    assert board.gate() == (True, True, ())


@pytest.mark.parametrize("firmware, record, lines", [
    ("marauder", {}, ()),
    # The far board is read as LxveOS because a person named it, not by the node line.
    ("lxvenode", {"relayed_firmware": "lxveos"}, (NODE, PORTAL_UP))],
    ids=["marauder", "a relay of an lxveos board that started its portal"])
def test_a_port_with_no_table_gives_a_sure_gate(boards, firmware, record, lines):
    board = boards(firmware=firmware, **record).open()
    board.prints(*lines)
    assert board.dm.get_device("COM7").seen_running == (PORTAL,) * bool(lines)

    board.prints(PROMPT)

    assert board.gate() == ((True, False, ()) if firmware == "lxvenode" else (True, True, ()))


def test_a_prompt_read_before_the_ingestor_attached_gives_a_sure_gate(boards):
    board = boards(hub=False)
    # Called before the hub's own: the board's first line is read before its ingestor attaches.
    board.dm.on_connection_opened(lambda _port, _conn: board.prints(PROMPT))
    board.hub = CrossCommHub(board.dm)
    first = board.open().gate()

    board.prints(PORTAL_UP, PROMPT)

    assert (first, board.gate()) == ((True, True, ()), (True, False, (PORTAL,)))


def test_a_manager_no_hub_was_built_on_is_sure_of_every_gate(boards):
    board = boards(hub=False, seen_running=(PORTAL,)).open()

    board.prints(PROMPT)

    assert board.gate() == (True, True, ())


def test_once_the_hub_closed_every_gate_is_sure(boards):
    board = boards().open()
    board.prints(PORTAL_UP)

    board.hub.close()
    board.prints(PROMPT)

    assert board.gate() == (True, True, ())
