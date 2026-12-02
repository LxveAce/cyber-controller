"""The engine writes a firmware file of the store to a board (``FlashEngine.flash_file_outcome``).

The board and esptool are stood in for. The lines the stand-in prints are esptool's own, from
the source of the installed 5.3.0 (``cmds.py``, ``write_flash`` and ``read_flash``, with the
progress of each as ``logger.py`` prints it into a pipe). Every file is made by the
test from the layout of an image, and the store is the one of the suite's throwaway home. No
esptool is started, no port is opened and no board is asked.
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import tempfile
from pathlib import Path

import conftest
import pytest

from src.core import firmware_files, flash_core
from src.core.flash_engine import FlashEngine, FlashOutcome, FlashStatus
from tests.esp_image_vectors import (
    MIB,
    PARTITIONS_4MB,
    VectorPartition,
    arduino_esp8266_bytes,
    binary_partition_table,
    esp8266_rom_image_bytes,
    esp_image_bytes,
    merged_image_bytes,
)

PORT = "PORT-OF-A-TEST"
READING = "Detecting chip type... ESP32"
NO_ANSWER = "A fatal error occurred: Failed to connect to ESP32: No serial data received."
#: What esptool prints of the read of a board's table, which arrives in one piece (``cmds.py``,
#: ``read_flash``, and ``logger.py``, ``progress_bar``).
TABLE_READ = f"Reading from 0x00008c00 [{'=' * 30}] 100.0% 3072/3072 bytes... "
FACTORY_ONLY = binary_partition_table(4 * MIB)
TWO_SLOTS = binary_partition_table(8 * MIB)
BEFORE_THE_FILES = ["--before", "default_reset", "--after", "hard_reset", "write_flash", "-z",
                    "--flash_size", "detect"]
#: A write at a place leaves an image's header as the file has it.
AS_IT_IS = ["write_flash", "-z", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size",
            "keep"]
NO_PLACE = ("Nothing was written. {} is no place in a flash. A place is a whole number that is a "
            "multiple of 0x1000, as in 0x10000.")


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(firmware_files.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


def kept(content: bytes, name: str = "mine.bin") -> str:
    """Put a file into the store and give its path."""
    return firmware_files.path_of(firmware_files.take(name, len(content), io.BytesIO(content).read))


def app(number: int = 0, more: int = 0) -> bytes:
    return esp_image_bytes(kind="app", chip_id=number, flash_size_code=2) + b"\x00" * more


def whole(chip: str = "esp32s3", flash: int = 4 * MIB) -> bytes:
    return merged_image_bytes(chip=chip, flash_size_bytes=flash)[0]


class Bench:
    """A board and an esptool that are stood in for, and what was asked of each.

    *while_the_board_is_read* and *while_the_table_is_read* are done in the seconds those two
    take, as a second page of the person's could do them. *found_mb* is the size of the flash
    that esptool finds during the write, for a board that gave none when it was asked.
    """

    def __init__(self, monkeypatch, board, table=FACTORY_ONLY, code=0, table_code=0, verified=True,
                 while_the_board_is_read=None, while_the_table_is_read=None, found_mb=None):
        self.engine, self.asked, self.ran, self.said, self.written = FlashEngine(), [], [], [], {}
        self.busy_while_asked, self.status_while_asked = [], []
        #: The file esptool was handed to write: the engine's own copy of the kept file.
        self.copy = ""

        def read_board(port, on_line):
            self.asked.append(port)
            self.busy_while_asked.append(self.engine.is_port_busy(port))
            self.status_while_asked.append(self.engine.status)
            if board is None:
                pytest.fail("the board was asked, and it was not to be")
            if while_the_board_is_read:
                while_the_board_is_read()
            on_line(READING)
            return flash_core.Board(*board)

        def run_stream(argv, on_line, *, result=False):
            words = list(argv[3:])
            self.ran.append(words)
            if "read_flash" in words:
                if while_the_table_is_read:
                    while_the_table_is_read()
                if table is not None:
                    Path(words[-1]).write_bytes(table)
                if table is not None and table_code == 0:
                    on_line(TABLE_READ)
                    on_line(f"Read 3072 bytes from 0x00008000 in 0.1 seconds (245.8 kbit/s) to "
                            f"'{words[-1]}'.")
                return table_code
            files = words[words.index("--flash_size") + 2:]
            self.copy = files[-1]
            if found_mb:
                on_line("Configuring flash size...")
                on_line(f"Auto-detected flash size: {found_mb}MB")
            for place, path in zip(files[::2], files[1::2]):
                self.written[place] = Path(path).read_bytes()
                size, at = len(self.written[place]), int(place, 16)
                if code == 0:
                    on_line(f"Writing at {at:#010x} [{' ' * 30}]   0.0% 0/{size} bytes... ")
                    on_line(f"Writing at {at + size:#010x} [{'=' * 30}] 100.0% {size}/{size} "
                            "bytes... ")
                on_line(f"Wrote {size} bytes ({size // 2} compressed) at {at:#010x} "
                        "in 1.0 seconds (800.0 kbit/s).")
                if verified and code == 0:
                    on_line("Verifying written data...")
                    on_line("Hash of data verified.")
            if code != 0:
                on_line(NO_ANSWER)
            return code

        monkeypatch.setattr(flash_core, "read_board", read_board)
        monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    def progress(self, percent, message):
        self.said.append((percent, message))

    def flash(self, name="mine.bin", **how) -> FlashOutcome:
        return self.engine.flash_file_outcome(PORT, name, self.progress, **how)

    @property
    def lines(self) -> list:
        return [message for _percent, message in self.said]


@pytest.fixture
def bench(monkeypatch):
    def make(board=("esp32s3", 4), **how):
        return Bench(monkeypatch, board, **how)

    return make


def written(path: str, *before) -> list:
    """The words esptool is handed for a write of the file at *path* to an ESP32-S3."""
    return ["--chip", "esp32s3", "--port", PORT, "--baud", "921600", *BEFORE_THE_FILES, *before,
            path]


def written_as_it_is(path: str, at: str, chip: str = "esp32s3", baud: str = "921600") -> list:
    """The words esptool is handed for a write of the file at *path* at a place."""
    return ["--chip", chip, "--port", PORT, "--baud", baud, *AS_IT_IS, at, path]


# -- a whole image --------------------------------------------------------------------------------

def test_a_whole_image_goes_to_the_start_of_the_flash(bench):
    kept(whole("esp32s3"))
    b = bench(board=("esp32s3", 4))

    outcome = b.flash(baud=460800)

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.ran == [["--chip", "esp32s3", "--port", PORT, "--baud", "460800", *BEFORE_THE_FILES,
                      "0x0", b.copy]]
    assert b.written == {"0x0": whole("esp32s3")}
    assert b.said[0] == (0, READING) and b.said[-1] == (100, "Flash complete")
    assert b.engine.status == FlashStatus.DONE and b.busy_while_asked == [True]
    assert b.status_while_asked == [FlashStatus.FLASHING], "a flash, and not a backup"


def test_a_whole_image_that_was_not_verified_says_so(bench):
    kept(whole("esp32s3"))

    outcome = bench(verified=False).flash()

    assert (outcome.ok, outcome.wrote, outcome.verified) == (True, True, False)


def test_a_whole_image_for_another_chip_is_not_written(bench):
    kept(whole("esp32"))
    b = bench(board=("esp32s3", 4))

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. mine.bin was built for an ESP32, and the board on {PORT} is an "
        "ESP32-S3."))
    assert b.ran == [] and b.said[-1] == (0, outcome.message)
    assert b.engine.status == FlashStatus.ERROR


def test_a_whole_image_whose_partitions_end_past_the_boards_flash_is_not_written(bench):
    kept(whole("esp32s3", 4 * MIB))
    b = bench(board=("esp32s3", 2))

    outcome = b.flash()

    assert (outcome.ok, outcome.wrote, b.ran) == (False, False, [])
    assert outcome.message.startswith("Nothing was written. This build needs 4MB of flash and "
                                      "the board has 2MB")


def test_a_whole_image_whose_table_lists_its_bootloader_is_written_and_held_as_one(bench):
    """A table of ESP-IDF 5.5 or later can list the bootloader and itself, before 0x9000."""
    image = bytearray(whole("esp32s3", 4 * MIB))
    table = binary_partition_table(4 * MIB, entries=(
        VectorPartition("bootloader", 2, 0, 0x0, 0x8000),
        VectorPartition("partition_table", 3, 0, 0x8000, 0x1000), *PARTITIONS_4MB))
    image[0x8000:0x8000 + len(table)] = table
    kept(bytes(image))

    fits = bench(board=("esp32s3", 4))
    assert fits.flash() == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert fits.ran == [written(fits.copy, "0x0")]

    too_small = bench(board=("esp32s3", 2))
    assert too_small.flash().message.startswith(
        "Nothing was written. This build needs 4MB of flash and the board has 2MB")
    assert too_small.ran == []


def test_a_whole_file_with_an_oversized_special_record_starts_no_write(bench):
    image = bytearray(whole("esp32s3", 4 * MIB))
    table = binary_partition_table(4 * MIB, entries=(
        VectorPartition("partition_table", 3, 0, 0x8000, 0x1001), *PARTITIONS_4MB))
    image[0x8000:0x8000 + len(table)] = table
    kept(bytes(image))
    b = bench(board=("esp32s3", 4))

    outcome = b.flash()

    assert outcome.ok is False and outcome.wrote is False
    assert not any("write_flash" in words for words in b.ran)


@pytest.mark.parametrize("place", [None, "0x0", "0x1000"],
                         ids=["whole image", "hand placed at zero", "hand placed as bytes"])
def test_a_whole_file_with_an_invalid_primary_record_starts_no_write_at_any_place(bench, place):
    image = bytearray(whole("esp32s3", 4 * MIB))
    table = binary_partition_table(4 * MIB, entries=(
        VectorPartition("partition_table", 3, 0, 0x8000, 0x1001), *PARTITIONS_4MB))
    image[0x8000:0x8000 + len(table)] = table
    kept(bytes(image))
    b = bench(board=("esp32s3", 4))

    outcome = b.flash(place=place)

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        "Nothing was written. The image's partition table has an invalid primary bootloader "
        "or partition-table record."))
    assert not any("write_flash" in words for words in b.ran)


def test_a_hand_placed_invalid_table_with_a_16mb_layout_is_not_written_to_4mb(bench):
    image = bytearray(whole("esp32s3", 4 * MIB))
    table = binary_partition_table(4 * MIB, entries=(
        VectorPartition("partition_table", 3, 0, 0x8000, 0x1001),
        *PARTITIONS_4MB[:3],
        VectorPartition("storage", 1, 0x81, 0x2E0000, 0xD20000)))
    image[0x8000:0x8000 + len(table)] = table
    kept(bytes(image))
    b = bench(board=("esp32s3", 4))

    outcome = b.flash(place="0x0")

    assert outcome.wrote is False and outcome.ok is False
    assert not any("write_flash" in words for words in b.ran)


def test_a_hand_placed_invalid_table_is_named_before_an_unknown_board_size(bench):
    image = bytearray(whole("esp32s3", 4 * MIB))
    table = binary_partition_table(4 * MIB, entries=(
        VectorPartition("partition_table", 3, 0, 0x8000, 0x1001), *PARTITIONS_4MB))
    image[0x8000:0x8000 + len(table)] = table
    kept(bytes(image))
    b = bench(board=("esp32s3", None))

    outcome = b.flash(place="0x0")

    assert outcome.message == (
        "Nothing was written. The image's partition table has an invalid primary bootloader "
        "or partition-table record.")
    assert outcome.wrote is False and not any("write_flash" in words for words in b.ran)


def test_a_whole_image_for_a_classic_esp32_is_held_to_the_size_its_bootloader_declares(bench):
    """esptool does not set that size in a bootloader that lies 0x1000 into the file."""
    image = bytearray(whole("esp32", 4 * MIB))
    image[0x1000 + 3] = (4 << 4) | (image[0x1000 + 3] & 0x0F)
    kept(bytes(image))
    b = bench(board=("esp32", 4))

    outcome = b.flash()

    assert (outcome.wrote, b.ran) == (False, [])
    assert "needs 16MB of flash and the board has 4MB" in outcome.message


def test_a_file_that_is_longer_than_the_boards_flash_is_not_written(bench):
    kept(whole("esp32s3") + b"\xff" * (3 * MIB))
    b = bench(board=("esp32s3", 2), table=None)

    outcome = b.flash(place="0")

    size = len(whole("esp32s3")) + 3 * MIB
    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. mine.bin holds {size} bytes, and the board has 2MB of flash, "
        f"which is {2 * MIB}."))
    assert b.ran == []


def test_a_file_that_was_written_to_a_board_too_small_for_it_says_so(bench):
    """A board that gave no size when it was asked, and esptool finds one during the write.
    The bytes are on the board by then, and the answer has to say why it will not start."""
    kept(whole("esp32s3", 4 * MIB))
    b = bench(board=("esp32s3", None), found_mb=2)

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=True, chip="esp32s3", message=(
        "Flash failed: the firmware was written, but it needs 4MB of flash and this board has "
        "2MB, so it will not boot. Flash a build made for a 2MB board."))
    assert b.said[-1] == (0, outcome.message)


def test_a_whole_image_is_written_to_a_board_that_gave_no_size(bench):
    """Nothing holds the image against such a board: the app has no size to hold it against,
    and esptool 5 checks no file against a flash whose size it could not read."""
    kept(whole("esp32s3"))
    b = bench(board=("esp32s3", None))

    assert b.flash().ok is True and b.ran == [written(b.copy, "0x0")]


# -- an app ---------------------------------------------------------------------------------------

def test_an_app_goes_into_the_factory_partition_of_the_boards_own_table(bench):
    kept(app(9))
    b = bench(board=("esp32s3", 4), table=FACTORY_ONLY)

    outcome = b.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    table_read, write = b.ran
    assert table_read[:6] == ["--chip", "esp32s3", "--port", PORT, "read_flash", "0x8000"]
    assert table_read[6] == "0xc00" and len(table_read) == 8
    assert write == written(b.copy, "0x10000")
    assert ("[file] mine.bin is an app, and goes into the partition "
            "\"factory\" at 0x10000") in b.lines
    assert not os.path.exists(table_read[7]), "what was read of the board is not left lying"


def test_an_app_goes_into_the_first_slot_and_the_data_that_says_which_slot_is_emptied(bench):
    """A board that was last updated over the air starts its second slot. Written into the
    first with that data left as it was, the app would lie there and the old one would start."""
    kept(app(9))
    b = bench(board=("esp32s3", 8), table=TWO_SLOTS)

    outcome = b.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    write = b.ran[1]
    assert write[:-4] == written(b.copy)[:-1] and write[-4] == "0xf000"
    assert write[-2:] == ["0x20000", b.copy], "the app is the last thing in the one write"
    assert b.written == {"0xf000": b"\xff" * 0x2000, "0x20000": app(9)}
    assert not os.path.exists(write[-3]), "the emptied data is not left lying"
    assert "[file] mine.bin is an app, and goes into the partition \"ota_0\" at 0x20000" in b.lines


def test_an_app_is_flashed_for_a_caller_that_listens_to_nothing(bench):
    kept(app(9))
    b = bench(board=("esp32s3", 8), table=TWO_SLOTS)

    outcome = b.engine.flash_file_outcome(PORT, "mine.bin")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.said == []


def test_a_kept_file_keeps_its_bytes_whatever_it_is_called(bench):
    """The copy of the file and the data that empties the slot lie in one folder."""
    for name in ("which-slot-emptied.bin", "which-slot-emptied", "mine.bin"):
        kept(app(9), name)
    b = bench(board=("esp32s3", 8), table=TWO_SLOTS)

    for name in ("which-slot-emptied.bin", "which-slot-emptied_2.bin", "mine.bin"):
        b.written.clear()
        assert b.flash(name).ok is True, name
        assert b.written == {"0xf000": b"\xff" * 0x2000, "0x20000": app(9)}, name


def test_the_percent_of_an_apps_flash_is_the_percent_of_its_write(bench):
    """esptool counts the read of the board's table up to 100, and a page draws its bar from
    the percent of an event. Nothing has been written when that read ends."""
    kept(app(9))
    b = bench(board=("esp32s3", 8), table=TWO_SLOTS)

    assert b.flash().ok is True

    assert (0, TABLE_READ) in b.said, "what esptool printed of the read is sent on, with no percent"
    write_begins = b.lines.index(f"Writing at 0x0000f000 [{' ' * 30}]   0.0% 0/8192 bytes... ")
    assert {percent for percent, _line in b.said[:write_begins]} == {0}
    assert [percent for percent, line in b.said if line.startswith("Writing at")] == [
        0, 100, 0, 100], "the write's own percent, for each of its two files"


def test_an_app_for_another_chip_is_not_written_and_the_board_is_asked_for_nothing_more(bench):
    kept(app(0))
    b = bench(board=("esp32c3", 4))

    outcome = b.flash()

    assert outcome.message == (f"Nothing was written. mine.bin was built for an ESP32, and the "
                               f"board on {PORT} is an ESP32-C3.")
    assert b.ran == [], "the table is not read for a file that is refused"


def damaged(table: bytes, at: int) -> bytes:
    """*table* with one bit of the byte at *at* turned, and its MD5 record as it was."""
    return table[:at] + bytes([table[at] ^ 0x01]) + table[at + 1:]


def slots(*otadata) -> bytes:
    """A table with one slot for an app, and the data that says which slot is started as
    *otadata* gives its place and its size."""
    return binary_partition_table(4 * MIB, entries=(
        VectorPartition("otadata", 1, 0, *otadata),
        VectorPartition("ota_0", 0, 0x10, 0x10000, 0x100000)))


@pytest.mark.parametrize("table, why", [
    (b"\xff" * 0xC00, "there is no partition table on it"),
    (b"\x00" * 0xC00, "there is no partition table on it"),
    (binary_partition_table(4 * MIB, entries=(VectorPartition("nvs", 1, 2, 0x9000, 0x6000),)),
     "its partition table has no partition for an app"),
    (damaged(FACTORY_ONLY, 2 * 32 + 4),
     "its partition table does not match the checksum that stands after it"),
    (FACTORY_ONLY[:5 * 32] + b"\x00" * (0xC00 - 5 * 32), "its partition table has no end mark"),
    (TWO_SLOTS, "its partition table reaches 8388608 bytes into the flash, and the flash has "
                "4194304"),
    (binary_partition_table(4 * MIB, entries=(VectorPartition("factory", 0, 0, 0x8000, 0x10000),)),
     "the partition \"factory\" of its table is said to begin at 0x8000 and to hold 65536 bytes, "
     "and a partition begins at 0x9000 or later and holds something"),
    (slots(0xD000, 0), "the partition \"otadata\" of its table is said to begin at 0xd000 and to "
                       "hold 0 bytes, and a partition begins at 0x9000 or later and holds "
                       "something"),
    (slots(0xD000, 0xFFFFFFFF),
     "the partition \"otadata\" of its table, which says which slot is started, is said to hold "
     "4294967295 bytes, and it always holds 8192"),
], ids=["an erased board", "zeros", "a table with no app in it",
        "a table that does not match its own checksum", "a table with no end mark",
        "a table for a larger flash", "a place for the app inside the table's own sector",
        "slot data of no bytes", "slot data as long as a number of 32 bits goes"])
def test_an_app_is_not_written_by_a_table_the_board_would_not_start_from(bench, table, why):
    """The board would not start the app from such a table, so the answer must not be "Flash
    complete". And no number of the board's becomes a length in memory before the table is
    held against all of this: the data for the slot is 0x2000 bytes of 0xFF, or nothing."""
    kept(app(9))
    b = bench(table=table)

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. An app alone would not start on the board on {PORT}: {why}. "
        "Flash a whole image to it first."))
    assert len(b.ran) == 1 and "read_flash" in b.ran[0]


def test_a_table_is_held_against_no_flash_on_a_board_that_did_not_say_how_large_its_is(bench):
    kept(app(9))
    b = bench(board=("esp32s3", None), table=TWO_SLOTS)

    assert b.flash().ok is True and "0x20000" in b.written


@pytest.mark.parametrize("how", [{"table_code": 2}, {"table": None}],
                         ids=["esptool failed and left a file", "esptool left no file"])
def test_an_app_is_not_written_when_the_boards_table_cannot_be_read(bench, how):
    kept(app(9))
    b = bench(**how)

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. The partition table of the board on {PORT} could not be read, "
        "and an app goes to the place that table gives."))
    assert len(b.ran) == 1


def test_an_app_that_does_not_fit_its_partition_is_not_written(bench):
    small = binary_partition_table(4 * MIB, entries=(
        VectorPartition("factory", 0, 0, 0x10000, 0x1000),))
    kept(app(9, more=0x1000))
    b = bench(table=small)

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. mine.bin holds {len(app(9)) + 0x1000} bytes, and the partition "
            "\"factory\" of the board holds 4096."))
    assert len(b.ran) == 1


def test_an_app_one_byte_larger_than_its_partition_is_not_written(bench):
    size = len(app(9)) + 0x1000
    one_short = binary_partition_table(4 * MIB, entries=(
        VectorPartition("factory", 0, 0, 0x10000, size - 1),))
    kept(app(9, more=0x1000))
    b = bench(table=one_short)

    assert b.flash().message == (f"Nothing was written. mine.bin holds {size} bytes, and the "
                                 f"partition \"factory\" of the board holds {size - 1}.")
    assert len(b.ran) == 1


def test_an_app_that_fills_its_partition_is_written(bench):
    size = len(app(9)) + 0x1000
    exact = binary_partition_table(4 * MIB, entries=(
        VectorPartition("factory", 0, 0, 0x10000, size),))
    kept(app(9, more=0x1000))

    assert bench(table=exact).flash().wrote is True


def test_an_app_for_a_chip_this_app_does_not_know_is_not_written(bench):
    kept(app(77))
    b = bench()

    outcome = b.flash()

    assert outcome.message == (
        "Nothing was written. mine.bin is not known for what it is: an app for a chip with the "
        "number 77, which this app does not know. It can be written as it is, at a place you "
        "name.")
    assert b.ran == []


# -- what is not known for what it is -------------------------------------------------------------

@pytest.mark.parametrize("content, found", [
    (b"\x00" * 4096, "no image of the ESP32 family at its start, and no partition table"),
    (FACTORY_ONLY, "a partition table by itself"),
    (esp_image_bytes(kind="bootloader", chip_id=9, flash_size_code=2),
     "an image with no app in it and no partition table after it: a bootloader alone, or an "
     "image that was not made with ESP-IDF"),
], ids=["noise", "a partition table", "a bootloader alone"])
def test_a_file_that_is_not_known_for_what_it_is_is_not_written(bench, content, found):
    kept(content)
    b = bench()

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. mine.bin is not known for what it is: {found}. It can be written "
        "as it is, at a place you name."))
    assert b.ran == []


@pytest.mark.parametrize("place, at", [
    ("0x8000", "0x8000"), ("32768", "0x8000"), ("0", "0x0"), ("0X10000", "0x10000"),
    (" 0x1000 ", "0x1000"), (0x9000, "0x9000"), (0, "0x0"), ("0x3ff000", "0x3ff000")])
def test_with_a_place_a_file_is_written_as_it_is_where_the_place_says(bench, place, at):
    """With ``keep``: told to detect the flash size, esptool sets it in the header of an image
    that is written at the chip's bootloader place, and the file's bytes would not be the
    board's."""
    kept(FACTORY_ONLY)
    b = bench(table=None)

    outcome = b.flash(place=place)

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.ran == [written_as_it_is(b.copy, at)], "one write, and the table is not read"
    assert b.written == {at: FACTORY_ONLY}
    assert f"[file] mine.bin is written as it is, from {at} on" in b.lines


