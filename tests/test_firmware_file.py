"""What a firmware file is, read from its own bytes (``src/core/firmware_file.py``).

Every file here is made by the test, from the layout of an image: the builders of
``tests/esp_image_vectors.py`` write the header, the segments and the partition table byte by
byte and know nothing of the code they are held against. No firmware is downloaded, no tool is
started and no board is asked.
"""
from __future__ import annotations

import hashlib
import io
import struct
import tarfile
from pathlib import Path

import pytest

from src.core import firmware_file, flash_core
from src.core.firmware_file import APP, PARTITIONS, UNKNOWN, WHOLE, FirmwareFile
from tests.esp_image_vectors import (
    MIB,
    PARTITION_TABLE_OFFSET,
    PARTITIONS_4MB,
    VectorPartition,
    app_descriptor,
    arduino_esp8266_bytes,
    binary_partition_table,
    esp8266_rom_image_bytes,
    esp_image_bytes,
    merged_image_bytes,
)
from tests.tool_file_vectors import (
    UF2_MARKS,
    dfuse_file,
    tar_file,
    uf2_block,
    uf2_file,
    zip_file,
)

FAMILY = sorted(firmware_file.CHIP_BY_NUMBER.items())


def app(number: int, **said) -> bytes:
    return esp_image_bytes(kind="app", chip_id=number, flash_size_code=2,
                           first_segment=app_descriptor(**said) if said else None)


def whole(number: int, bootloader_at: int, table: bytes = binary_partition_table(4 * MIB)
          ) -> bytes:
    """A bootloader for the chip with *number* at *bootloader_at*, a partition table 0x8000 in,
    and an app after it."""
    bootloader = esp_image_bytes(kind="bootloader", chip_id=number, flash_size_code=2)
    image = bytearray(b"\xff" * 0x10000)
    image[bootloader_at:bootloader_at + len(bootloader)] = bootloader
    image[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + len(table)] = table
    return bytes(image) + app(number)


def read(file: bytes) -> FirmwareFile:
    return firmware_file.read(file[:firmware_file.HEAD])


def test_the_kinds_are_the_words_the_routes_and_a_page_go_by():
    """A kind goes out to a page as its word, in the list of the files and in the answer to
    a file that was handed over."""
    assert (WHOLE, APP, PARTITIONS, UNKNOWN) == (
        "whole image", "app", "partition table", "unknown")
    assert (firmware_file.ESP8266_IMAGE, firmware_file.INTEL_HEX) == (
        "esp8266 image", "intel hex")


# -- a whole image --------------------------------------------------------------------------------

@pytest.mark.parametrize("number, chip", FAMILY)
def test_a_whole_image_is_known_by_its_table_and_by_where_its_bootloader_lies(number, chip):
    at = int(flash_core._bootloader_offset(chip), 16)

    assert read(whole(number, at)) == FirmwareFile(WHOLE, chip)


@pytest.mark.parametrize("chip", ["esp32", "esp32s3"])
def test_a_whole_image_as_the_other_builders_make_it(chip):
    merged, _csv, _args = merged_image_bytes(chip=chip, flash_size_bytes=4 * MIB)

    assert read(merged) == FirmwareFile(WHOLE, chip)


@pytest.mark.parametrize("number, chip", FAMILY)
def test_a_bootloader_at_another_chips_place_makes_no_whole_image(number, chip):
    right = int(flash_core._bootloader_offset(chip), 16)
    wrong = next(at for at in (0x0, 0x1000, 0x2000) if at != right)

    answer = read(whole(number, wrong))

    assert answer.kind == UNKNOWN and "no bootloader where" in answer.found


@pytest.mark.parametrize("at", [0x0, 0x1000, 0x2000])
def test_a_whole_image_for_a_chip_this_app_does_not_know_names_no_chip(at):
    """Wherever its bootloader lies, also where a classic ESP32 has its."""
    answer = read(whole(77, at))

    assert (answer.kind, answer.chip) == (UNKNOWN, "")
    assert answer.found == ("a partition table, and no bootloader where the bootloader of any "
                            "chip this app knows lies")


def test_a_table_with_no_bootloader_before_it_is_not_known():
    image = bytearray(b"\xff" * 0x10000)
    table = binary_partition_table(4 * MIB)
    image[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + len(table)] = table

    assert read(bytes(image)).kind == UNKNOWN


#: Where the last partition of the 4 MB table of these vectors ends.
END_OF_THE_PARTITIONS = 0x3F0000


def listing(*before: VectorPartition) -> bytes:
    """A whole image for an ESP32-S3 whose table has *before* in front of its partitions."""
    return whole(9, 0, table=binary_partition_table(4 * MIB, entries=(*before, *PARTITIONS_4MB)))


def current_idf_table(bootloader_at: int) -> bytes:
    """ESP-IDF 5.5+ binary records: AA50, type, subtype, offset, size, name, flags.

    The two primary records list the bootloader and table themselves. The records are
    followed by the EBEB MD5 record and FF end mark, as gen_esp32part.py writes them.
    """
    def record(kind, subtype, offset, size, name):
        return struct.pack("<2sBBII16sI", b"\xaa\x50", kind, subtype, offset, size,
                           name.ljust(16, b"\x00"), 0)

    rows = (record(2, 0, bootloader_at, 0x8000 - bootloader_at, b"bootloader")
            + record(3, 0, 0x8000, 0x1000, b"partition_table")
            + record(0, 0, 0x10000, 0x100000, b"factory"))
    digest = hashlib.md5(rows, usedforsecurity=False).digest()
    checksum = b"\xeb\xeb" + b"\xff" * 14 + digest
    return (rows + checksum).ljust(0xC00, b"\xff")


@pytest.mark.parametrize("number,bootloader_at,chip", [
    (0, 0x1000, "esp32"), (9, 0, "esp32s3"),
])
def test_current_idf_primary_records_keep_a_whole_image_and_an_app_place(
        number, bootloader_at, chip):
    listed = current_idf_table(bootloader_at)
    image = whole(number, bootloader_at, listed)

    assert read(image) == FirmwareFile(WHOLE, chip)
    assert flash_core.read_merged_image(image, chip).invalid_table is False
    assert flash_core.partitions_end(image) == 0x110000
    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "factory", 0x10000, 0x100000, None)


@pytest.mark.parametrize("number, chip", FAMILY)
def test_a_whole_image_whose_table_lists_its_bootloader_and_itself_is_a_whole_image(number, chip):
    """A table of ESP-IDF 5.5 or later can have two records that begin before 0x9000: the
    bootloader, where that chip's lies, and the table. The tool gives them these sizes."""
    at = int(flash_core._bootloader_offset(chip), 16)
    table = binary_partition_table(4 * MIB, entries=(
        VectorPartition("bootloader", 2, 0, at, PARTITION_TABLE_OFFSET - at),
        VectorPartition("partition_table", 3, 0, PARTITION_TABLE_OFFSET, 0x1000),
        *PARTITIONS_4MB))
    image = whole(number, at, table=table)

    assert read(image) == FirmwareFile(WHOLE, chip)
    assert flash_core.partitions_end(image) == END_OF_THE_PARTITIONS, (
        "the end goes by the other records")


@pytest.mark.parametrize("record", [
    VectorPartition("bootloader", 2, 0, 0x0, 0x8000),
    VectorPartition("partition_table", 3, 0, 0x8000, 0x1000),
], ids=["the bootloader", "the table itself"])
def test_each_of_the_two_records_alone_is_part_of_a_table(record):
    assert read(listing(record)) == FirmwareFile(WHOLE, "esp32s3")
    assert flash_core.partitions_end(listing(record)) == END_OF_THE_PARTITIONS


@pytest.mark.parametrize("record", [
    VectorPartition("ota_boot", 2, 1, 0x1000, 0x7000),
    VectorPartition("recovery", 2, 2, 0x1000, 0x7000),
    VectorPartition("ota_table", 3, 1, 0x8000, 0x1000),
    VectorPartition("app", 0, 0, 0x8000, 0x1000),
    VectorPartition("nvs", 1, 2, 0x8000, 0x1000),
    VectorPartition("other", 4, 0, 0x8000, 0x1000),
], ids=["a bootloader for an update", "a recovery bootloader", "a table for an update", "an app",
        "data", "a type of its own"])
def test_any_other_record_that_begins_before_0x9000_still_makes_no_table(record):
    """The tool of ESP-IDF 5.5 lets only the two primary records begin there."""
    assert flash_core.partitions_end(listing(record)) is None
    assert read(listing(record)).kind == UNKNOWN


