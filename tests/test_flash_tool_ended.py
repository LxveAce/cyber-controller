"""Work on a board whose esptool did not end by itself: the app ended it, because it printed
nothing for too long, or it could not be started.

esptool is stood in for, and with it the board: each run prints esptool's own lines and then
ends with its code, or is cut. A stand-in cuts a run the way the runner does, with what the
runner calls once it has ended a tool (``tool_process.ended_silent``), and a start that failed
answers what the runner answers for one. The real reading of a board
(``flash_core.read_board``) reads the stand-in's lines.

The lines are esptool's own: of 5.3.0 as installed (``cmds.py``, ``loader.py``) and of 4.7.0
(``evidence/esptool-source``). No esptool is started and no port is opened, and the stores
are those of the suite's throwaway home.
"""
from __future__ import annotations

import io
import os
import shutil
from pathlib import Path

import conftest
import pytest

from src.core import backup, firmware_files, flash_core, flash_engine, tool_process
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FirmwareProfile,
    FlashEngine,
    FlashOutcome,
    RestoreOutcome,
)
from tests.esp_image_vectors import MIB, esp_image_bytes, merged_image_bytes

PORT = "PORT-OF-A-TEST"


def test_a_started_tool_error_leaves_the_board_contents_unknown():
    words = []
    outcome = FlashEngine._tool_ended(1, "dfu-util", lambda _percent, line: words.append(line))
    assert outcome.wrote is True
    assert "Flash failed" not in words
    assert "error" in words[-1].lower()
    assert "not known" in words[-1].lower()


def test_a_runner_timeout_is_not_described_as_a_process_exit_code():
    outcome = FlashEngine._tool_ended(-1, "upload_image_tool", None)
    assert "tool ended with an error" in outcome.message
    assert "exit -1" not in outcome.message


SILENT = "esptool printed nothing for 5 minutes, so the app ended it."
RESET = "Press the board's reset button before you use it again."
WRITE_BEGUN = ("The write had begun, so the board may not start until it is flashed again, and "
               "it can be flashed again.")
ERASE_BEGUN = "The erase was already with the board, so it may run to its end."
#: esptool 5.3.0 reads a board (``flash_id``): the chip first, then the flash.
CHIP = ["Connecting....", "Detecting chip type... ESP32", f"Connected to ESP32 on {PORT}:",
        "Chip type:          ESP32-D0WD-V3 (revision v3.1)", "Stub flasher running."]
READ = CHIP + ["Manufacturer: 5e", "Device: 4016", "Detected flash size: 4MB"]
#: What a write prints before its first block: ``write_flash`` in ``cmds.py``, and
#: ``flash_defl_begin`` in ``loader.py``, the same words in 4.7.0 and 5.3.0.
BEFORE_THE_WRITE = ["Configuring flash size...",
                    "Flash will be erased from 0x00000000 to 0x000fffff...",
                    "Compressed 1048576 bytes to 4096..."]
#: The first line of a write's progress, printed as the first block is sent: 5.3.0 (its
#: ``progress_bar`` into a pipe) and 4.7.0. A loader in ROM erases first and says so in both.
WRITING_5 = "Writing at 0x00000000 [                              ]   0.0% 0/4096 bytes... "
WRITING_4 = "Writing at 0x00000000... (100 %)"
ROM_ERASES = "Erasing flash..."
#: The line ``erase_flash`` prints just before the chip gets the command.
ERASING_5 = "Erasing flash memory (this may take a while)..."
ERASING_4 = "Erasing flash (this may take a while)..."
#: A run that the app ends.
CUT = "cut"


@pytest.fixture(autouse=True)
def empty_stores():
    for folder in (backup.folder(), firmware_files.folder()):
        assert Path(conftest.TEST_HOME).resolve() in Path(folder).resolve().parents, folder
        shutil.rmtree(folder)


class Esptool:
    """Stands in for esptool, one run after the other. Each run is (lines, end): the lines
    are printed, and then the run ends with *end* as its code, or is cut (``CUT``)."""

    def __init__(self, monkeypatch, *runs, gone=True):
        self.runs, self.ran, self.said = list(runs), [], []
        self.engine = FlashEngine()

        def run_stream(argv, on_line, **_kwargs):
            self.ran.append(list(argv))
            lines, end = self.runs.pop(0)
            for line in lines:
                on_line(line)
            if end == CUT:
                return tool_process.ended_silent(on_line, "esptool",
                                                 tool_process.ESPTOOL_SILENCE, gone=gone)
            return end

        monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    def progress(self, percent, message):
        self.said.append((percent, message))