def test_with_a_place_an_app_is_written_there_and_not_where_the_table_says(bench):
    kept(app(9))
    b = bench(table=TWO_SLOTS)

    assert b.flash(place="0x110000", baud=115200).ok is True
    assert b.ran == [written_as_it_is(b.copy, "0x110000", baud="115200")]


@pytest.mark.parametrize("place", ["", "   ", None])
def test_what_names_no_place_leaves_the_file_to_go_where_it_belongs(bench, place):
    kept(whole("esp32s3"))
    b = bench()

    assert b.flash(place=place).ok is True and b.ran == [written(b.copy, "0x0")]


def test_with_a_place_nothing_is_written_to_a_board_that_did_not_say_how_large_its_flash_is(
        bench):
    """esptool 5 holds no file against a flash whose size it could not read, so nobody would
    know whether the write ends inside the flash."""
    kept(FACTORY_ONLY)
    b = bench(board=("esp32s3", None))

    outcome = b.flash(place="0x10000")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. The board on {PORT} did not say how large its flash is, so "
        "nothing can tell whether mine.bin would end inside it from 0x10000 on."))
    assert b.ran == [] and b.said[-1] == (0, outcome.message)


def test_a_file_for_another_chip_is_not_written_at_a_place_either(bench):
    kept(app(0))
    b = bench(board=("esp32s3", 4))

    assert b.flash(place="0x10000").message.startswith(
        "Nothing was written. mine.bin was built for an ESP32, and the board")
    assert b.ran == []