def test_the_two_records_say_nothing_of_where_the_partitions_end():
    """An oversized special record invalidates the table, even with ordinary records after it.
    A table that has only the two bounded records has no partitions to end."""
    huge = listing(VectorPartition("bootloader", 2, 0, 0x0, 64 * MIB),
                   VectorPartition("partition_table", 3, 0, 0x8000, 64 * MIB))
    alone = whole(9, 0, table=binary_partition_table(4 * MIB, entries=(
        VectorPartition("bootloader", 2, 0, 0x0, 0x8000),
        VectorPartition("partition_table", 3, 0, 0x8000, 0x1000))))

    assert flash_core.partitions_end(huge) is None
    assert flash_core.read_merged_image(huge, "esp32s3").invalid_table is True
    assert read(huge).kind == WHOLE
    assert flash_core.partitions_end(alone) is None


@pytest.mark.parametrize("record", [
    VectorPartition("bootloader", 2, 0, 0x0, 0),
    VectorPartition("bootloader", 2, 0, 0x1000, 0x8000),
    VectorPartition("partition_table", 3, 0, 0x7000, 0x1000),
    VectorPartition("partition_table", 3, 0, 0x8100, 0x100),
    VectorPartition("partition_table", 3, 0, 0x8000, 0),
    VectorPartition("partition_table", 3, 0, 0x8000, 0x1001),
], ids=["empty bootloader", "bootloader crosses the table", "table before its place",
        "table inside its sector", "empty table", "table crosses its sector"])
def test_an_invalid_primary_special_record_stays_a_whole_image(record):
    image = listing(record)

    assert flash_core.partitions_end(image) is None
    assert flash_core.read_merged_image(image, "esp32s3").invalid_table is True
    assert read(image).kind == WHOLE


# -- an app ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("number, chip", FAMILY)
def test_an_app_is_known_by_its_mark_and_says_its_chip(number, chip):
    assert read(app(number, project=b"marauder", version=b"v1.4.6")) == FirmwareFile(
        APP, chip, "marauder", "v1.4.6")


def test_an_app_for_a_chip_this_app_does_not_know_is_still_an_app():
    answer = read(app(77))

    assert (answer.kind, answer.chip) == (APP, "")
    assert answer.found == ("an app for a chip with the number 77, which this app does not know")


def test_the_number_of_a_chip_is_read_from_both_its_bytes():
    """265 has the low byte of the 9 of an ESP32-S3."""
    answer = read(app(0x0109))

    assert (answer.kind, answer.chip) == (APP, "")
    assert answer.found == "an app for a chip with the number 265, which this app does not know"


def test_an_app_is_an_app_whatever_lies_0x8000_into_it():
    """An app is larger than that, and what lies there is its own code. A table there by
    chance must not turn an app into a whole image, which is written over the bootloader."""
    image = bytearray(app(9) + b"\x00" * 0x10000)
    table = binary_partition_table(4 * MIB)
    image[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + len(table)] = table

    assert read(bytes(image)).kind == APP


def test_what_an_app_says_of_itself_is_shown_as_plain_text_and_nothing_else():
    image = bytearray(app(0))
    image[80:112] = b"evil\x1b[2J\x07name".ljust(32, b"\x00")
    image[48:80] = b"\xff\xfe v2 ".ljust(32, b"\x00")

    answer = read(bytes(image))

    assert (answer.project, answer.version) == ("evil[2Jname", "v2")


def test_a_name_ends_at_its_first_zero_byte_whatever_stands_after_it():
    image = bytearray(app(0))
    image[80:112] = b"one\x00two".ljust(32, b"\x00")

    assert read(bytes(image)).project == "one"


def test_a_name_that_fills_its_field_is_read_to_the_end_of_the_field():
    image = bytearray(app(0))
    image[80:112] = b"p" * 32
    image[112:116] = b"next"

    assert read(bytes(image)).project == "p" * 32


# -- what is not an image -------------------------------------------------------------------------

def test_a_partition_table_by_itself_is_named():
    assert read(binary_partition_table(4 * MIB)) == FirmwareFile(
        PARTITIONS, found="a partition table by itself")


def test_a_bootloader_alone_is_not_known_and_names_no_chip():
    """One sign is not enough to take a chip from a header: see the ESP8266 below."""
    answer = read(esp_image_bytes(kind="bootloader", chip_id=9, flash_size_code=2))

    assert (answer.kind, answer.chip) == (UNKNOWN, "")
    assert answer.found.startswith("an image with no app in it and no partition table after it")


@pytest.mark.parametrize("length", [0x10000, 0x20005, 0x30009, 0x4000D])
def test_a_file_cut_inside_the_first_segment_of_an_esp8266_image_names_no_chip(length):
    """The length of the first segment lies where the ESP32 family has the chip's number, and
    the low half of these lengths is the number of an ESP32, a C3, an S3 and a C6."""
    image = struct.pack("<BBBBI", 0xE9, 1, 2, 0x20, 0x40100000) + struct.pack(
        "<II", 0x40100000, length) + b"\x00" * 64

    assert read(image) == FirmwareFile(UNKNOWN, found=(
        "an image with no app in it and no partition table after it: a bootloader alone, or "
        "an image that was not made with ESP-IDF"))


@pytest.mark.parametrize("header", [
    {1: 0}, {1: 17}, {23: 2}, {23: 0xFF}, {0: 0xE8}, {0: 0xEA},
], ids=["no segments", "seventeen segments", "a hash byte of 2", "a hash byte of 255",
        "another first byte", "the first byte of an image that a bootloader loads"])
def test_a_header_esptool_would_not_take_is_no_header(header):
    image = bytearray(app(0))
    for at, value in header.items():
        image[at] = value

    assert read(bytes(image)).kind == UNKNOWN


@pytest.mark.parametrize("header", [{1: 1}, {1: 16}, {23: 0}, {23: 1}],
                         ids=["one segment", "sixteen segments", "no hash", "a hash"])
def test_a_header_at_the_edge_of_what_esptool_takes_is_one(header):
    image = bytearray(app(0))
    for at, value in header.items():
        image[at] = value

    assert read(bytes(image)).kind == APP


@pytest.mark.parametrize("file", [b"", b"\xe9", b"\xaa", b"\x00" * 64, b"\xff" * 0x9000,
                                  bytes(range(256)) * 200],
                         ids=["empty", "one byte", "half a mark", "zeros", "erased flash",
                              "noise"])
def test_what_is_no_image_is_not_known(file):
    assert read(file) == FirmwareFile(
        UNKNOWN, found="no image of the ESP32 family at its start, and no partition table")


@pytest.mark.parametrize("length", [1, 8, 23, 24, 31, 35, 36, 47, 80, 111])
def test_a_file_that_is_cut_short_is_read_as_far_as_it_goes(length):
    answer = read(app(0, project=b"marauder", version=b"v1.4.6")[:length])

    assert answer.kind == (APP if length >= 36 else UNKNOWN)
    assert answer.version == ("v1.4.6" if length >= 54 else "")
    assert answer.project == ("marauder" if length >= 88 else "")


def test_a_whole_image_cut_before_its_table_is_not_a_whole_image():
    assert read(whole(9, 0)[:PARTITION_TABLE_OFFSET]).kind == UNKNOWN


def test_the_reader_takes_any_bytes_like_thing():
    assert firmware_file.read(bytearray(app(0))).kind == APP
    assert firmware_file.read(memoryview(app(0))).kind == APP


# -- a file in Intel HEX form ---------------------------------------------------------------------

#: Four bytes at 0x1000 and four at 0x8000, as ``esptool merge-bin --format hex`` writes them.
HEX = b":020000040000FA\n:04100000DEADBEEFB4\n:048000000102030472\n:00000001FF\n"
#: The files esptool 5.3.0 turns into binary pieces at the addresses of their own records, and
#: the files that begin with a colon and that it writes as they are.
CONVERTED = {
    "records and an end": HEX,
    "lines that end CR LF": HEX.replace(b"\n", b"\r\n"),
    "lines that end CR": HEX.replace(b"\n", b"\r"),
    "small letters": b":04000000deadbeefc4\n:00000001ff\n",
    "no end record": b":0400000001020304F2\n",
    "no line end at all": b":00000001FF",
    "an end record and anything after it": b":00000001FF\n\xe9\x01\x02\x03 no text at all\n",
}
AS_THEY_ARE = {
    "a colon alone": b":\n",
    "four bytes, where a record has five": b":00000001\n",
    "an odd number of digits": b":0400000001020304F\n",
    "a blank after the record": b":0400000001020304F2 \n:00000001FF\n",
    "a letter that is no digit": b":0400000001020304FG\n",
    "bytes that are no text": b":\xff\xfe\x00\x01\n",
}
#: Wider than esptool's rule: the first line has the form of a record, and esptool writes
#: the file as it is all the same, for what the record says or for a later line.
OF_THE_FORM = {
    "a wrong checksum": b":0400000001020304F3\n:00000001FF\n",
    "another length than the record says": b":0500000001020304F1\n",
    "a type no record has": b":00000006FA\n",
    "a second line that is no record": b":0400000001020304F2\nhello\n",
}


@pytest.mark.parametrize("file", [*CONVERTED.values(), *OF_THE_FORM.values()],
                         ids=[*CONVERTED, *OF_THE_FORM])