def kept_backup() -> None:
    path = os.path.join(backup.folder(), "kept.bin")
    Path(path).write_bytes(b"\x5a" * MIB)
    backup.write_meta(path, chip="esp32", port=PORT, flash_size=hex(MIB), size_detected=True)


def kept_file(content: bytes) -> str:
    return firmware_files.take("mine.bin", len(content), io.BytesIO(content).read)


def whole_image() -> bytes:
    return merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0]


# -- a reading the app ended ----------------------------------------------------------------------

#: Each piece of work on a board, started, and what did not happen when its reading was cut.
WORKS = {
    "flash": (lambda e: e.engine.flash_outcome(
        PORT, FirmwareProfile(local_path=firmware_files.path_of(kept_file(whole_image()))),
        e.progress),
        "Nothing was written."),
    "file": (lambda e: e.engine.flash_file_outcome(PORT, kept_file(whole_image()), e.progress),
             "Nothing was written."),
    "backup": (lambda e: e.engine.backup_outcome(PORT, e.progress), "No backup was made."),
    "restore": (lambda e: e.engine.restore_outcome(PORT, "kept.bin", e.progress),
                "Nothing was written."),
    "erase": (lambda e: e.engine.erase_outcome(PORT, e.progress), "Nothing was erased."),
}
RECORDS = {"flash": FlashOutcome, "file": FlashOutcome, "backup": BackupOutcome,
           "restore": RestoreOutcome, "erase": EraseOutcome}


@pytest.mark.parametrize("before", [[], CHIP], ids=["before anything", "after the chip"])
@pytest.mark.parametrize("work", sorted(WORKS))
def test_work_whose_reading_was_cut_ends_in_the_words_of_the_cut(monkeypatch, work, before):
    """A chip that esptool named before the app ended it was taken for a reading with no
    size, and a backup then read 4 MB of a board of any size. A reading cut before the chip
    was one esptool could not do, in its last line's words."""
    kept_backup()
    esptool = Esptool(monkeypatch, (before, CUT))
    start, not_done = WORKS[work]

    outcome = start(esptool)

    message = f"{SILENT} {not_done} {RESET}"
    wrote = {"wrote": False} if RECORDS[work] in (FlashOutcome, RestoreOutcome) else {}
    assert outcome == RECORDS[work](False, message=message, not_read="ended", stopped="silent",
                                    **wrote)
    assert esptool.said[-1] == (0, message)
    assert len(esptool.ran) == 1, "nothing is started after the reading"


@pytest.mark.parametrize("work", sorted(WORKS))
def test_work_whose_esptool_ended_by_itself_was_not_stopped(monkeypatch, work):
    """Each work gets as far as esptool's run after the reading, which ends with 2."""
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), ([], 2))

    outcome = WORKS[work][0](esptool)

    assert not outcome.ok and outcome.stopped == ""
    assert len(esptool.ran) == 2, outcome.message


@pytest.mark.parametrize("before", [[], CHIP], ids=["before anything", "after the chip"])
def test_a_board_whose_reading_was_cut_was_not_read(monkeypatch, before):
    esptool = Esptool(monkeypatch, (before, CUT))

    board = esptool.engine.board(PORT)

    assert board == flash_core.Board(None, None, flash_core.ENDED, SILENT)
    assert flash_engine.board_not_read(PORT, board) == f"{SILENT} The board was not read. {RESET}"


def test_a_chip_named_before_the_app_ended_esptool_is_no_chip(monkeypatch):
    """"Detect chip" showed the chip, and nothing said that the chip stays in esptool's loader
    until it is reset."""
    Esptool(monkeypatch, (CHIP, CUT))
    lines: list = []

    assert flash_core.detect_chip(PORT, lines.append) is None
    assert lines[-2:] == [tool_process.ENDED_MARK + SILENT, f"[note] {RESET}"]


def test_a_chip_named_by_an_esptool_that_ended_by_itself_is_read(monkeypatch):
    Esptool(monkeypatch, (CHIP, 0))

    assert flash_core.detect_chip(PORT, lambda line: None) == "esp32"


# -- the step after the reading -------------------------------------------------------------------