@pytest.mark.parametrize("place", [
    "up", "0x", "-1", "-0x10", "-4096", "1.5", "0x1g", "ten", "4096.0", "0x1000 0x2000",
    -4096, -1, 1.5, 4096.0, True, False, ["0x1000"], {"at": 4096}, ("0x1000",)],
    ids=repr)
def test_what_is_no_place_in_a_flash_is_refused_and_the_board_is_not_asked(bench, place):
    kept(app(9))
    b = bench(board=None)

    outcome = b.flash(place=place)

    assert outcome == FlashOutcome(False, wrote=False, message=NO_PLACE.format(place))
    assert b.ran == []


@pytest.mark.parametrize("place", ["1", "0x1001", "0xfff", "4095", "0x10800", 1, 0x10001, 2048])
def test_a_place_inside_a_sector_is_no_place(bench, place):
    """esptool erases whole sectors of 0x1000 bytes. A write that begins inside one erases
    what lies before it in that sector, which nobody named."""
    kept(app(9))
    b = bench(board=None)

    assert b.flash(place=place).message == NO_PLACE.format(place)
    assert b.ran == []


def test_a_file_that_would_end_past_the_flash_from_its_place_is_not_written(bench):
    kept(b"\x00" * 4097)
    b = bench(board=("esp32s3", 4))

    outcome = b.flash(place=hex(4 * MIB - 4096))

    assert outcome.message == ("Nothing was written. mine.bin holds 4097 bytes from 0x3ff000 on, "
                               f"and the board has 4MB of flash, which is {4 * MIB}.")
    assert b.ran == []