def test_a_file_whose_first_line_is_a_record_of_intel_hex_is_named_for_what_it_is(file):
    assert read(file) == FirmwareFile("intel hex", found=(
        "text in Intel HEX form, which carries the addresses its bytes go to"))


@pytest.mark.parametrize("file", AS_THEY_ARE.values(), ids=AS_THEY_ARE)
def test_a_colon_with_no_record_after_it_is_not_intel_hex(file):
    assert read(file) == FirmwareFile(
        UNKNOWN, found="no image of the ESP32 family at its start, and no partition table")


def test_a_record_of_intel_hex_that_is_not_at_the_start_makes_no_intel_hex():
    assert read(b"\n" + HEX).kind == UNKNOWN
    assert read(b" " + HEX).kind == UNKNOWN


def test_every_file_esptool_would_convert_is_named_intel_hex(tmp_path):
    """esptool writes a file it reads as Intel HEX where the file's own records say, and not
    where it was told. The reader's rule has to take every such file, whatever esptool is
    installed."""
    bin_image = pytest.importorskip("esptool.bin_image")
    converted = []
    for name, content in {**CONVERTED, **AS_THEY_ARE, **OF_THE_FORM}.items():
        path = tmp_path / "asked.hex"
        path.write_bytes(content)
        with open(path, "rb") as handed:
            answer = bin_image.intel_hex_to_bin(handed, 0x110000)
            # esptool before 4.9 hands back one file, and later ones a list of pieces.
            pieces = [piece for _address, piece in answer] if isinstance(answer, list) else [answer]
            if pieces != [handed]:
                converted.append(name)
            for piece in pieces:
                piece.close()
                if piece is not handed:
                    Path(piece.name).unlink()
        if name in converted:
            assert read(content).kind == "intel hex", name

    assert converted, "the installed esptool converted none of them"


# -- held against esptool -------------------------------------------------------------------------

def test_every_chip_number_is_the_one_the_installed_esptool_has_for_that_family():
    """Held for the families both know. The app takes every esptool from 4.7 on, and an
    older one has fewer families than the app's table. A family esptool has and the table has
    not is another matter: that one is named, for somebody to add it."""
    targets = pytest.importorskip("esptool.targets")
    theirs = {loader.CHIP_NAME.replace("-", "").lower(): loader.IMAGE_CHIP_ID
              for loader in vars(targets).values()
              if isinstance(loader, type) and getattr(loader, "IMAGE_CHIP_ID", None) is not None}
    ours = {chip: number for number, chip in firmware_file.CHIP_BY_NUMBER.items()}
    both = sorted(set(ours) & set(theirs))
    only_esptool = sorted(set(theirs) - set(ours))

    assert both, "the installed esptool and this app have no family in common"
    assert {chip: ours[chip] for chip in both} == {chip: theirs[chip] for chip in both}
    assert not only_esptool, (
        f"the installed esptool has families with no number here: {only_esptool}")


def test_every_chip_with_a_number_is_one_the_flash_core_reads():
    assert set(firmware_file.CHIP_BY_NUMBER.values()) <= set(flash_core.CHIP_IDS)


# -- a board's own partition table ----------------------------------------------------------------

FACTORY_ONLY = binary_partition_table(4 * MIB)
TWO_SLOTS = binary_partition_table(8 * MIB)


def table(*entries: VectorPartition) -> bytes:
    return binary_partition_table(4 * MIB, entries=entries)


def test_the_records_of_a_table_are_read_as_they_stand():
    assert firmware_file.partitions(FACTORY_ONLY) == [
        firmware_file.Partition("nvs", 1, 2, 0x9000, 0x6000),
        firmware_file.Partition("phy_init", 1, 1, 0xF000, 0x1000),
        firmware_file.Partition("factory", 0, 0, 0x10000, 0x2D0000),
        firmware_file.Partition("storage", 1, 0x81, 0x2E0000, 0x110000)]
    assert [record.name for record in firmware_file.partitions(TWO_SLOTS)] == [
        "nvs", "otadata", "phy_init", "ota_0", "ota_1", "storage"]


@pytest.mark.parametrize("no_table", [b"", b"\xaa", b"\xff" * 0xC00, b"\x00" * 0xC00,
                                      b"\xaa\x50" + b"\x00" * 29, bytes(range(256)) * 12],
                         ids=["empty", "one byte", "erased flash", "zeros", "a record cut short",
                              "noise"])
def test_what_is_no_table_has_no_records_and_no_place_for_an_app(no_table):
    assert firmware_file.partitions(no_table) == []
    assert firmware_file.app_place(no_table) == firmware_file.NoPlace(
        "there is no partition table on it")


def test_a_table_is_read_up_to_its_first_record_that_is_none():
    cut = FACTORY_ONLY[:64] + b"\xff" * 32 + FACTORY_ONLY[64:]

    assert [record.name for record in firmware_file.partitions(cut)] == ["nvs", "phy_init"]


def test_a_record_that_begins_with_half_the_mark_of_one_is_none():
    half = FACTORY_ONLY[:32] + b"\xaa\x51" + FACTORY_ONLY[34:]

    assert [record.name for record in firmware_file.partitions(half)] == ["nvs"]


def test_a_table_that_ends_with_its_last_record_is_read_whole():
    assert [record.name for record in firmware_file.partitions(FACTORY_ONLY[:4 * 32])] == [
        "nvs", "phy_init", "factory", "storage"]


# -- a table the board itself would start from ----------------------------------------------------

RECORDS = FACTORY_ONLY[:4 * 32]
MD5_RECORD = FACTORY_ONLY[4 * 32:5 * 32]
END = b"\xff" * 32
NO_END = firmware_file.NoPlace("its partition table has no end mark")
PLACE = firmware_file.AppPlace("factory", 0x10000, 0x2D0000, None)


def test_the_builder_of_these_tables_ends_them_as_esp_idf_does():
    assert MD5_RECORD[:16] == b"\xeb\xeb" + b"\xff" * 14 and len(MD5_RECORD) == 32
    assert FACTORY_ONLY == (RECORDS + MD5_RECORD).ljust(0xC00, b"\xff")


def test_a_table_counts_with_the_md5_of_its_records_and_the_end_mark_after_them():
    assert firmware_file.app_place(RECORDS + MD5_RECORD + END) == PLACE


def test_a_table_that_was_made_without_an_md5_record_counts_as_well():
    assert firmware_file.app_place(RECORDS + END) == PLACE


@pytest.mark.parametrize("at", [4, 8, 31, 32 + 12, 3 * 32 + 4, 4 * 32 - 1],
                         ids=["the place of the first", "its size", "its last byte",
                              "the name of the second", "the place of the last",
                              "the last byte of them all"])
def test_a_table_whose_records_do_not_match_its_md5_gives_no_place(at):
    """ESP-IDF's own tool says "MD5 checksums don't match!" of such a table, and the
    bootloader does not start from it."""
    damaged = bytearray(FACTORY_ONLY)
    damaged[at] ^= 0x01

    assert firmware_file.app_place(bytes(damaged)) == firmware_file.NoPlace(
        "its partition table does not match the checksum that stands after it")


@pytest.mark.parametrize("at", [16, 20, 31], ids=["its first byte", "inside it", "its last byte"])
def test_an_md5_that_is_wrong_in_any_of_its_bytes_gives_no_place(at):
    damaged = bytearray(FACTORY_ONLY)
    damaged[4 * 32 + at] ^= 0x80

    assert firmware_file.app_place(bytes(damaged)) == firmware_file.NoPlace(
        "its partition table does not match the checksum that stands after it")


@pytest.mark.parametrize("table_bytes", [
    RECORDS, RECORDS + MD5_RECORD, RECORDS + MD5_RECORD + END[:31],
    RECORDS + MD5_RECORD + b"\xff" * 31 + b"\xfe", RECORDS + b"\x00" * 32 + END,
    RECORDS + MD5_RECORD + RECORDS[:32] + END, RECORDS + MD5_RECORD + MD5_RECORD + END,
    RECORDS + b"\xeb" + b"\xff" * 31, RECORDS * 24,
], ids=["nothing after the records", "nothing after the md5", "an end mark cut short",
        "an end mark with another last byte", "zeros after the records",
        "a record after the md5", "a second md5", "half the mark of an md5",
        "records to the end of what is read"])
def test_a_table_with_no_end_mark_where_one_has_to_stand_gives_no_place(table_bytes):
    """ESP-IDF's own tool: "Partition table is missing an end-of-table marker"."""
    assert firmware_file.app_place(table_bytes) == NO_END


def test_the_md5_is_looked_for_only_where_the_records_end():
    """One that stands later is in what the end mark has closed, and is not read."""
    assert firmware_file.app_place(RECORDS + END + MD5_RECORD[:16] + bytes(16)) == PLACE