def test_a_backup_the_app_ended_leaves_nothing_in_the_store(monkeypatch):
    esptool = Esptool(monkeypatch, (READ, 0), ([], CUT))

    outcome = esptool.engine.backup_outcome(PORT, esptool.progress)

    message = f"{SILENT} No backup was made. {RESET}"
    assert outcome == BackupOutcome(False, message=message, chip="esp32", stopped="silent")
    assert esptool.said[-1] == (0, message)
    assert os.listdir(backup.folder()) == [] and backup.known() == []


def test_a_backup_to_a_file_the_app_ended_says_so_and_to_press_reset(monkeypatch, tmp_path):
    """It said only "Backup failed", and the chip stays in esptool's loader until it is reset.
    esptool 4.7.0 draws the progress of a read on one line that ends when the read does."""
    esptool = Esptool(monkeypatch, (READ, 0), (["Reading at 0x00010000... (25 %)"], CUT))

    made = esptool.engine.backup(PORT, tmp_path / "the backup.bin", esptool.progress)

    assert made is False
    assert esptool.said[-1] == (0, f"{SILENT} No backup was made. {RESET}")


@pytest.mark.parametrize("lines, wrote", [
    ([], False), (BEFORE_THE_WRITE, False), (BEFORE_THE_WRITE + [WRITING_5], True),
    (BEFORE_THE_WRITE + [WRITING_4], True), ([ROM_ERASES], True)],
    ids=["before anything", "before the first block", "at the first block, 5.3.0",
         "at the first block, 4.7.0", "a loader in ROM erasing"])
def test_a_restore_the_app_ended_has_written_once_esptool_said_it_began(monkeypatch, lines,
                                                                         wrote):
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), (lines, CUT))

    outcome = esptool.engine.restore_outcome(PORT, "kept.bin", esptool.progress)

    message = f"{SILENT} {WRITE_BEGUN if wrote else 'Nothing was written.'} {RESET}"
    assert outcome == RestoreOutcome(False, message=message, wrote=wrote, chip="esp32",
                                     stopped="silent")
    assert esptool.said[-1] == (0, message)


@pytest.mark.parametrize("lines, started", [([], False), ([ERASING_5], True), ([ERASING_4], True)],
                         ids=["before its line", "after its line, 5.3.0", "after its line, 4.7.0"])
def test_an_erase_the_app_ended_after_its_line_may_run_to_its_end(monkeypatch, lines, started):
    """The chip erases as one call and answers when it is done, whatever becomes of esptool."""
    esptool = Esptool(monkeypatch, (READ, 0), (lines, CUT))

    outcome = esptool.engine.erase_outcome(PORT, esptool.progress)

    message = f"{SILENT} {ERASE_BEGUN if started else 'Nothing was erased.'} {RESET}"
    assert outcome == EraseOutcome(False, message=message, started=started, chip="esp32",
                                   stopped="silent")
    assert esptool.said[-1] == (0, message)


@pytest.mark.parametrize("lines, wrote", [
    (BEFORE_THE_WRITE, False), (BEFORE_THE_WRITE + [WRITING_5], True),
    ([ERASING_5, "Flash memory erased successfully in 7.2 seconds."], True)],
    ids=["before the first block", "at the first block", "after the erase of the whole flash"])
def test_a_flash_the_app_ended_has_written_once_esptool_said_it_began(monkeypatch, lines, wrote):
    esptool = Esptool(monkeypatch, (READ, 0), (lines, CUT))

    outcome = esptool.engine.flash_file_outcome(PORT, kept_file(whole_image()), esptool.progress)

    message = f"{SILENT} {WRITE_BEGUN if wrote else 'Nothing was written.'} {RESET}"
    assert outcome == FlashOutcome(False, message=message, wrote=wrote, chip="esp32",
                                   stopped="silent")
    assert esptool.said[-1] == (0, message) and not outcome.verified


def test_an_app_whose_table_read_was_cut_was_not_written(monkeypatch):
    app = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)
    esptool = Esptool(monkeypatch, (READ, 0), ([], CUT))

    outcome = esptool.engine.flash_file_outcome(PORT, kept_file(app), esptool.progress)

    message = f"{SILENT} Nothing was written. {RESET}"
    assert outcome == FlashOutcome(False, message=message, wrote=False, chip="esp32",
                                   stopped="silent")
    assert len(esptool.ran) == 2, "nothing is written after the table"


