"""A backup into the store, a restore from it and an erase, each with its record.

The flash engine reads the board, then does the work with esptool, and answers with what
happened and why. Here the board and esptool are stood in for. The lines the stand-in prints
are esptool's own, from the source of 4.7.0 (``evidence``) and of the installed 5.3.0
(``cmds.py``: ``read_flash``, ``write_flash``, ``erase_flash``). No esptool is started, no port
is opened, and the store is the one of the suite's throwaway home.
"""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import conftest
import pytest

from src.core import backup, flash_core
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FlashEngine,
    FlashStatus,
    RestoreOutcome,
)
from src.security import win_acl

PORT = "PORT-OF-A-TEST"
OTHER_PORT = "ANOTHER-PORT-OF-A-TEST"
ESCAPED_WORD = ("The app cannot tell how far the work got. Check the diagnostic report "
                "for details.")
MB = 1024 * 1024
READ_5 = "Read 1048576 bytes from 0x00000000 in 12.3 seconds (682.0 kbit/s) to 'a.bin'."
WROTE_5 = ["Wrote 1048576 bytes (4096 compressed) at 0x00000000 in 9.6 seconds (873.8 kbit/s).",
           "Verifying written data...", "Hash of data verified."]
WROTE_4 = ["Wrote 1048576 bytes (4096 compressed) at 0x00000000 in 9.6 seconds "
           "(effective 873.8 kbit/s)...", "Hash of data verified."]
ERASED_5 = ["Erasing flash memory (this may take a while)...",
            "Flash memory erased successfully in 7.2 seconds."]
ERASED_4 = ["Erasing flash (this may take a while)...", "Chip erase completed successfully in 7.2s"]
NO_ANSWER = ["A fatal error occurred: Failed to connect to ESP32: No serial data received."]
SECURED = ["A fatal error occurred: Active security features detected, erasing flash is disabled "
           "as a safety measure. Use the force argument to override, please use with caution, "
           "otherwise it may brick your device!"]
#: What the stand-in for the reading of a board prints, as esptool does while it reads one.
READING = "Detecting chip type... ESP32"
REASONS = (flash_core.NO_ANSWER, flash_core.NO_PORT, flash_core.NO_TOOL, flash_core.UNKNOWN_CHIP,
           flash_core.NOT_READ)