def test_a_file_that_ends_with_the_flash_from_its_place_is_written(bench):
    kept(b"\x00" * 4096)

    assert bench(board=("esp32s3", 4)).flash(place=hex(4 * MIB - 4096)).ok is True


# -- what was checked is what is written ----------------------------------------------------------

def test_esptool_is_handed_a_copy_that_only_this_flash_has(bench):
    path = kept(whole("esp32s3"))
    b = bench()

    assert b.flash().ok is True
    assert Path(b.copy).name == "mine.bin", "under the name the person knows the file by"
    assert Path(b.copy).parent != Path(path).parent, "and not in the store"
    assert b.written == {"0x0": whole("esp32s3")}
    assert not Path(b.copy).parent.exists(), "nothing of it is left lying"
    assert Path(path).read_bytes() == whole("esp32s3"), "and the kept file is as it was"


def test_a_file_that_is_deleted_while_the_board_is_read_is_written_as_it_was_checked(bench):
    """The board takes seconds to answer, and the store deletes a file whenever it is asked."""
    kept(whole("esp32s3"))
    b = bench(while_the_board_is_read=lambda: firmware_files.delete("mine.bin"))

    outcome = b.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.written == {"0x0": whole("esp32s3")}
    assert firmware_files.path_of("mine.bin") is None, "the delete was not kept from happening"