@pytest.mark.parametrize("partition, said", [
    (VectorPartition("factory", 0, 0, 0x8000, 0x100000),
     "the partition \"factory\" of its table is said to begin at 0x8000 and to hold 1048576 bytes"),
    (VectorPartition("factory", 0, 0, 0x8FFF, 0x100000),
     "the partition \"factory\" of its table is said to begin at 0x8fff and to hold 1048576 bytes"),
    (VectorPartition("factory", 0, 0, 0, 0x100000),
     "the partition \"factory\" of its table is said to begin at 0x0 and to hold 1048576 bytes"),
    (VectorPartition("ota_0", 0, 0x10, 0x10000, 0),
     "the partition \"ota_0\" of its table is said to begin at 0x10000 and to hold 0 bytes"),
], ids=["in the table's own sector", "a byte before the first place", "over the bootloader",
        "of no size"])
def test_a_partition_for_the_app_that_cannot_be_one_gives_no_place(partition, said):
    assert firmware_file.app_place(table(partition)) == firmware_file.NoPlace(
        said + ", and a partition begins at 0x9000 or later and holds something")


def test_a_partition_for_the_app_can_begin_right_after_the_table():
    assert firmware_file.app_place(table(VectorPartition("factory", 0, 0, 0x9000, 1))
                                   ) == firmware_file.AppPlace("factory", 0x9000, 1, None)