@pytest.fixture(autouse=True)
def an_empty_store():
    """The suite has one home for the whole run. Each test here begins with the store emptied,
    after a look that it is the store of the suite's throwaway home."""
    folder = Path(backup.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


class Bench:
    """A board and an esptool that are stood in for, and what was asked of each."""

    def __init__(self, monkeypatch, board, says=(), code=0, reads=None):
        self.engine, self.asked, self.ran, self.said = FlashEngine(), [], [], []
        self.checked, self.handed = [], []
        self.busy_while_asked, self.status_while_asked = [], []
        hash_file = backup._sha256_file

        def checked_hash(path):
            digest = hash_file(path)
            self.checked.append((str(path), digest))
            return digest

        def read_board(port, on_line):
            self.asked.append(port)
            self.busy_while_asked.append(self.engine.is_port_busy(port))
            self.status_while_asked.append(self.engine.status)
            if board is None:
                pytest.fail("the board was asked, and it was not to be")
            on_line(READING)
            return flash_core.Board(*board)

        def run_stream(argv, on_line, *, result=False):
            self.ran.append(list(argv[3:]))
            if "write_flash" in argv:
                self.handed.append((argv[-1], Path(argv[-1]).read_bytes()))
            if "read_flash" in argv and reads is not None:
                Path(argv[-1]).write_bytes(reads)
            for line in says:
                on_line(line)
            return code

        monkeypatch.setattr(flash_core, "read_board", read_board)
        monkeypatch.setattr(flash_core, "_run_stream", run_stream)
        monkeypatch.setattr(backup, "_sha256_file", checked_hash)
        monkeypatch.setattr(flash_core, "detect_chip",
                            lambda port, on_line: pytest.fail("the older question was asked"))

    def progress(self, percent, message):
        self.said.append((percent, message))


@pytest.fixture
def bench(monkeypatch):
    def make(board=("esp32", 1), **how):
        return Bench(monkeypatch, board, **how)

    return make


def kept(content: bytes = b"\x5a" * MB, name: str = "kept.bin", **record) -> str:
    """Put a backup into the store, with the record of one taken from an ESP32 with 1MB."""
    path = os.path.join(backup.folder(), name)
    Path(path).write_bytes(content)
    backup.write_meta(path, **{"chip": "esp32", "port": PORT, "flash_size": hex(len(content)),
                               "size_detected": True, **record})
    return path


def assert_the_checked_private_copy_was_written(b: Bench, original: str) -> None:
    assert len(b.handed) == 1
    copy, data = b.handed[0]
    assert copy == b.ran[0][-1] and copy != original
    assert Path(copy).parent != Path(original).parent
    digest = hashlib.sha256(data).hexdigest()
    assert b.checked == [(copy, digest)]
    assert digest == backup._read_meta(original)["sha256"]
    assert data == Path(original).read_bytes()
    assert not Path(copy).exists(), "the private copy is removed after the restore"


# -- the board ------------------------------------------------------------------------------------

def test_the_board_is_asked_with_its_port_held(bench):
    b = bench(board=("esp32s3", 8))

    assert b.engine.board(PORT, b.progress) == flash_core.Board("esp32s3", 8)
    assert b.asked == [PORT] and b.busy_while_asked == [True], "no other work starts meanwhile"
    assert b.engine.is_port_busy(PORT) is False and b.ran == []
    assert b.said == [(0, READING)], "what esptool prints while it reads goes on to the progress"


def test_a_board_that_cannot_be_read_is_given_with_its_reason(bench):
    b = bench(board=(None, None, flash_core.NO_PORT, "Access is denied."))

    assert b.engine.board(PORT) == flash_core.Board(None, None, "no port", "Access is denied.")


def test_a_board_on_a_busy_port_is_not_asked(bench):
    b = bench(board=None)

    with b.engine._port_guard(PORT):
        assert b.engine.board(PORT, b.progress) is None

    assert b.said == [(0, f"Port {PORT} is busy with another flash/backup/erase.")]


# -- a backup -------------------------------------------------------------------------------------

def test_a_backup_goes_into_the_store_with_its_record(bench, monkeypatch):
    secured: list = []
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda path, **_how: secured.append(os.path.basename(str(path))) or True)
    b = bench(board=("esp32s3", 1), reads=b"\xa5" * MB, says=[READ_5])

    outcome = b.engine.backup_outcome(PORT, b.progress, label="desk", baud=115200)

    name = outcome.name
    path = os.path.join(backup.folder(), name)
    sha = hashlib.sha256(b"\xa5" * MB).hexdigest()
    assert outcome == BackupOutcome(True, name=name, chip="esp32s3", size=MB, sha256=sha,
                                    size_detected=True)
    assert name.startswith("esp32s3_20") and name.endswith("_desk.bin")
    assert b.ran == [["--chip", "esp32s3", "--port", PORT, "--baud", "115200", "read_flash", "0x0",
                      "0x100000", path]], "one call after the reading, for the size the board gave"
    assert backup.known() == [{
        "name": name, "size": MB, "chip": "esp32s3", "port": PORT, "flash_size": "0x100000",
        "size_detected": True, "sha256": sha, "taken": backup._read_meta(path)["timestamp"],
        "label": "desk"}]
    assert [kept for kept in secured if kept != "backups"] == [name, name + ".meta"], (
        "the backup and its record, for this account only")
    assert b.said[-1] == (100, "Backup complete") and b.engine.status == FlashStatus.DONE
    assert (0, READ_5) in b.said, "esptool's lines go on to the progress"
    assert b.status_while_asked == [FlashStatus.BACKING_UP] and b.said[0] == (0, READING)