def test_a_file_that_is_replaced_while_the_boards_table_is_read_is_not_what_is_written(bench):
    """A script that builds and flashes in a loop deletes the file and brings the next one
    under the same name. The second must not be written with the first one's answers: here it
    would not fit the partition the first was held against."""
    first, second = app(9), app(9, more=0x300000)
    kept(first)

    def replace():
        assert firmware_files.delete("mine.bin")
        kept(second)

    b = bench(table=FACTORY_ONLY, while_the_table_is_read=replace)

    outcome = b.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.written == {"0x10000": first}
    assert Path(firmware_files.path_of("mine.bin")).read_bytes() == second


def test_a_file_that_is_gone_when_it_is_copied_is_said_not_to_be_there(bench, monkeypatch):
    path = kept(app(9))
    b = bench(board=None)

    def found_and_then_gone(_name):
        os.remove(path)
        return path

    monkeypatch.setattr(firmware_files, "path_of", found_and_then_gone)

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, message=(
        "Nothing was written. There is no firmware file called mine.bin."))
    assert b.ran == [] and b.said == [(0, outcome.message)]


# -- a file in Intel HEX form ---------------------------------------------------------------------

@pytest.mark.parametrize("how", [{}, {"place": "0x110000"}], ids=["with no place", "at a place"])
def test_a_file_in_intel_hex_form_is_not_written_with_or_without_a_place(bench, how):
    """esptool turns such a file into binary pieces and writes each where the file's own
    records say. The place it was handed is dropped, so "as it is, from 0x110000 on" would be
    a write over the bootloader and the partition table."""
    kept(b":020000040000FA\n:04100000DEADBEEFB4\n:048000000102030472\n:00000001FF\n")
    b = bench()

    outcome = b.flash(**how)

    assert outcome == FlashOutcome(False, wrote=False, message=(
        "Nothing was written. mine.bin is in Intel HEX form. Such a file carries the addresses "
        "its bytes go to, and it would be written by those and not where the app or you say. "
        "Turn it into a binary file first, and flash that."))
    assert b.ran == [] and b.said == [(0, outcome.message)], "esptool is not started"
    assert b.asked == [], "and the board is not asked for a file that is never written"


# -- an ESP8266 -----------------------------------------------------------------------------------

#: An image a bootloader of an ESP8266 loads, in esptool's second layout: it begins with 0xEA.
BEHIND_A_BOOTLOADER = (b"\xea\x04\x02\x40" + bytes(4) + bytes(4) + (0x20).to_bytes(4, "little")
                       + b"\x5a" * 0x20 + esp8266_rom_image_bytes((0x40100000, b"code" * 64)))
#: One in esptool's third layout: it begins with 0xE9, and its first segment is mapped from flash.
MAPPED_FROM_FLASH = esp8266_rom_image_bytes((0x40210010, b"\x5a" * 0x100),
                                            (0x3FFE8000, b"data" * 8)) + bytes(32)


def test_the_image_the_rom_of_an_esp8266_loads_goes_to_the_start_of_its_flash(bench):
    kept(arduino_esp8266_bytes())
    b = bench(board=("esp8266", 4))

    outcome = b.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp8266")
    assert b.ran == [["--chip", "esp8266", "--port", PORT, "--baud", "921600", *BEFORE_THE_FILES,
                      "0x0", b.copy]]