def test_a_sector_aligned_app_offset_that_is_not_0x10000_aligned_is_currently_accepted():
    listed = table(VectorPartition("nvs", 1, 2, 0x9000, 0x8000),
                   VectorPartition("factory", 0, 0, 0x11000, 0x10000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "factory", 0x11000, 0x10000, None)


@pytest.mark.parametrize("partition, said", [
    (VectorPartition("otadata", 1, 0, 0x8000, 0x2000),
     "the partition \"otadata\" of its table is said to begin at 0x8000 and to hold 8192 bytes, "
     "and a partition begins at 0x9000 or later and holds something"),
    (VectorPartition("otadata", 1, 0, 0xD000, 0),
     "the partition \"otadata\" of its table is said to begin at 0xd000 and to hold 0 bytes, and a "
     "partition begins at 0x9000 or later and holds something"),
    (VectorPartition("otadata", 1, 0, 0xD000, 0x1000),
     "the partition \"otadata\" of its table, which says which slot is started, is said to hold "
     "4096 bytes, and it always holds 8192"),
    (VectorPartition("otadata", 1, 0, 0xD000, 0x2001),
     "the partition \"otadata\" of its table, which says which slot is started, is said to hold "
     "8193 bytes, and it always holds 8192"),
    (VectorPartition("otadata", 1, 0, 0xD000, 0xFFFFFFFF),
     "the partition \"otadata\" of its table, which says which slot is started, is said to hold "
     "4294967295 bytes, and it always holds 8192"),
], ids=["in the table's own sector", "of no size", "half as long", "a byte longer",
        "as long as a number of 32 bits goes"])
def test_data_for_the_slot_that_cannot_be_what_the_table_says_gives_no_place(partition, said):
    """ESP-IDF's own tool: "otadata partition must have size = 0x2000". The app would write
    that many bytes of 0xFF there."""
    slots = table(partition, VectorPartition("ota_0", 0, 0x10, 0x10000, 0x100000))

    assert firmware_file.app_place(slots) == firmware_file.NoPlace(said)


def test_a_bounded_special_record_outside_the_app_does_not_block_its_place():
    """A table of ESP-IDF 5.5 or later can list its bootloader and itself, before 0x9000."""
    listed = table(VectorPartition("bootloader", 2, 0, 0x1000, 0x7000),
                   VectorPartition("partition_table", 3, 0, 0x8000, 0x1000),
                   VectorPartition("factory", 0, 0, 0x10000, 0x100000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "factory", 0x10000, 0x100000, None)


@pytest.mark.parametrize("record", [
    VectorPartition("bootloader", 2, 0, 0x1000, 0x8000),
    VectorPartition("partition_table", 3, 0, 0x7000, 0x1000),
    VectorPartition("partition_table", 3, 0, 0x8000, 0x1001),
    VectorPartition("ota_boot", 2, 1, 0x1000, 0x7000),
], ids=["bootloader over the table", "table at the wrong offset",
        "table beyond its sector", "nonprimary bootloader before the table"])
def test_a_board_table_whose_early_record_is_not_bounded_gives_no_app_place(record):
    listed = table(record, VectorPartition("factory", 0, 0, 0x10000, 0x100000))
    image = b"\xff" * 0x8000 + listed

    assert flash_core.partitions_end(image) is None
    assert isinstance(firmware_file.app_place(listed, 4 * MIB), firmware_file.NoPlace)


def test_a_zero_size_record_outside_the_app_cannot_authorize_its_place():
    listed = table(VectorPartition("nothing", 1, 0x40, 0x9000, 0),
                   VectorPartition("factory", 0, 0, 0x10000, 0x100000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.NoPlace(
        "the partition \"nothing\" of its table is said to hold 0 bytes")


def test_a_table_that_reaches_past_the_boards_flash_gives_no_place():
    """The bootloader: "partition %d invalid - offset ... size ... exceeds flash chip size"."""
    assert firmware_file.app_place(TWO_SLOTS, 4 * MIB) == firmware_file.NoPlace(
        "its partition table reaches 8388608 bytes into the flash, and the flash has 4194304")
    assert firmware_file.app_place(TWO_SLOTS, 8 * MIB - 1) == firmware_file.NoPlace(
        "its partition table reaches 8388608 bytes into the flash, and the flash has 8388607")


def test_a_table_that_ends_with_the_boards_flash_or_before_it_gives_a_place():
    assert firmware_file.app_place(TWO_SLOTS, 8 * MIB).name == "ota_0"
    assert firmware_file.app_place(TWO_SLOTS, 16 * MIB).name == "ota_0"


def test_a_table_is_held_against_no_flash_where_the_board_did_not_say_how_large_that_is():
    assert firmware_file.app_place(TWO_SLOTS, None).name == "ota_0"
    assert firmware_file.app_place(TWO_SLOTS).name == "ota_0"


def test_the_end_of_a_table_is_the_end_of_the_partition_that_ends_last():
    """Whichever it is, and wherever it stands: here the last one ends first."""
    out_of_order = table(VectorPartition("big", 1, 0x82, 0x200000, 0x300000),
                         VectorPartition("factory", 0, 0, 0x10000, 0x100000))

    assert firmware_file.app_place(out_of_order, 4 * MIB) == firmware_file.NoPlace(
        "its partition table reaches 5242880 bytes into the flash, and the flash has 4194304")


def test_a_name_that_fills_its_sixteen_bytes_is_read_whole():
    full = table(VectorPartition("abcdefghijklmnop", 0, 0, 0x10000, 0x100000))

    assert firmware_file.partitions(full)[0].name == "abcdefghijklmnop"


def test_a_name_in_a_table_keeps_its_bytes_for_visible_escaping():
    raw = bytearray(FACTORY_ONLY)
    raw[12:28] = b"n\x1b[2Jvs\xff".ljust(16, b"\x00")

    assert firmware_file.partitions(bytes(raw))[0].name == "n\x1b[2Jvs\udcff"
    assert firmware_file.shown_partition(firmware_file.partitions(bytes(raw))[0].name) == (
        '"n\\x1b[2Jvs\\xff"')


def test_an_app_goes_into_the_factory_partition_where_the_table_has_one():
    assert firmware_file.app_place(FACTORY_ONLY) == firmware_file.AppPlace(
        "factory", 0x10000, 0x2D0000, None)


def test_an_app_goes_into_the_first_slot_where_the_table_has_no_factory_partition():
    """And the answer says where the data lies that says which slot is started."""
    assert firmware_file.app_place(TWO_SLOTS) == firmware_file.AppPlace(
        "ota_0", 0x20000, 0x2A0000, 0xF000)
    assert firmware_file.SLOT_DATA_BYTES == 0x2000, "and that data is always this long"


def test_the_factory_partition_is_the_place_also_where_the_table_has_slots():
    both = table(VectorPartition("otadata", 1, 0, 0xD000, 0x2000),
                 VectorPartition("ota_1", 0, 0x11, 0x210000, 0x100000),
                 VectorPartition("ota_0", 0, 0x10, 0x110000, 0x100000),
                 VectorPartition("factory", 0, 0, 0x10000, 0x100000))

    assert firmware_file.app_place(both) == firmware_file.AppPlace(
        "factory", 0x10000, 0x100000, 0xD000)


@pytest.mark.parametrize("entries,first,second", [
    ((VectorPartition("factory_a", 0, 0, 0x10000, 0x100000),
      VectorPartition("factory_b", 0, 0, 0x200000, 0x100000)), "factory_a", "factory_b"),
    ((VectorPartition("factory", 0, 0, 0x10000, 0x100000),
      VectorPartition("otadata_a", 1, 0, 0xD000, 0x2000),
      VectorPartition("otadata_b", 1, 0, 0x310000, 0x2000)), "otadata_a", "otadata_b"),
    ((VectorPartition("ota_a", 0, 0x10, 0x10000, 0x100000),
      VectorPartition("ota_b", 0, 0x10, 0x200000, 0x100000)), "ota_a", "ota_b"),
], ids=["two factories", "two slot-data partitions", "two of one OTA slot"])
def test_two_partitions_claiming_one_boot_role_give_no_app_place(entries, first, second):
    answer = firmware_file.app_place(table(*entries))

    assert isinstance(answer, firmware_file.NoPlace)
    assert first in answer.why and second in answer.why


@pytest.mark.parametrize("name,shown", [
    ("<svg onload=1>", '"<svg onload=1>"'),
    ('say"\\', '"say\\"\\\\"'),
    ("raw\n\x1b[2J name", '"raw\\x0a\\x1b[2J name"'),
], ids=["markup", "quotation mark and backslash", "controls"])
def test_a_partition_name_in_a_refusal_is_quoted_plain_text(name, shown):
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x100000),
                   VectorPartition(name, 1, 0x81, 0x20000, 0x1000))

    answer = firmware_file.app_place(listed)

    assert isinstance(answer, firmware_file.NoPlace)
    assert shown in answer.why
    assert "\n" not in answer.why and "\x1b" not in answer.why


def test_a_partition_name_with_a_paragraph_separator_stays_inside_its_quotes():
    listed = bytearray(table(VectorPartition("factory", 0, 0, 0x10000, 0x100000),
                             VectorPartition("other", 1, 0x81, 0x20000, 0x1000)))
    listed[32 + 12:32 + 28] = "a\u2029b".encode().ljust(16, b"\x00")
    listed[64:96] = b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(
        listed[:64], usedforsecurity=False).digest()

    answer = firmware_file.app_place(bytes(listed))

    assert isinstance(answer, firmware_file.NoPlace)
    assert '"a\\u2029b"' in answer.why
    assert "\u2029" not in answer.why


def test_the_first_slot_is_the_one_with_the_lowest_number_wherever_it_stands_in_the_table():
    slots = table(VectorPartition("ota_3", 0, 0x13, 0x310000, 0x100000),
                  VectorPartition("ota_1", 0, 0x11, 0x110000, 0x100000),
                  VectorPartition("ota_15", 0, 0x1F, 0x210000, 0x100000))

    assert firmware_file.app_place(slots).name == "ota_1"


@pytest.mark.parametrize("entries", [
    (VectorPartition("nvs", 1, 2, 0x9000, 0x6000),),
    (VectorPartition("test", 0, 0x20, 0x10000, 0x100000),),
    (VectorPartition("odd", 0, 0x0F, 0x10000, 0x100000),),
    (VectorPartition("data", 1, 0, 0x9000, 0x2000),),
], ids=["data alone", "a test app", "an app of no known kind", "the slot data alone"])
def test_a_table_with_no_partition_for_an_app_has_no_place_for_one(entries):
    assert firmware_file.app_place(table(*entries)) == firmware_file.NoPlace(
        "its partition table has no partition for an app")


def test_a_slot_at_the_edge_of_the_numbers_is_a_slot():
    assert firmware_file.app_place(table(VectorPartition("ota_15", 0, 0x1F, 0x10000, 0x1000))
                                   ).name == "ota_15"


# -- an image for an ESP8266 ----------------------------------------------------------------------

ROM_IMAGE = FirmwareFile("esp8266 image", "esp8266")
SEGMENT = b"\x12\x34\x56\x78" * 0x40


def rom(*segments, **how) -> bytes:
    """An image the ROM of an ESP8266 loads, of one segment when none is given."""
    return esp8266_rom_image_bytes(*(segments or ((0x40100000, SEGMENT),)), **how)


def test_an_image_the_rom_of_an_esp8266_loads_is_known_by_its_whole_layout():
    assert read(rom()) == ROM_IMAGE
    assert read(rom((0x40100000, SEGMENT), (0x3FFE8000, b"data" * 8),
                    (0x3FFE8400, b""))) == ROM_IMAGE


def test_a_file_the_arduino_core_for_the_esp8266_builds_is_such_an_image():
    """It begins with the image of the core's own bootloader, whose code is loaded at
    0x4010F000. esptool's memory map ends the chip's IRAM at 0x40108000, so the map is not what
    a segment is held against. The range esptool finds nothing unusual in is."""
    file = arduino_esp8266_bytes()

    assert file[:2] == b"\xe9\x02" and file[8:12] == struct.pack("<I", 0x4010F000)
    assert file[0x1000:0x1002] == b"\xe9\x03", "the sketch follows as a second image"
    assert read(file) == ROM_IMAGE


@pytest.mark.parametrize("length", [0x10000, 5, 9, 13])
def test_an_esp8266_image_is_one_whatever_the_length_of_its_first_segment(length):
    """That length lies where the ESP32 family has the chip's number, and the low half of
    these is the number of an ESP32, a C3, an S3 and a C6."""
    assert read(rom((0x40100000, b"\x01" * length))) == ROM_IMAGE


@pytest.mark.parametrize("address", [0x3FFE0000, 0x3FFE8000, 0x40100000, 0x4010F000, 0x40200000])
def test_a_segment_is_loaded_where_esptool_finds_nothing_unusual(address):
    assert read(rom((address, SEGMENT))) == ROM_IMAGE
    assert read(rom((0x40100000, SEGMENT), (address, SEGMENT))) == ROM_IMAGE


@pytest.mark.parametrize("address", [0, 0xEE, 0x3F400020, 0x3FFDFFFF, 0x40200001, 0x40201010,
                                     0xFFFFFFFF])
def test_a_segment_that_is_loaded_anywhere_else_makes_no_image_for_an_esp8266(address):
    assert read(rom((address, SEGMENT))).kind == UNKNOWN
    assert read(rom((0x40100000, SEGMENT), (address, SEGMENT))).kind == UNKNOWN, (
        "every segment is held to it, not the first alone")


def test_an_image_for_an_esp8266_has_one_to_sixteen_segments():
    def of(count: int) -> bytes:
        return rom(*[(0x3FFE8000 + 16 * n, b"seg!") for n in range(count)])

    assert read(of(1)) == ROM_IMAGE and read(of(16)) == ROM_IMAGE
    assert read(of(17)).kind == UNKNOWN
    assert read(esp8266_rom_image_bytes()).kind == UNKNOWN, "a header and no segment"


def test_a_segment_of_an_esp8266_image_holds_65536_bytes_at_most():
    assert read(rom((0x3FFE8000, b"\x00" * 0x10000))) == ROM_IMAGE
    assert read(rom((0x3FFE8000, b"\x00" * 0x10001))).kind == UNKNOWN


def test_the_longest_image_for_an_esp8266_is_read_to_its_checksum():
    longest = rom(*[(0x3FFE8000, bytes([n + 1]) * 0x10000) for n in range(16)])

    assert len(longest) == firmware_file.HEAD
    assert read(longest) == ROM_IMAGE


def test_the_checksum_of_an_esp8266_image_has_to_match():
    image = bytearray(rom())
    image[-1] ^= 0x01

    assert read(bytes(image)).kind == UNKNOWN


@pytest.mark.parametrize("more", range(16))
def test_the_checksum_is_the_last_byte_of_the_block_of_sixteen_the_segments_end_in(more):
    image = rom((0x40100000, b"\x77" * (4 + more)))
    after_the_segment = 8 + 8 + 4 + more

    assert len(image) % 16 == 0 and len(image) - after_the_segment <= 16
    assert read(image) == ROM_IMAGE
    assert read(image[:-1]).kind == UNKNOWN, "a file cut before its checksum is no image"
    if after_the_segment % 16 != 15:
        moved = bytearray(image)
        moved[after_the_segment], moved[-1] = moved[-1], 0
        assert moved[after_the_segment] != 0
        assert read(bytes(moved)).kind == UNKNOWN, "the byte after the segment is not it"


@pytest.mark.parametrize("cut", [1, 2, 7, 8, 15, 16, 17, 200])
def test_an_esp8266_image_that_is_cut_short_is_no_image(cut):
    assert read(rom()[:cut]).kind == UNKNOWN


def test_a_file_that_begins_with_0xea_is_not_known_and_is_told_what_such_a_file_is():
    """esptool's second layout of an ESP8266 image: "segments loaded by software bootloader
    stub". Written to the start of the flash it would replace the bootloader that loads it."""
    second_layout = (struct.pack("<BBBBI", 0xEA, 4, 2, 0x40, 0x40100004)
                     + struct.pack("<II", 0, 0x20) + b"\x5a" * 0x20 + rom())
    said = ("a first byte of 0xEA, which begins an image that a bootloader of an ESP8266 loads "
            "and the chip itself does not")

    assert read(second_layout) == FirmwareFile(UNKNOWN, found=said)
    assert read(rom(first_byte=0xEA)) == FirmwareFile(UNKNOWN, found=said), (
        "also where everything after that byte is as the ROM would load it")
    assert read(b"\xea") == FirmwareFile(UNKNOWN, found=said)


def test_an_esp8266_app_that_a_bootloader_starts_is_not_what_the_rom_loads():
    """esptool writes its third layout with the segments that are mapped from flash first
    (``ESP8266V3FirmwareImage.save``), and those are loaded above 0x40200000. Such a file
    begins with 0xE9 and belongs behind a bootloader, not at the start of the flash."""
    third_layout = rom((0x40210010, b"\x5a" * 0x100), (0x3FFE8000, b"data" * 8),
                       (0x40100000, SEGMENT)) + bytes(32)

    answer = read(third_layout)

    assert (answer.kind, answer.chip) == (UNKNOWN, "")


@pytest.mark.parametrize("file", [
    app(0), app(9), app(77), esp_image_bytes(kind="bootloader", chip_id=0, flash_size_code=2),
    whole(9, 0), b"\xe9", b"\xe9" * 64,
], ids=["an app for an ESP32", "an app for an ESP32-S3", "an app for a chip not known",
        "a bootloader of the ESP32 family", "a whole image", "the first byte alone",
        "the first byte over and over"])
def test_what_is_no_image_for_an_esp8266_is_not_taken_for_one(file):
    assert read(file).kind != "esp8266 image" and read(file).chip != "esp8266"


# -- a partition that begins inside a sector ------------------------------------------------------

INSIDE_A_SECTOR = (", inside a sector of 0x1000 bytes, and a write there would erase what lies "
                   "before the partition in that sector")


@pytest.mark.parametrize("entries, said", [
    ((VectorPartition("factory", 0, 0, 0x10800, 0x100000),),
     "the partition \"factory\" of its table is said to begin at 0x10800"),
    ((VectorPartition("ota_0", 0, 0x10, 0x10001, 0x100000),),
     "the partition \"ota_0\" of its table is said to begin at 0x10001"),
    ((VectorPartition("factory", 0, 0, 0x10FFF, 0x100000),),
     "the partition \"factory\" of its table is said to begin at 0x10fff"),
    ((VectorPartition("otadata", 1, 0, 0xD800, 0x2000),
      VectorPartition("ota_0", 0, 0x10, 0x10000, 0x100000)),
     "the partition \"otadata\" of its table is said to begin at 0xd800"),
], ids=["an app half a sector in", "an app a byte in", "an app a byte before the next sector",
        "the slot data half a sector in"])
def test_a_partition_the_app_writes_that_begins_inside_a_sector_gives_no_place(entries, said):
    """esptool erases flash in sectors of 0x1000 bytes, from the start of the sector a write
    begins in. What lies before such a partition in its sector is another partition's."""
    assert firmware_file.app_place(table(*entries)) == firmware_file.NoPlace(
        said + INSIDE_A_SECTOR)


def test_a_partition_the_app_does_not_write_may_begin_inside_a_sector():
    listed = table(VectorPartition("nvs", 1, 2, 0x9800, 0x5800),
                   VectorPartition("otadata", 1, 0, 0xF000, 0x2000),
                   VectorPartition("ota_0", 0, 0x10, 0x11000, 0x100000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "ota_0", 0x11000, 0x100000, 0xF000)


# -- a partition that begins in the last sector the app's write erases ----------------------------

@pytest.mark.parametrize("begins", [0x20800, 0x20001, 0x20FFF, 0x20000],
                         ids=["half a sector in", "a byte in", "a byte before the next sector",
                              "the first byte of the sector"])
def test_a_table_in_which_another_partition_begins_inside_the_last_sector_of_the_app_gives_no_place(
        begins):
    """esptool erases whole sectors up to the end of what it writes, and the app's partition
    ends at 0x20800. What begins in the sector it ends in would lose its first bytes."""
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("storage", 1, 0x81, begins, 0x1000))

    assert firmware_file.app_place(listed) == firmware_file.NoPlace(
        f"the partition \"storage\" of its table is said to begin at "
        f"{hex(begins)}, inside the last "
        "sector of the partition \"factory\", and a write into "
        "\"factory\" would erase the start of "
        "\"storage\"")


def test_the_last_sector_is_the_one_the_partition_ends_in_and_not_the_one_after_it():
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("storage", 1, 0x81, 0x21000, 0x1000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "factory", 0x10000, 0x10800, None)


@pytest.mark.parametrize("size, begins", [(0x10000, 0x20000), (0x1, 0x11000)],
                         ids=["a partition that ends where a sector ends",
                              "one that holds a byte"])
def test_another_partition_that_begins_where_a_sector_begins_after_the_app_is_left_alone(
        size, begins):
    listed = table(VectorPartition("factory", 0, 0, 0x10000, size),
                   VectorPartition("storage", 1, 0x81, begins, 0x1000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "factory", 0x10000, size, None)


def test_a_partition_with_the_name_of_the_app_is_cut_into_as_any_other_is():
    """Nothing makes the names of a hand-made table differ."""
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("factory", 1, 0x81, 0x20800, 0x1000))

    assert isinstance(firmware_file.app_place(listed), firmware_file.NoPlace)


def test_a_partition_listed_before_the_app_is_held_against_the_end_of_the_app_as_well():
    listed = table(VectorPartition("storage", 1, 0x81, 0x20800, 0x1000),
                   VectorPartition("factory", 0, 0, 0x10000, 0x10800))

    assert isinstance(firmware_file.app_place(listed), firmware_file.NoPlace)


def test_a_partition_wholly_inside_the_app_erase_interval_gives_no_place():
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("storage", 1, 0x81, 0x1F000, 0x1000))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.NoPlace(
        "the partition \"storage\" of its table overlaps the erase of the partition \"factory\"")


@pytest.mark.parametrize("offset, size", [
    (0xF000, 0x2000), (0x18000, 0x1000), (0x10000, 0x10000),
], ids=["overlap from the left", "contained inside", "duplicate interval"])
def test_any_interval_that_overlaps_the_app_erase_gives_no_place(offset, size):
    listed = table(VectorPartition("storage", 1, 0x81, offset, size),
                   VectorPartition("factory", 0, 0, 0x10000, 0x10000))

    assert firmware_file.app_place(listed) == firmware_file.NoPlace(
        "the partition \"storage\" of its table overlaps the erase of the partition \"factory\"")


@pytest.mark.parametrize("offset, size", [(0xE000, 0x2000), (0x20000, 0x1000)])
def test_a_partition_that_only_touches_the_app_erase_does_not_block_it(offset, size):
    listed = table(VectorPartition("storage", 1, 0x81, offset, size),
                   VectorPartition("factory", 0, 0, 0x10000, 0x10000))

    assert firmware_file.app_place(listed) == firmware_file.AppPlace(
        "factory", 0x10000, 0x10000, None)


@pytest.mark.parametrize("offset, size", [(0xE000, 0x1800), (0x10000, 0x1000)])
def test_an_interval_overlapping_the_slot_data_erase_gives_no_place(offset, size):
    listed = table(VectorPartition("storage", 1, 0x81, offset, size),
                   VectorPartition("otadata", 1, 0, 0xF000, 0x2000),
                   VectorPartition("ota_0", 0, 0x10, 0x20000, 0x10000))

    assert firmware_file.app_place(listed) == firmware_file.NoPlace(
        "the partition \"storage\" of its table overlaps the erase of the partition \"otadata\"")


@pytest.mark.parametrize("size", [0x100, 0x200], ids=["ends at the limit", "passes the limit"])
def test_a_record_whose_end_wraps_the_flash_address_gives_no_place(size):
    listed = table(VectorPartition("storage", 1, 0x81, 0xFFFFFF00, size),
                   VectorPartition("factory", 0, 0, 0x10000, 0x10000))

    assert firmware_file.app_place(listed) == firmware_file.NoPlace(
        "the partition \"storage\" of its table reaches past the flash address range")


def cut_into(name: str, begins: int) -> firmware_file.NoPlace:
    """What a table says that has *name* begin at *begins* in the last sector of the factory."""
    return firmware_file.NoPlace(
        f"the partition \"{name}\" of its table is said to begin at {hex(begins)}, inside the last "
        f"sector of the partition \"factory\", and a write into "
        "\"factory\" would erase the start of "
        f"\"{name}\"")


def test_a_partition_that_is_listed_twice_is_cut_into_by_its_twin():
    """Two records claiming factory are refused as a duplicate role before erase bounds."""
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x800),
                   VectorPartition("factory", 0, 0, 0x10000, 0x800))

    answer = firmware_file.app_place(listed)
    assert isinstance(answer, firmware_file.NoPlace)
    assert "both claim the same boot role" in answer.why
    assert answer.why.count("factory") >= 2