def test_a_backup_of_a_board_that_gave_no_size_reads_4mb_and_says_it_is_a_guess(bench):
    b = bench(board=("esp32", None), reads=b"\x00" * 4 * MB)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    guess = ("The size of the flash could not be read, so 4 MB were read. If the board has more, "
             "this backup is cut short.")
    assert (outcome.ok, outcome.size, outcome.size_detected, outcome.message) == (
        True, 4 * MB, False, guess)
    assert b.ran[0][-2] == "0x400000"
    assert b.said[-1] == (100, "Backup complete. " + guess)
    assert backup.known()[0]["size_detected"] is False


@pytest.mark.parametrize("why", REASONS)
def test_a_board_that_cannot_be_read_is_not_backed_up(bench, why):
    b = bench(board=(None, None, why, "its own word"))

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, message=b.said[-1][1], not_read=why)
    assert outcome.message.startswith("No backup was made. ") and b.said[-1][0] == 0
    assert b.ran == [] and backup.known() == [] and b.engine.status == FlashStatus.ERROR


def test_a_backup_that_esptool_could_not_read_leaves_nothing_in_the_store(bench):
    b = bench(reads=b"\x00" * 1000, says=NO_ANSWER, code=2)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        "Backup failed. esptool said: Failed to connect to ESP32: No serial data received."))
    assert backup.known() == [] and os.listdir(backup.folder()) == []
    assert b.said[-1] == (0, outcome.message) and b.engine.status == FlashStatus.ERROR


def test_a_backup_that_esptool_called_failed_is_not_kept_for_being_long_enough(bench):
    """esptool writes the file and then restarts the board. A run that ends with an error
    after the file is whole is still a run esptool called failed, and what it left is not
    taken for a backup."""
    b = bench(reads=b"\x00" * MB, says=NO_ANSWER, code=2)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        "Backup failed. esptool said: Failed to connect to ESP32: No serial data received."))
    assert os.listdir(backup.folder()) == []


def test_a_backup_that_failed_with_no_word_says_that_it_failed(bench):
    assert bench(code=1).engine.backup_outcome(PORT).message == "Backup failed."


@pytest.mark.parametrize("reads, got", [(b"\x00" * (MB - 1), MB - 1), (b"\x00" * (MB + 1), MB + 1),
                                        (b"", 0), (None, 0)],
                         ids=["a byte short", "a byte long", "empty", "no file at all"])
def test_a_backup_that_is_not_as_long_as_the_flash_is_one_that_failed(bench, reads, got):
    """esptool ended well. What it left is still not the board's flash."""
    b = bench(reads=reads)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        f"Backup failed. The file came out {got} bytes long, and the flash has {MB}. It was "
        "removed."))
    assert os.listdir(backup.folder()) == []


def test_a_backup_on_a_busy_port_does_not_start(bench):
    b = bench(board=None)

    with b.engine._port_guard(PORT):
        outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, busy=True, message=(
        f"Port {PORT} is busy with another flash/backup/erase. No backup was made."))
    assert b.said == [(0, outcome.message)] and b.ran == []


def test_a_backup_that_raises_is_a_backup_that_failed(bench, monkeypatch):
    b = bench()
    monkeypatch.setattr(backup, "new_path", lambda chip, label="": 1 / 0)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, message=f"Backup failed. {ESCAPED_WORD}")
    assert b.said[-1] == (0, outcome.message) and b.engine.status == FlashStatus.ERROR
    assert b.engine.is_port_busy(PORT) is False, "the port is let go"