@pytest.mark.parametrize("content, found", [
    (BEHIND_A_BOOTLOADER, "a first byte of 0xEA, which begins an image that a bootloader of an "
                          "ESP8266 loads and the chip itself does not"),
    (MAPPED_FROM_FLASH, "no image of the ESP32 family at its start, and no partition table"),
    (b"\xe9", "no image of the ESP32 family at its start, and no partition table"),
    (b"\xe9\x01\x02\x20" + b"\x00" * 2000,
     "an image with no app in it and no partition table after it: a bootloader alone, or an "
     "image that was not made with ESP-IDF"),
    (esp_image_bytes(kind="bootloader", chip_id=0, flash_size_code=2),
     "an image with no app in it and no partition table after it: a bootloader alone, or an "
     "image that was not made with ESP-IDF"),
    (app(77), "an app for a chip with the number 77, which this app does not know"),
    (b"\x00" * 2000, "no image of the ESP32 family at its start, and no partition table"),
], ids=["an image a bootloader loads, which begins 0xEA",
        "an image a bootloader loads, which begins 0xE9", "the first byte of an image alone",
        "a first byte and no image after it", "a bootloader of the ESP32 family",
        "an app for a chip that is not known", "noise"])
def test_only_the_image_its_rom_loads_goes_to_the_start_of_an_esp8266(bench, content, found):
    """A first byte is not enough. Written to the start of the flash, an image that a
    bootloader loads replaces that bootloader, and nothing the chip can start is left."""
    kept(content)
    b = bench(board=("esp8266", 4))

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp8266", message=(
        f"Nothing was written. mine.bin is not known for what it is: {found}. It can be written "
        "as it is, at a place you name."))
    assert b.ran == []


def test_an_image_a_bootloader_of_an_esp8266_loads_can_be_written_at_a_place(bench):
    kept(BEHIND_A_BOOTLOADER)
    b = bench(board=("esp8266", 4))

    assert b.flash(place="0x1000").ok is True
    assert b.ran == [written_as_it_is(b.copy, "0x1000", chip="esp8266")]


@pytest.mark.parametrize("place", ["0", "0x0", 0, " 0x0 "])
@pytest.mark.parametrize("flash_mb", [1, 4, None])
def test_the_image_the_rom_of_an_esp8266_loads_is_written_at_0x0_as_without_a_place(
        bench, place, flash_mb):
    """esptool sets the size in the header of such an image when it is told to detect the size,
    and keeps the file's own when it is not. A place of 0 does not change what the file is."""
    kept(arduino_esp8266_bytes())
    b = bench(board=("esp8266", flash_mb))

    outcome = b.flash(place=place)

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp8266")
    assert b.ran == [["--chip", "esp8266", "--port", PORT, "--baud", "921600", *BEFORE_THE_FILES,
                      "0x0", b.copy]]
    assert not [line for line in b.lines if "written as it is" in line]


@pytest.mark.parametrize("place", ["0x1000", "0x3000", "0x40000"])
def test_the_image_the_rom_of_an_esp8266_loads_is_bytes_at_any_other_place(bench, place):
    kept(arduino_esp8266_bytes())
    b = bench(board=("esp8266", 4))

    assert b.flash(place=place).ok is True
    assert b.ran == [written_as_it_is(b.copy, place, chip="esp8266")]


@pytest.mark.parametrize("content", [BEHIND_A_BOOTLOADER, MAPPED_FROM_FLASH, b"Z" * 4096],
                         ids=["an image a bootloader loads", "an image mapped from flash",
                              "bytes with nothing in them to say what they are"])
def test_a_file_that_is_not_the_image_the_rom_of_an_esp8266_loads_is_bytes_at_0x0(
        bench, content):
    """It keeps the file's header, as at any place, and is not taken for the image that goes to
    the start of the flash."""
    kept(content)
    b = bench(board=("esp8266", 4))

    outcome = b.flash(place="0x0")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp8266")
    assert b.ran == [written_as_it_is(b.copy, "0x0", chip="esp8266")]
    assert b.written == {"0x0": content}


def test_the_image_the_rom_of_an_esp8266_loads_is_held_to_its_size_at_0x0_as_without_a_place(
        bench):
    """Past the end of the board's flash, with a place as without one."""
    kept(arduino_esp8266_bytes().ljust(2 * MIB + 4096, b"\xff"))
    b = bench(board=("esp8266", 2))

    outcome = b.flash(place="0x0")

    assert outcome.wrote is False and b.ran == []
    assert outcome.message == bench(board=("esp8266", 2)).flash().message


def test_an_image_of_the_esp32_family_is_not_written_to_an_esp8266(bench):
    kept(app(0))
    b = bench(board=("esp8266", 4))

    assert b.flash().message == (f"Nothing was written. mine.bin was built for an ESP32, and the "
                                 f"board on {PORT} is an ESP8266.")
    assert b.ran == []


@pytest.mark.parametrize("how", [{}, {"place": "0x0"}], ids=["with no place", "at a place"])
def test_an_esp8266_image_is_not_written_to_a_board_of_the_esp32_family(bench, how):
    kept(arduino_esp8266_bytes())
    b = bench(board=("esp32", 4))

    assert b.flash(**how) == FlashOutcome(False, wrote=False, chip="esp32", message=(
        f"Nothing was written. mine.bin was built for an ESP8266, and the board on {PORT} is an "
        "ESP32."))
    assert b.ran == []


# -- what ends it before the board is asked, and the board itself ---------------------------------

@pytest.mark.parametrize("name", ["no-such.bin", "../mine.bin", "mine", "", "COM3.bin"])
def test_a_file_the_store_does_not_have_is_not_flashed(bench, name):
    kept(app(9))
    b = bench(board=None)

    outcome = b.flash(name)

    assert outcome == FlashOutcome(False, wrote=False, message=(
        f"Nothing was written. There is no firmware file called {name}."))
    assert b.ran == [] and b.said == [(0, outcome.message)]


def test_a_file_with_nothing_in_it_is_not_flashed(bench):
    Path(kept(app(9))).write_bytes(b"")
    b = bench(board=None)

    assert b.flash().message == ("Nothing was written. mine.bin is empty or cannot be read, so "
                                 "there is nothing in it to write.")


