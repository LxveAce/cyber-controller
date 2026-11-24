"""Work on a board that a person asks to stop.

The engine holds the work on each port with what a cancel needs of it: its kind, the id its
route gave it, when it began, whether a tool has the board to write, and whether it was asked
to stop. The runner of the work's tools finds that on its own thread.

esptool is stood in for, and with it the board, as in ``tests/test_flash_tool_ended.py``. No
esptool is started and no port is opened, and the stores are those of the suite's throwaway
home.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import conftest
import pytest

from src.core import backup, firmware_files, flash_core, tool_process
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.test_flash_tool_ended import kept_backup, kept_file, whole_image

PORT = "PORT-OF-A-TEST"
#: The id a route gave the work.
WORK = "0a1b2c3d"


@pytest.fixture(autouse=True)
def empty_stores():
    for folder in (backup.folder(), firmware_files.folder()):
        assert Path(conftest.TEST_HOME).resolve() in Path(folder).resolve().parents, folder
        shutil.rmtree(folder)


#: Each piece of work on a board, started with the id its route gave it, by its kind.
STARTS = {
    "flash": lambda engine: engine.flash_outcome(
        PORT, FirmwareProfile(local_path=firmware_files.path_of(kept_file(whole_image()))),
        work_id=WORK),
    "board": lambda engine: engine.board(PORT, work_id=WORK),
    "backup": lambda engine: engine.backup_outcome(PORT, work_id=WORK),
    "restore": lambda engine: engine.restore_outcome(PORT, "kept.bin", work_id=WORK),
    "erase": lambda engine: engine.erase_outcome(PORT, work_id=WORK),
    "flash-file": lambda engine: engine.flash_file_outcome(PORT, kept_file(whole_image()),
                                                           work_id=WORK),
}


# -- the work on a port -------------------------------------------------------------------------

@pytest.mark.parametrize("kind", sorted(STARTS))
def test_the_work_on_a_port_is_held_with_its_kind_its_id_and_when_it_began(monkeypatch, kind):
    """The engine knew that a port was busy and nothing more, and no id reached it."""
    kept_backup()
    engine = FlashEngine()
    seen = []

    def read_board(port, on_line):
        work = engine._busy_ports[port]
        seen.append((work.kind, work.id, work.since, work.writing, work.stop.is_set()))
        return flash_core.Board(None, None, flash_core.NO_ANSWER)

    monkeypatch.setattr(flash_core, "read_board", read_board)
    before = time.time()

    STARTS[kind](engine)

    [(held_as, its_id, since, writing, asked)] = seen
    assert (held_as, its_id, writing, asked) == (kind, WORK, False, False)
    assert before <= since <= time.time()
    assert engine.active_ports() == [] and not engine.is_port_busy(PORT)


def test_the_runner_finds_the_work_of_its_own_thread(monkeypatch):
    """The runner learns that the work it runs a tool for was asked to stop with no argument
    of its own: every stand-in of the runner takes two."""
    engine = FlashEngine()
    seen = []

    def read_board(port, on_line):
        seen.append(tool_process.stop_asked())
        engine._busy_ports[port].stop.set()
        seen.append(tool_process.stop_asked())
        return flash_core.Board(None, None, flash_core.NO_ANSWER)

    monkeypatch.setattr(flash_core, "read_board", read_board)

    engine.board(PORT, work_id=WORK)

    assert seen == [False, True]
    assert tool_process.stop_asked() is False, "work that is over is no work of the thread"


def test_work_inside_other_work_on_the_thread_leaves_the_other_to_it():
    engine = FlashEngine()

    with engine._port_guard("COM9", "backup", WORK):
        engine._busy_ports["COM9"].stop.set()
        with engine._port_guard("COM3", "board"):
            assert tool_process.stop_asked() is False
        assert tool_process.stop_asked() is True
    assert tool_process.stop_asked() is False