def test_a_backup_whose_record_cannot_be_written_is_removed(bench, monkeypatch):
    """A backup with no record cannot be held against a board, so the app would never write
    it back. It is not left in the store as if it were one."""
    b = bench(reads=b"\x00" * MB)

    def no_room(path, **_what):
        Path(path + ".meta").write_text("chip=", encoding="utf-8")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup, "write_meta", no_room)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        "Backup failed. The record of the backup could not be written, so the backup was "
        "removed. The system said: No space left on device."))
    assert os.listdir(backup.folder()) == [] and b.said[-1] == (0, outcome.message)
    assert b.engine.status == FlashStatus.ERROR


def test_while_the_flash_is_read_the_name_of_the_backup_is_held_and_nothing_is_listed(
        bench, monkeypatch):
    """esptool writes its file when it has read the whole flash, which takes minutes. The name
    is held before that, so that no other backup is given it, and nothing is made under it."""
    b, seen = bench(), []

    def run_stream(argv, _on_line, *, result=False):
        seen.append((os.listdir(backup.folder()), os.path.lexists(argv[-1]), backup.known()))
        Path(argv[-1]).write_bytes(b"\xa5" * MB)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    outcome = b.engine.backup_outcome(PORT)

    assert outcome.ok and seen == [([outcome.name + ".taken"], False, [])]
    assert sorted(os.listdir(backup.folder())) == [outcome.name, outcome.name + ".meta"], (
        "the name is let go of once the backup is in place")


def another_backup_while_the_first_is_read(b, monkeypatch, first_reads, code=0):
    """Stand in for esptool so that a backup of a board on another port begins and ends while
    the first is read, in the same second and with the same label. Gives a list that holds
    the record of that other backup."""
    other = []

    def run_stream(argv, _on_line, *, result=False):
        if other:
            Path(argv[-1]).write_bytes(b"\x02" * MB)
            return 0
        other.append(None)
        other[0] = b.engine.backup_outcome(OTHER_PORT)
        if first_reads is not None:
            Path(argv[-1]).write_bytes(first_reads)
        return code

    monkeypatch.setattr(backup.time, "strftime", lambda *_args: "20261113_102030")
    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    return other


def test_two_backups_that_begin_in_one_second_are_two_backups(bench, monkeypatch):
    b = bench()
    other = another_backup_while_the_first_is_read(b, monkeypatch, first_reads=b"\x01" * MB)

    first, second = b.engine.backup_outcome(PORT), other[0]

    assert (first.ok, second.ok) == (True, True) and first.name != second.name
    assert sorted(os.listdir(backup.folder())) == sorted(
        name + ending for name in (first.name, second.name) for ending in ("", ".meta"))
    for outcome, flash in ((first, b"\x01" * MB), (second, b"\x02" * MB)):
        path = os.path.join(backup.folder(), outcome.name)
        assert Path(path).read_bytes() == flash, "each holds the flash of its own board"
        assert outcome.sha256 == hashlib.sha256(flash).hexdigest() == backup._read_meta(path)[
            "sha256"]


@pytest.mark.parametrize("first_reads, code", [(None, 2), (b"\x01" * MB, 2), (b"\x01", 0)],
                         ids=["esptool failed", "esptool failed late", "a file cut short"])
def test_a_backup_that_failed_removes_its_own_file_and_no_other(bench, monkeypatch, first_reads,
                                                                code):
    b = bench()
    other = another_backup_while_the_first_is_read(b, monkeypatch, first_reads, code)

    failed, made = b.engine.backup_outcome(PORT), other[0]

    assert (failed.ok, made.ok) == (False, True)
    assert sorted(os.listdir(backup.folder())) == [made.name, made.name + ".meta"]
    assert Path(backup.folder(), made.name).read_bytes() == b"\x02" * MB
    assert backup._read_meta(os.path.join(backup.folder(), made.name))["sha256"] == made.sha256


def test_a_backup_that_raises_once_its_name_is_taken_leaves_nothing(bench, monkeypatch):
    b = bench()
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: 1 / 0)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, message=f"Backup failed. {ESCAPED_WORD}")
    assert os.listdir(backup.folder()) == [], "the empty file that held its name is gone too"