def test_the_data_that_says_which_slot_is_started_is_cut_into_as_any_partition_is():
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("otadata", 1, 0, 0x20000, 0x2000))

    assert firmware_file.app_place(listed) == cut_into("otadata", 0x20000)


def test_a_table_that_cuts_into_a_partition_is_refused_for_that_and_not_for_the_flash():
    """Both are true of this table. What is wrong with the app's write is said first."""
    listed = table(VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("storage", 1, 0x81, 0x20800, 0x1000))

    assert firmware_file.app_place(listed, 0x20000) == cut_into("storage", 0x20800)


def test_a_start_inside_a_sector_is_said_before_a_partition_that_is_cut_into():
    """The app's partition begins inside a sector, and storage begins in the last sector of it."""
    listed = table(VectorPartition("factory", 0, 0, 0x10800, 0x1000),
                   VectorPartition("storage", 1, 0x81, 0x11800, 0x1000))

    assert firmware_file.app_place(listed) == firmware_file.NoPlace(
        "the partition \"factory\" of its table is said to begin at 0x10800, inside a sector of "
        "0x1000 bytes, and a write there would erase what lies before the partition in that "
        "sector")


def test_a_data_partition_of_the_wrong_length_is_said_before_a_partition_that_is_cut_into():
    listed = table(VectorPartition("otadata", 1, 0, 0xE000, 0x1000),
                   VectorPartition("factory", 0, 0, 0x10000, 0x10800),
                   VectorPartition("storage", 1, 0x81, 0x20800, 0x1000))

    assert firmware_file.app_place(listed) == firmware_file.NoPlace(
        "the partition \"otadata\" of its table, which says which slot is started, is said to hold "
        "4096 bytes, and it always holds 8192")