def test_a_table_that_esptool_could_not_read_is_not_taken_for_a_cut(monkeypatch):
    app = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)
    esptool = Esptool(monkeypatch, (READ, 0), ([], 2))

    outcome = esptool.engine.flash_file_outcome(PORT, kept_file(app), esptool.progress)

    assert outcome.stopped == "" and outcome.message.startswith(
        f"Nothing was written. The partition table of the board on {PORT} could not be read")


def test_a_tool_that_was_not_seen_to_end_is_said_to_hold_the_port_maybe(monkeypatch):
    esptool = Esptool(monkeypatch, (READ, 0), ([], CUT), gone=False)

    outcome = esptool.engine.backup_outcome(PORT, esptool.progress)

    assert outcome.message == (f"{SILENT} {tool_process.NOT_SEEN_GONE} No backup was made. "
                               f"{RESET}")


# -- what is read from the lines of a run ---------------------------------------------------------

@pytest.mark.parametrize("line, begun", [
    (ERASING_5, True), (ERASING_4, True), (ROM_ERASES, True), (WRITING_5, True),
    (WRITING_4, True), ("\x1b[1A\x1b[2K" + WRITING_5, True),
    ("Writing 'bootloader.bin' at 0x00001000...", False), (BEFORE_THE_WRITE[1], False),
    (BEFORE_THE_WRITE[2], False), ("Hash of data verified.", False),
    ("Wrote 1048576 bytes at 0x00000000", False)],
    ids=["erase 5.3.0", "erase 4.7.0", "a loader in ROM", "progress 5.3.0", "progress 4.7.0",
         "behind the codes of a terminal", "the name of a file to come", "the range to erase",
         "compressed", "the hash", "what was written"])
def test_the_lines_with_which_esptool_begins_to_change_a_flash(line, begun):
    assert flash_core.began_to_change(["Connecting....", line]) is begun


def test_only_the_last_line_of_a_run_says_that_the_app_ended_it():
    line = tool_process.ENDED_MARK + SILENT

    assert flash_core.ended_said(["Connecting....", line]) == SILENT
    assert flash_core.ended_said([line, "[exit 0]"]) == ""
    assert flash_core.ended_said([]) == ""


# -- an esptool that could not be started ---------------------------------------------------------

#: What the runner says and answers for a program the system would not start.
NOT_STARTED = (["[error] [WinError 193] %1 is not a valid Win32 application"],
               tool_process.NOT_STARTED)


def test_a_flash_whose_esptool_could_not_be_started_wrote_nothing(monkeypatch):
    """It was said to have written, and to have failed in esptool's words."""
    esptool = Esptool(monkeypatch, (READ, 0), NOT_STARTED)

    outcome = esptool.engine.flash_file_outcome(PORT, kept_file(whole_image()), esptool.progress)

    message = "Nothing was written. The program esptool could not be started."
    assert outcome == FlashOutcome(False, message=message, wrote=False, chip="esp32")
    assert esptool.said[-1] == (0, message)


def test_a_backup_whose_esptool_could_not_be_started_was_not_made(monkeypatch):
    esptool = Esptool(monkeypatch, (READ, 0), NOT_STARTED)

    outcome = esptool.engine.backup_outcome(PORT, esptool.progress)

    message = "No backup was made. The program esptool could not be started."
    assert outcome == BackupOutcome(False, message=message, chip="esp32")
    assert esptool.said[-1] == (0, message) and os.listdir(backup.folder()) == []


def test_a_restore_whose_esptool_could_not_be_started_wrote_nothing(monkeypatch):
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), NOT_STARTED)

    outcome = esptool.engine.restore_outcome(PORT, "kept.bin", esptool.progress)

    message = "Nothing was written. The program esptool could not be started."
    assert outcome == RestoreOutcome(False, message=message, wrote=False, chip="esp32")
    assert esptool.said[-1] == (0, message)


def test_an_erase_whose_esptool_could_not_be_started_did_not_begin(monkeypatch):
    esptool = Esptool(monkeypatch, (READ, 0), NOT_STARTED)

    outcome = esptool.engine.erase_outcome(PORT, esptool.progress)

    message = "Nothing was erased. The program esptool could not be started."
    assert outcome == EraseOutcome(False, message=message, started=False, chip="esp32")
    assert esptool.said[-1] == (0, message)