# -- a restore ------------------------------------------------------------------------------------

@pytest.mark.parametrize("says, verified", [(WROTE_5, True), (WROTE_4, True), (WROTE_5[:1], False),
                                            ([], False)],
                         ids=["5.3.0", "4.7.0", "no word on the hash", "no word at all"])
def test_a_backup_is_written_back_as_it_is(bench, says, verified):
    path = kept()
    b = bench(board=("esp32", 4), says=says)

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress, baud=460800)

    assert outcome == RestoreOutcome(True, wrote=True, verified=verified, chip="esp32")
    assert [argv[:-1] for argv in b.ran] == [[
        "--chip", "esp32", "--port", PORT, "--baud", "460800", "write_flash", "-z",
        "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep", "0x0"]], (
        "the file's own bytes: the size in its header is not set to another board's")
    assert_the_checked_private_copy_was_written(b, path)
    assert b.said == [(0, READING), *[(0, line) for line in says], (100, "Restore complete")], (
        "the lines of the reading and of the write, and no word of a guessed size")
    assert b.engine.status == FlashStatus.DONE
    assert b.busy_while_asked == [True] and b.status_while_asked == [FlashStatus.FLASHING]


@pytest.mark.parametrize("name", ["no-such.bin", "../kept.bin", "kept", "", "kept.bin.meta"])
def test_a_backup_the_store_does_not_have_is_not_restored(bench, name):
    kept()
    b = bench(board=None)

    outcome = b.engine.restore_outcome(PORT, name, b.progress)

    assert outcome == RestoreOutcome(False, wrote=False, message=(
        f"Nothing was written. There is no backup called {name}."))
    assert b.ran == [] and b.said == [(0, outcome.message)]


def test_a_backup_that_was_changed_since_it_was_taken_is_not_restored(bench):
    path = kept()
    Path(path).write_bytes(b"\x5a" * (MB - 1) + b"\x00")
    b = bench(board=None)

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, message=(
        "Nothing was written. kept.bin no longer matches the SHA-256 that was recorded when it "
        "was taken, so it is not the backup it was. Take a new one."))
    assert b.ran == []


@pytest.mark.parametrize("record", ["", "chip=esp32\n", "sha256=@SHA@\n", "chip=\nsha256=@SHA@\n"],
                         ids=["no record", "no hash", "no chip", "a chip with no name"])
def test_a_backup_with_no_record_of_what_it_is_is_not_restored(bench, record):
    path = kept()
    sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if record:
        Path(path + ".meta").write_text(record.replace("@SHA@", sha), encoding="utf-8")
    else:
        os.remove(path + ".meta")
    b = bench(board=None)

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, message=(
        "Nothing was written. kept.bin has no record of the chip it was taken from and of its "
        "SHA-256, so it cannot be held against the board."))
    assert b.ran == []


def test_a_backup_with_nothing_in_it_is_not_restored(bench):
    kept(content=b"")
    b = bench(board=None)

    outcome = b.engine.restore_outcome(PORT, "kept.bin")

    assert outcome.message == ("Nothing was written. kept.bin is empty or cannot be read, so "
                               "there is nothing in it to write.")
    assert (outcome.ok, outcome.wrote, b.ran) == (False, False, [])


@pytest.mark.parametrize("why", REASONS)
def test_a_backup_is_not_written_to_a_board_that_cannot_be_read(bench, why):
    kept()
    b = bench(board=(None, None, why, "its own word"))

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, message=b.said[-1][1], not_read=why)
    assert outcome.message.startswith("Nothing was written. ") and b.ran == []
    assert ("BOOT" in outcome.message) is (why == flash_core.NO_ANSWER)
    assert "press Flash" not in outcome.message, "a restore is not started with that button"