@pytest.mark.parametrize("why, words", [
    (flash_core.NO_ANSWER, "Nothing was written. The board did not answer, so its chip is not "
                           "known. Hold BOOT while you press Flash, and check the cable and the "
                           "port."),
    (flash_core.NO_PORT, f"Nothing was written. The port {PORT} could not be opened, so the "
                         "board was not asked. Another program may have it open, or the board "
                         "is no longer plugged in. The system said: its own word"),
    (flash_core.NO_TOOL, "Nothing was written. esptool could not be started, so the board was "
                         "not asked. It said: its own word"),
    (flash_core.UNKNOWN_CHIP, "Nothing was written. The board answered, and its chip is not one "
                              "this esptool knows. esptool said: its own word"),
    (flash_core.NOT_READ, "Nothing was written. esptool could not read the board. It said: its "
                          "own word"),
])
def test_nothing_is_written_to_a_board_that_cannot_be_read(bench, why, words):
    """Each reason in the words a flash has for it: holding BOOT helps a board that did not
    answer and no other."""
    kept(whole("esp32s3"))
    b = bench(board=(None, None, why, "its own word"))

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, message=words, not_read=why)
    assert b.said[-1] == (0, words) and b.ran == []


def test_a_write_that_esptool_could_not_do_is_a_flash_that_failed(bench):
    kept(whole("esp32s3"))
    b = bench(code=2)

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=True, verified=False, chip="esp32s3", message=(
        "Flash failed. esptool said: Failed to connect to ESP32: No serial data received."))
    assert b.said[-1] == (0, "Flash failed") and (0, NO_ANSWER) in b.said
    assert b.engine.status == FlashStatus.ERROR


def test_a_write_that_failed_with_no_word_says_that_it_failed(bench, monkeypatch):
    kept(whole("esp32s3"))
    b = bench(code=2)
    monkeypatch.setattr("tests.test_flash_own_file.NO_ANSWER", "esptool ended and said nothing")

    assert b.flash().message == "Flash failed."


def test_a_flash_on_a_busy_port_does_not_start(bench):
    kept(whole("esp32s3"))
    b = bench(board=None)

    with b.engine._port_guard(PORT):
        outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, busy=True, message=(
        f"Port {PORT} is busy with another flash/backup/erase. Nothing was written."))
    assert b.ran == [] and b.said == [(0, outcome.message)]


def test_a_flash_that_raises_does_not_say_that_nothing_was_written(bench, monkeypatch):
    kept(whole("esp32s3"))
    b = bench()
    monkeypatch.setattr(flash_core, "get_profile", lambda name: 1 / 0)

    outcome = b.flash()

    assert outcome == FlashOutcome(
        False, wrote=None, message=("Flash failed. The app cannot tell how far the work got. "
                                    "Check the diagnostic report for details."))
    assert b.engine.is_port_busy(PORT) is False, "the port is let go"


# -- what is left when the work is done -----------------------------------------------------------

@pytest.mark.parametrize("content, table", [(whole("esp32s3"), None), (app(9), FACTORY_ONLY)],
                         ids=["a whole image", "an app, after the board's table was read"])