def test_a_partition_before_the_app_does_not_matter_to_where_the_app_ends():
    listed = table(VectorPartition("nvs", 1, 2, 0x9000, 0x6000),
                   VectorPartition("factory", 0, 0, 0x10000, 0x10800))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "factory", 0x10000, 0x10800, None)


def test_the_app_is_not_the_partition_that_it_would_cut_into():
    """The slot the app is written to is one of the table's records and is never another."""
    listed = table(VectorPartition("ota_0", 0, 0x10, 0x10000, 0x10800),
                   VectorPartition("ota_1", 0, 0x11, 0x21000, 0x10800))

    assert firmware_file.app_place(listed, 4 * MIB) == firmware_file.AppPlace(
        "ota_0", 0x10000, 0x10800, None)


# -- the records for the bootloader and the table, where they cannot lie --------------------------

@pytest.mark.parametrize("record", [
    VectorPartition("bootloader", 2, 0, 0x400000, 0x400000),
    VectorPartition("partition_table", 3, 0, 0x400000, 0x400000),
    VectorPartition("bootloader", 2, 0, 0x9000, 0x800000 - 0x9000),
], ids=["the bootloader", "the table itself", "the bootloader, right after the table"])
def test_either_of_the_two_records_at_0x9000_or_later_is_a_partition_like_any_other(record):
    """The tool of ESP-IDF 5.5 lets those two records begin before 0x9000 and nowhere else
    makes them different. Where they begin later, the bootloader holds them against the flash
    as it holds every partition."""
    assert flash_core.partitions_end(listing(record)) == 0x800000
    assert read(listing(record)) == FirmwareFile(WHOLE, "esp32s3")


def test_either_of_the_two_records_at_0x9000_or_later_holds_something_or_makes_no_table():
    empty = VectorPartition("bootloader", 2, 0, 0x9000, 0)

    assert flash_core.partitions_end(listing(empty)) is None


# -- the files of the tools that are not esptool --------------------------------------------------
# Each file is built from its layout by ``tests/tool_file_vectors.py``.

def written(tmp_path, data: bytes, name="fw") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_the_kinds_of_the_other_tools_have_their_words():
    assert (firmware_file.UF2, firmware_file.DFUSE, firmware_file.NRF_DFU_PACKAGE,
            firmware_file.FLIPPER_PACKAGE, firmware_file.ARCHIVE) == (
        "uf2", "dfuse", "nrf dfu package", "flipper package", "archive")


def test_a_uf2_file_is_known_by_the_marks_of_its_first_block_with_its_family():
    assert read(uf2_file()) == FirmwareFile(
        "uf2", found="the marks of a UF2 block at its start, for the family 0x12345678")


def test_a_uf2_file_whose_flag_is_not_set_names_no_family():
    """Without the flag the field holds the size of a file, or zero."""
    assert read(uf2_file(flags=0, field=4096)) == FirmwareFile(
        "uf2", found="the marks of a UF2 block at its start")


@pytest.mark.parametrize("wrong", [
    {"marks": (0x0A324656, UF2_MARKS[1])}, {"marks": (UF2_MARKS[0], 0x9E5D5156)},
    {"last": 0x0AB16F31},
], ids=["the first mark", "the second mark", "the last mark"])
def test_a_block_with_one_mark_wrong_is_no_uf2_file(wrong):
    assert read(uf2_file(**wrong)).kind == UNKNOWN


@pytest.mark.parametrize("cut", [4, 8, 32, 508, 511])
def test_a_uf2_block_that_is_cut_short_is_no_uf2_file(cut):
    assert read(uf2_block()[:cut]).kind == UNKNOWN


def test_the_path_knows_what_the_head_knows(tmp_path):
    assert firmware_file.read_path(written(tmp_path, uf2_file())) == read(uf2_file())
    assert firmware_file.read_path(written(tmp_path, app(9), "app.bin")) == read(app(9))


def test_a_file_that_cannot_be_read_is_no_file_of_any_kind(tmp_path):
    """Not known would let it pass for a raw binary, which has no mark."""
    with pytest.raises(FileNotFoundError):
        firmware_file.read_path(tmp_path / "gone")


def test_a_dfuse_file_is_known_by_its_start_and_its_end(tmp_path):
    answer = firmware_file.read_path(written(tmp_path, dfuse_file()))

    assert answer == FirmwareFile("dfuse", found="the start and the end of a DfuSe file")


def test_a_dfuse_file_longer_than_the_head_is_known_by_its_end(tmp_path):
    long = dfuse_file(body=b"\x5a" * (firmware_file.HEAD + 4096))

    assert firmware_file.read_path(written(tmp_path, long)).kind == "dfuse"


@pytest.mark.parametrize("wrong", [{"prefix": b"DfuSf"}, {"version": 2}, {"ufd": b"UFE"}],
                         ids=["the prefix", "the version", "the suffix"])
def test_a_dfuse_file_with_one_mark_wrong_is_none(tmp_path, wrong):
    assert firmware_file.read_path(written(tmp_path, dfuse_file(**wrong))).kind == UNKNOWN


@pytest.mark.parametrize("cut", [5, 11, 300, -16, -1])
def test_a_dfuse_file_that_is_cut_short_is_none(tmp_path, cut):
    assert firmware_file.read_path(written(tmp_path, dfuse_file()[:cut])).kind == UNKNOWN


def test_the_head_alone_does_not_say_dfuse(tmp_path):
    """Its end says whether a file is one, and a head can stop before it."""
    assert read(dfuse_file()).kind == UNKNOWN


def test_a_zip_that_holds_a_manifest_is_a_package_of_nordics_dfu(tmp_path):
    package = zip_file(tmp_path / "pkg.zip", "manifest.json", "app.bin", "app.dat")

    assert firmware_file.read_path(package) == FirmwareFile(
        "nrf dfu package", found="a zip archive with manifest.json in it")
    assert read(package.read_bytes()) == FirmwareFile(
        "archive", found="the start of a zip archive"), "the head alone sees an archive"


def test_a_tar_that_holds_firmware_dfu_is_a_flipper_package(tmp_path):
    package = tar_file(tmp_path / "fw.tgz", "f7-update-x/firmware.dfu", "f7-update-x/update.fuf")

    assert firmware_file.read_path(package) == FirmwareFile(
        "flipper package", found="a tar archive with firmware.dfu in it")
    assert read(package.read_bytes()) == FirmwareFile(
        "archive", found="the start of a gzip file")


def test_a_tar_that_is_not_compressed_is_a_flipper_package_too(tmp_path):
    package = tar_file(tmp_path / "fw.tar", "firmware.dfu", mode="w")

    assert firmware_file.read_path(package).kind == "flipper package"
    assert read(package.read_bytes()) == FirmwareFile(
        "archive", found="the start of a tar archive")


@pytest.mark.parametrize("names, found", [
    (("manifest.jsn", "app.bin"), "a zip archive with no manifest.json in it"),
    (("nested/manifest.json",), "a zip archive with no manifest.json in it"),
], ids=["a mark wrong", "a manifest that is not at the top"])
def test_any_other_zip_is_an_archive(tmp_path, names, found):
    assert firmware_file.read_path(zip_file(tmp_path / "a.zip", *names)) == FirmwareFile(
        "archive", found=found)