def test_a_backup_of_another_chip_is_not_written_to_this_board(bench):
    kept(chip="esp32s3")
    b = bench(board=("esp32", 4))

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, chip="esp32", message=(
        f"Nothing was written. kept.bin was taken from an ESP32-S3, and the board on {PORT} is "
        "an ESP32."))
    assert b.ran == [] and b.engine.status == FlashStatus.ERROR


@pytest.mark.parametrize("flash_mb, written", [(1, True), (2, True), (None, True)])
def test_a_backup_that_fits_the_board_is_written(bench, flash_mb, written):
    """One that is as large as the flash fits. Where the board did not say how large its flash
    is, esptool is left to judge: it refuses a file that does not fit before it writes."""
    kept()
    b = bench(board=("esp32", flash_mb), says=WROTE_5)

    assert b.engine.restore_outcome(PORT, "kept.bin").wrote is written


def test_a_backup_larger_than_the_boards_flash_is_not_written(bench):
    kept(content=b"\x5a" * (MB + 1))
    b = bench(board=("esp32", 1))

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, chip="esp32", message=(
        f"Nothing was written. kept.bin holds {MB + 1} bytes, and the board has 1MB of flash, "
        f"which is {MB}."))
    assert b.ran == []


def test_a_restore_that_esptool_could_not_do_says_what_esptool_said(bench):
    kept()
    b = bench(says=NO_ANSWER, code=2)

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, wrote=True, chip="esp32", message=(
        "Restore failed. esptool said: Failed to connect to ESP32: No serial data received."))
    assert b.said[-1] == (0, outcome.message) and b.engine.status == FlashStatus.ERROR


def test_a_restore_that_failed_is_not_verified_whatever_was_printed(bench):
    kept()

    outcome = bench(says=WROTE_5, code=2).engine.restore_outcome(PORT, "kept.bin")

    assert (outcome.ok, outcome.wrote, outcome.verified) == (False, True, False)


def test_a_backup_taken_with_a_guessed_size_says_so_before_it_is_written(bench):
    kept(size_detected=False)
    b = bench(says=WROTE_5)

    assert b.engine.restore_outcome(PORT, "kept.bin", b.progress).ok is True

    assert (0, "[restore] this backup was taken with a guessed flash size of 4 MB. If the board "
               "has more, only its first 4 MB are written back.") in b.said


def test_a_restore_on_a_busy_port_does_not_start(bench):
    kept()
    b = bench(board=None)

    with b.engine._port_guard(PORT):
        outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, busy=True, message=(
        f"Port {PORT} is busy with another flash/backup/erase. Nothing was written."))
    assert b.ran == [] and b.said == [(0, outcome.message)]


def test_a_restore_that_raises_does_not_say_that_nothing_was_written(bench, monkeypatch):
    kept()
    b = bench()
    monkeypatch.setattr(flash_core, "WrittenRegions", lambda: 1 / 0)

    outcome = b.engine.restore_outcome(PORT, "kept.bin", b.progress)

    assert outcome == RestoreOutcome(False, wrote=None, message=f"Restore failed. {ESCAPED_WORD}")


# -- an erase -------------------------------------------------------------------------------------

@pytest.mark.parametrize("says", [ERASED_5, ERASED_4], ids=["5.3.0", "4.7.0"])
def test_an_erase_reads_the_board_and_erases_it(bench, says):
    b = bench(board=("esp32c3", 4), says=says)

    outcome = b.engine.erase_outcome(PORT, b.progress)

    assert outcome == EraseOutcome(True, started=True, chip="esp32c3")
    assert b.ran == [["--chip", "esp32c3", "--port", PORT, "erase_flash"]]
    assert b.said == [(0, READING), *[(0, line) for line in says], (100, "Erase complete")]
    assert b.engine.status == FlashStatus.DONE
    assert b.busy_while_asked == [True] and b.status_while_asked == [FlashStatus.FLASHING]