def test_a_folder_of_the_flash_that_cannot_be_removed_does_not_change_its_answer(
        bench, monkeypatch, tmp_path, caplog, content, table):
    """A scanner can hold a file open just after esptool wrote it, and Windows does not remove
    a folder with such a file in it. The board was written and verified all the same."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    caplog.set_level(logging.WARNING, logger="src.core.flash_engine")
    kept(content)
    b = bench(board=("esp32s3", 4), table=table)

    def refused(path, *args, **kwargs):
        raise PermissionError(13, "The process cannot access the file because it is being used "
                                  "by another process", str(path))

    monkeypatch.setattr(shutil, "rmtree", refused)

    outcome = b.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.said[-1] == (100, "Flash complete")
    left = Path(b.copy).parent
    assert left.is_dir() and left.parent == tmp_path, "the folder is left where it was"
    assert any(str(left) in record.getMessage() for record in caplog.records), "and that is said"


@pytest.mark.parametrize("name", ["partition-table.bin", "the-boards-partition-table.bin"])
def test_the_boards_table_is_read_beside_the_copy_and_never_over_it(bench, name):
    kept(app(9), name)
    b = bench(board=("esp32s3", 4), table=FACTORY_ONLY)

    assert b.flash(name).ok is True
    assert b.written == {"0x10000": app(9)}
    assert Path(b.ran[0][-1]).parent == Path(b.copy).parent, "one folder for the whole flash"


def test_a_write_at_a_place_keeps_all_three_settings_whatever_the_computer_has_for_them(
        bench, monkeypatch):
    """esptool takes the flash mode from ESPTOOL_FM and the frequency from ESPTOOL_FF when it
    is not told them, and it changes the header of an image at the bootloader's place unless
    all three settings are ``keep``."""
    monkeypatch.setenv("ESPTOOL_FM", "dio")
    monkeypatch.setenv("ESPTOOL_FF", "80m")
    kept(whole("esp32s3"))
    b = bench(board=("esp32s3", 4))

    assert b.flash(place="0x0").ok is True
    assert b.ran == [["--chip", "esp32s3", "--port", PORT, "--baud", "921600", "write_flash", "-z",
                      "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep",
                      "0x0", b.copy]]


def declaring(mb_code: int, image: bytes) -> bytes:
    """*image*, a whole image for an ESP32-S3, with the size code *mb_code* in the header of its
    bootloader, which lies at its start."""
    return image[:3] + bytes([(mb_code << 4) | (image[3] & 0x0F)]) + image[4:]


@pytest.mark.parametrize("content, needs", [
    (declaring(4, whole("esp32s3", 4 * MIB)), 16), (whole("esp32s3", 8 * MIB), 8)],
    ids=["a header for 16MB", "a table for 8MB"])
@pytest.mark.parametrize("place", ["0x0", 0])
def test_a_whole_image_at_the_start_of_the_flash_is_held_against_the_board(bench, content, needs,
                                                                           place):
    """Written as it is, the header keeps the size the image was made for. A board with less
    stops with "Detected size(4096k) smaller than the size in the binary image header"."""
    kept(content)
    b = bench(board=("esp32s3", 4))

    outcome = b.flash(place=place)

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. This build needs {needs}MB of flash and the board has 4MB, so it "
        "would not boot. Choose a build made for a 4MB board."))
    assert b.ran == []


def test_a_whole_image_at_any_other_place_is_bytes_like_any_other_file(bench):
    kept(declaring(4, whole("esp32s3", 4 * MIB)))
    b = bench(board=("esp32s3", 4))

    assert b.flash(place="0x10000").ok is True
    assert b.ran == [written_as_it_is(b.copy, "0x10000")]


def test_a_whole_image_that_fits_the_board_is_written_at_the_start_as_it_is(bench):
    kept(declaring(2, whole("esp32s3", 4 * MIB)))
    b = bench(board=("esp32s3", 4))

    assert b.flash(place="0x0") == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert b.ran == [written_as_it_is(b.copy, "0x0")]


@pytest.mark.parametrize("entries, said", [
    ((VectorPartition("nvs", 1, 2, 0x9000, 0x7800),
      VectorPartition("factory", 0, 0, 0x10800, 0x100000)),
     "the partition \"factory\" of its table is said to begin at 0x10800"),
    ((VectorPartition("nvs", 1, 2, 0x9000, 0x4800),
      VectorPartition("otadata", 1, 0, 0xD800, 0x2000),
      VectorPartition("ota_0", 0, 0x10, 0x10000, 0x100000)),
     "the partition \"otadata\" of its table is said to begin at 0xd800"),
], ids=["the app's partition", "the slot data"])
def test_nothing_is_written_into_a_partition_that_begins_inside_a_sector(bench, entries, said):
    """esptool would erase the end of the partition before it, from the start of the sector,
    and say so only in a warning."""
    kept(app(9))
    b = bench(table=binary_partition_table(4 * MIB, entries=entries))

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. An app alone would not start on the board on {PORT}: {said}, "
        "inside a sector of 0x1000 bytes, and a write there would erase what lies before the "
        "partition in that sector. Flash a whole image to it first."))
    assert len(b.ran) == 1 and "read_flash" in b.ran[0]


def test_nothing_is_written_into_a_partition_whose_last_sector_holds_the_start_of_another(bench):
    """esptool erases whole sectors up to the end of what it writes, and the table has the next
    partition begin in the last of them."""
    kept(app(9))
    b = bench(table=binary_partition_table(4 * MIB, entries=(
        VectorPartition("factory", 0, 0, 0x10000, 0x10800),
        VectorPartition("storage", 1, 0x81, 0x20800, 0x1000))))

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. An app alone would not start on the board on {PORT}: the "
        "partition \"storage\" of its table is said to begin at 0x20800, inside the last sector of "
        "the partition \"factory\", and a write into \"factory\" would "
        "erase the start of \"storage\". Flash "
        "a whole image to it first."))
    assert len(b.ran) == 1 and "read_flash" in b.ran[0]


@pytest.mark.parametrize("record", [VectorPartition("bootloader", 2, 0, 0x400000, 0x400000),
                                    VectorPartition("partition_table", 3, 0, 0x400000, 0x400000)],
                         ids=["the bootloader", "the table itself"])
def test_a_whole_image_whose_table_lists_either_record_past_the_flash_is_not_written(bench,
                                                                                    record):
    """Only before 0x9000 do those two records say nothing of where the partitions end."""
    image = bytearray(whole("esp32s3", 4 * MIB))
    table = binary_partition_table(4 * MIB, entries=(*PARTITIONS_4MB, record))
    image[0x8000:0x8000 + len(table)] = table
    kept(bytes(image))
    b = bench(board=("esp32s3", 4))

    assert b.flash().message == ("Nothing was written. This build needs 8MB of flash and the board "
                                 "has 4MB, so it would not boot. Choose a build made for a 4MB "
                                 "board.")
    assert b.ran == []


# -- the words fit what happens -------------------------------------------------------------------

@pytest.mark.parametrize("content, found", [
    (b"\x00" * 4096, "no image of the ESP32 family at its start, and no partition table"),
    (app(77), "an app for a chip with the number 77, which this app does not know"),
], ids=["noise", "an app for a chip that is not known"])
def test_a_file_that_is_not_known_is_offered_no_place_where_a_place_would_be_refused(
        bench, content, found):
    """A board that did not say how large its flash is gets nothing at a place."""
    kept(content)
    b = bench(board=("esp32", None))

    outcome = b.flash()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", message=(
        f"Nothing was written. mine.bin is not known for what it is: {found}. It is not written "
        f"at a place either: the board on {PORT} did not say how large its flash is."))
    assert b.flash(place="0x10000").message.startswith(
        f"Nothing was written. The board on {PORT} did not say how large its flash is")
    assert b.ran == []


@pytest.mark.parametrize("content, place", [
    (b"\x00" * 8192, hex(4 * MIB - 4096)), (declaring(4, whole("esp32s3", 4 * MIB)), "0x0")],
    ids=["a file that would end past the flash", "a whole image for a larger flash"])
def test_a_file_at_a_place_that_is_refused_is_not_said_to_be_written(bench, content, place):
    kept(content)
    b = bench(board=("esp32s3", 4))

    outcome = b.flash(place=place)

    assert outcome.wrote is False and b.ran == [] and b.said[-1] == (0, outcome.message)
    assert [line for line in b.lines if "written as it is" in line] == []


def test_a_file_at_a_place_is_said_to_be_written_when_its_write_begins(bench):
    kept(FACTORY_ONLY)
    b = bench(table=None)

    assert b.flash(place="0x9000").ok is True
    begins = b.lines.index("[file] mine.bin is written as it is, from 0x9000 on")
    assert b.lines[begins + 1] == f"Writing at 0x00009000 [{' ' * 30}]   0.0% 0/3072 bytes... "


# -- what the second run of the mutations asked for -----------------------------------------------

def test_a_whole_image_for_a_classic_esp32_at_0x0_is_held_to_the_header_0x1000_into_it(bench):
    """Its bootloader lies 0x1000 into the image, with a place as without one."""
    kept(whole("esp32", 4 * MIB)[:0x1003] + bytes([(4 << 4) | 0x0F]) +
         whole("esp32", 4 * MIB)[0x1004:])
    b = bench(board=("esp32", 4))

    outcome = b.flash(place="0x0")

    assert (outcome.wrote, b.ran) == (False, [])
    assert "needs 16MB of flash and the board has 4MB" in outcome.message


def test_only_a_whole_image_at_0x0_is_held_against_the_board_and_any_other_file_is_bytes(bench):
    """An app there says 16MB in the place where a bootloader's header says the size."""
    kept(esp_image_bytes(kind="app", chip_id=9, flash_size_code=4))
    b = bench(board=("esp32s3", 4))

    assert b.flash(place="0x0").ok is True
    assert b.ran == [written_as_it_is(b.copy, "0x0")]