@pytest.mark.parametrize("names", [("f7-update-x/firmware.dfx",), ("firmware.dfu/",)],
                         ids=["a mark wrong", "a folder of that name"])
def test_any_other_tar_is_an_archive(tmp_path, names):
    path = tmp_path / "a.tgz"
    with tarfile.open(path, "w:gz") as archive:
        for name in names:
            info = tarfile.TarInfo(name.rstrip("/"))
            info.type = tarfile.DIRTYPE if name.endswith("/") else tarfile.REGTYPE
            archive.addfile(info, io.BytesIO(b""))

    assert firmware_file.read_path(path) == FirmwareFile(
        "archive", found="a tar archive with no firmware.dfu in it")


@pytest.mark.parametrize("make", [
    lambda tmp: zip_file(tmp / "p.zip", "manifest.json", "app.bin"),
    lambda tmp: tar_file(tmp / "p.tgz", "firmware.dfu"),
], ids=["a package of nordic's dfu", "a flipper package"])
def test_a_package_that_is_cut_short_is_an_archive_that_cannot_be_read(tmp_path, make):
    whole_file = make(tmp_path).read_bytes()

    answer = firmware_file.read_path(written(tmp_path, whole_file[:len(whole_file) // 3]))

    assert answer == FirmwareFile("archive", found="an archive that cannot be read")


@pytest.mark.parametrize("start", [b"PK\x03\x00", b"PK\x05\x00", b"PK\x04\x03", b"\x1f\x00"],
                         ids=["a zip with files, a byte short", "an empty zip, a byte short",
                              "the marks the other way round", "the first byte of a gzip file"])
def test_a_head_that_only_begins_like_an_archive_is_none(start):
    assert read(start + bytes(600)) == FirmwareFile(
        UNKNOWN, found="no image of the ESP32 family at its start, and no partition table")


def test_an_empty_zip_is_an_archive_with_no_manifest(tmp_path):
    import zipfile

    path = tmp_path / "empty.zip"
    zipfile.ZipFile(path, "w").close()

    assert read(path.read_bytes()) == FirmwareFile("archive", found="the start of a zip archive")
    assert firmware_file.read_path(path) == FirmwareFile(
        "archive", found="a zip archive with no manifest.json in it")


def test_a_block_of_exactly_512_bytes_is_a_uf2_file():
    assert read(uf2_block()) == FirmwareFile(
        "uf2", found="the marks of a UF2 block at its start, for the family 0x12345678")


def test_the_family_of_a_uf2_file_is_told_in_eight_digits():
    assert read(uf2_file(field=0x123)).found == (
        "the marks of a UF2 block at its start, for the family 0x00000123")


def test_the_mark_of_a_tar_inside_an_image_does_not_make_it_an_archive():
    """A tar has its mark 257 bytes in, where an image holds anything."""
    image = bytearray(app(9, version=b"v1"))
    assert len(image) > 262 and read(bytes(image)).kind == APP
    image[257:262] = b"ustar"

    assert read(bytes(image)).kind == APP


def test_a_folder_is_a_file_that_cannot_be_read(tmp_path):
    with pytest.raises(OSError):
        firmware_file.read_path(tmp_path)


@pytest.mark.parametrize("file", [b"", b"abc", b"DfuSe\x01"],
                         ids=["none", "three bytes", "a start"])
def test_a_file_shorter_than_the_end_of_a_dfuse_file_is_read_as_the_head_is(tmp_path, file):
    assert firmware_file.read_path(written(tmp_path, file)) == read(file)
    assert read(file).kind == UNKNOWN


def test_twelve_bytes_with_the_marks_of_a_dfuse_file_in_them_are_none(tmp_path):
    """The end of a DfuSe file is sixteen bytes. A file that is shorter has none."""
    short = b"DfuSe\x01\x00\x00UFD\x10"

    assert firmware_file.read_path(written(tmp_path, short)).kind == UNKNOWN


@pytest.mark.parametrize("length", [0, 15, 17])
def test_a_dfuse_file_whose_end_does_not_say_sixteen_is_none(tmp_path, length):
    file = bytearray(dfuse_file())
    assert file[-8:-5] == b"UFD" and file[-5] == 16
    file[-5] = length

    assert firmware_file.read_path(written(tmp_path, bytes(file))).kind == UNKNOWN


@pytest.mark.parametrize("make", [
    lambda tmp: tar_file(tmp / "p.tgz", "firmware.dfu"),
    lambda tmp: zip_file(tmp / "p.zip", "manifest.json"),
], ids=["a tar", "a zip"])
@pytest.mark.parametrize("error", [OSError("gone"), PermissionError("not allowed")],
                         ids=["gone", "not allowed"])
def test_an_archive_that_cannot_be_opened_is_an_archive_that_cannot_be_read(
        tmp_path, monkeypatch, make, error):
    import zipfile

    package = make(tmp_path)

    def failing(*_args, **_options):
        raise error

    monkeypatch.setattr(tarfile, "open", failing)
    monkeypatch.setattr(zipfile, "ZipFile", failing)

    assert firmware_file.read_path(package) == FirmwareFile(
        "archive", found="an archive that cannot be read")


@pytest.mark.parametrize("error", ["EOFError", "zlib.error", "tarfile.ReadError"])
def test_a_tar_that_fails_in_any_way_it_can_is_an_archive_that_cannot_be_read(
        tmp_path, monkeypatch, error):
    import zlib

    raised = {"EOFError": EOFError("ends too soon"), "zlib.error": zlib.error("bad data"),
              "tarfile.ReadError": tarfile.ReadError("bad header")}[error]
    package = tar_file(tmp_path / "p.tgz", "firmware.dfu")

    def failing(*_args, **_options):
        raise raised

    monkeypatch.setattr(tarfile, "open", failing)

    assert firmware_file.read_path(package) == FirmwareFile(
        "archive", found="an archive that cannot be read")


def test_a_tar_with_no_header_a_tar_could_read_is_an_archive_that_cannot_be_read(tmp_path):
    junk = b"\0" * 257 + b"ustar" + b"\0" * 300

    assert read(junk).kind == "archive"
    assert firmware_file.read_path(written(tmp_path, junk)) == FirmwareFile(
        "archive", found="an archive that cannot be read")


# -- the files compressed with bzip2 and xz, by the marks tarfile knows them by -------------------

def bzip2_file() -> bytes:
    import bz2

    return bz2.compress(b"\x5a" * 1024)


def xz_file(**options) -> bytes:
    import lzma

    return lzma.compress(b"\x5a" * 1024, **options)


def legacy_lzma_file() -> bytes:
    import lzma

    return xz_file(format=lzma.FORMAT_ALONE)


@pytest.mark.parametrize("make, found", [
    (bzip2_file, "the start of a bzip2 file"),
    (xz_file, "the start of an xz file"),
    (legacy_lzma_file, "the start of a legacy lzma file"),
], ids=["bzip2", "xz", "legacy lzma"])
def test_a_file_compressed_with_bzip2_or_xz_is_an_archive(make, found):
    assert make()[:4] in (b"BZh9", b"\xfd7zX", b"\x5d\x00\x00\x80"), "made as tarfile knows it"
    assert read(make()) == FirmwareFile("archive", found=found)


@pytest.mark.parametrize("make, at", [
    (bzip2_file, 0), (bzip2_file, 2), (bzip2_file, 4), (bzip2_file, 9),
    (xz_file, 0), (xz_file, 4), (legacy_lzma_file, 0), (legacy_lzma_file, 3),
], ids=["bzip2 B", "bzip2 h", "bzip2 1 of 1AY&SY", "bzip2 Y of 1AY&SY", "xz first byte",
        "xz last of its mark", "lzma first byte", "lzma last of its mark"])
def test_a_compressed_file_with_one_byte_of_its_mark_wrong_is_none(make, at):
    file = bytearray(make())
    file[at] ^= 0x01

    assert read(bytes(file)).kind == UNKNOWN


def test_a_bzip2_file_that_begins_like_one_and_has_no_block_mark_is_none():
    """tarfile asks for both, the block mark four bytes in."""
    assert read(b"BZh9" + b"\0" * 600).kind == UNKNOWN


@pytest.mark.parametrize("mode", ["w:bz2", "w:xz"])
def test_a_flipper_package_compressed_with_bzip2_or_xz_is_a_flipper_package(tmp_path, mode):
    package = tar_file(tmp_path / "fw.tar.x", "f7-update-x/firmware.dfu", mode=mode)

    assert firmware_file.read_path(package) == FirmwareFile(
        "flipper package", found="a tar archive with firmware.dfu in it")


def test_a_compressed_file_that_holds_no_tar_is_an_archive_that_cannot_be_read(tmp_path):
    assert firmware_file.read_path(written(tmp_path, bzip2_file())) == FirmwareFile(
        "archive", found="an archive that cannot be read")