@pytest.mark.parametrize("why", REASONS)
def test_a_board_that_cannot_be_read_is_not_erased(bench, why):
    b = bench(board=(None, None, why, "its own word"))

    outcome = b.engine.erase_outcome(PORT, b.progress)

    assert outcome == EraseOutcome(False, message=b.said[-1][1], started=False, not_read=why)
    assert outcome.message.startswith("Nothing was erased. ") and b.ran == []
    assert b.engine.erase(PORT) is False


def test_an_erase_that_esptool_refuses_says_what_esptool_said(bench):
    """esptool does not erase a chip with secure boot or flash encryption on, unless forced."""
    b = bench(says=SECURED, code=2)

    outcome = b.engine.erase_outcome(PORT, b.progress)

    assert outcome == EraseOutcome(False, started=True, chip="esp32", message=(
        "Erase failed. esptool said: " + SECURED[0][len("A fatal error occurred: "):]))
    assert b.said[-1] == (0, outcome.message) and b.engine.status == FlashStatus.ERROR


def test_an_erase_that_failed_with_no_word_says_that_it_failed(bench):
    b = bench(code=1)

    assert b.engine.erase_outcome(PORT, b.progress).message == "Erase failed."
    assert b.said[-1] == (0, "Erase failed.")


def test_an_erase_of_a_chip_that_is_given_does_not_ask_the_board(bench):
    b = bench(board=None, says=ERASED_5)

    assert b.engine.erase_outcome(PORT, chip="esp32c6") == EraseOutcome(
        True, started=True, chip="esp32c6")
    assert b.engine.erase(PORT, chip="esp32c6") is True
    assert b.ran == [["--chip", "esp32c6", "--port", PORT, "erase_flash"]] * 2


@pytest.mark.parametrize("chip", ["", None, "auto"])
def test_an_erase_with_no_chip_to_go_by_reads_the_board(bench, chip):
    b = bench(board=("esp32c3", 4), says=ERASED_5)

    assert b.engine.erase_outcome(PORT, chip=chip).chip == "esp32c3" and b.asked == [PORT]


def test_an_erase_on_a_busy_port_does_not_start(bench):
    b = bench(board=None)

    with b.engine._port_guard(PORT):
        outcome = b.engine.erase_outcome(PORT, b.progress)

    assert outcome == EraseOutcome(False, busy=True, message=(
        f"Port {PORT} is busy with another flash/backup/erase — erase aborted."))
    assert b.ran == [] and b.said == [(0, outcome.message)]


def test_an_erase_that_raises_does_not_say_whether_it_was_started(bench, monkeypatch):
    b = bench()
    monkeypatch.setattr(flash_core, "erase", lambda port, chip, on_line: 1 / 0)

    assert b.engine.erase_outcome(PORT) == EraseOutcome(
        False, started=None, message=f"Erase failed. {ESCAPED_WORD}")


# -- esptool's own word ---------------------------------------------------------------------------

@pytest.mark.parametrize("lines, said", [
    (["A fatal error occurred: Verify failed."], "Verify failed."),
    (["\x1b[1A\x1b[2KA fatal error occurred: later", "A fatal error occurred: second"], "later"),
    (["  A fatal error occurred: with blanks  "], "with blanks"),
    (["Hash of data verified.", None, ""], ""), ([], ""),
    (["[note] esptool printed: A fatal error occurred: quoted, and not its own line"], ""),
])
def test_what_esptool_said_went_wrong(lines, said):
    assert flash_core.fatal_said(lines) == said


# -- a restore, whatever the computer has set for esptool -----------------------------------------

def test_a_restore_keeps_all_three_settings_whatever_the_computer_has_for_them(bench, monkeypatch):
    """esptool takes the flash mode from ESPTOOL_FM and the frequency from ESPTOOL_FF when it
    is not told them, and it changes the header of the image at the bootloader's place unless
    all three settings are ``keep``. A backup of a board with its bootloader at 0x0 has one
    there."""
    monkeypatch.setenv("ESPTOOL_FM", "dio")
    monkeypatch.setenv("ESPTOOL_FF", "80m")
    path = kept()
    b = bench(board=("esp32", 4), says=WROTE_5)

    assert b.engine.restore_outcome(PORT, "kept.bin", b.progress).ok is True
    assert [argv[:-1] for argv in b.ran] == [[
        "--chip", "esp32", "--port", PORT, "--baud", "921600", "write_flash", "-z",
        "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep", "0x0"]]
    assert_the_checked_private_copy_was_written(b, path)


# -- a backup's name while its flash is read ------------------------------------------------------

def test_a_backup_that_is_being_read_cannot_be_deleted_and_its_name_stays_its_own(
        bench, monkeypatch):
    """While the flash is read a page can ask to delete the backup by the name it will have,
    and a backup of a board on another port can begin in the same second with the same label.
    The first then fails, and its clean-up removes what is its own and nothing of the other."""
    b, other, deleted = bench(), [], []

    def run_stream(argv, _on_line, *, result=False):
        if other:
            Path(argv[-1]).write_bytes(b"\x02" * MB)
            return 0
        other.append(None)
        deleted.append(backup.delete(os.path.basename(argv[-1])))
        other[0] = b.engine.backup_outcome(OTHER_PORT)
        return 2

    monkeypatch.setattr(backup.time, "strftime", lambda *_args: "20261113_102030")
    monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    failed = b.engine.backup_outcome(PORT)
    made = other[0]

    assert deleted == [False], "there is no backup of that name yet"
    assert (failed.ok, made.ok) == (False, True)
    assert sorted(os.listdir(backup.folder())) == [made.name, made.name + ".meta"]
    assert Path(backup.folder(), made.name).read_bytes() == b"\x02" * MB


def test_a_clean_up_the_system_refuses_does_not_hide_why_the_backup_failed(bench, monkeypatch):
    """Windows does not let go of a file that a program, a scanner of files among them, has
    open."""
    b = bench(reads=b"\x00" * 1000, says=NO_ANSWER, code=2)

    def held(path):
        raise PermissionError(13, "Access is denied", path)

    with monkeypatch.context() as refusing:
        refusing.setattr(backup.os, "remove", held)
        outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        "Backup failed. esptool said: Failed to connect to ESP32: No serial data received."))
    assert b.said[-1] == (0, outcome.message) and b.engine.status == FlashStatus.ERROR


# -- what the system refuses, in its own words ----------------------------------------------------

#: A path of the computer, as the system gives it with its reason.
A_PATH = "C:\\Users\\someone\\.cyber-controller\\backups\\esp32_20261113_102030.bin"


def test_a_record_the_system_refuses_is_said_in_its_words_and_without_the_path(
        bench, monkeypatch):
    """Every page that follows the work is sent these words, also one on the network."""
    b = bench(reads=b"\x00" * MB)

    def refused(path, **_what):
        raise PermissionError(13, "Permission denied", A_PATH + ".meta")

    monkeypatch.setattr(backup, "write_meta", refused)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        "Backup failed. The record of the backup could not be written, so the backup was "
        "removed. The system said: Permission denied."))
    assert os.listdir(backup.folder()) == [] and b.said[-1] == (0, outcome.message)


def test_a_store_the_system_refuses_is_said_in_its_words_and_the_flash_is_not_read(
        bench, monkeypatch):
    b = bench(reads=b"\x00" * MB)

    def refused(path, how):
        raise PermissionError(13, "Access is denied", path)

    monkeypatch.setattr(backup.kept_files, "open", refused, raising=False)

    outcome = b.engine.backup_outcome(PORT, b.progress)

    assert outcome == BackupOutcome(False, chip="esp32", message=(
        "No backup was made. The store of backups could not be written to, so the board's "
        "flash was not read. The system said: Access is denied."))
    assert b.ran == [] and os.listdir(backup.folder()) == []
    assert b.said[-1] == (0, outcome.message) and b.engine.status == FlashStatus.ERROR
