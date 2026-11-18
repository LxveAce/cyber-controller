"""What a firmware file is, read from its own bytes (``src/core/firmware_file.py``).

Every file here is made by the test, from the layout of an image: the builders of
``tests/esp_image_vectors.py`` write the header, the segments and the partition table byte by
byte and know nothing of the code they are held against. No firmware is downloaded, no tool is
started and no board is asked.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

from src.core import firmware_file, flash_core
from src.core.firmware_file import APP, PARTITIONS, UNKNOWN, WHOLE, FirmwareFile
from tests.esp_image_vectors import (
    MIB,
    PARTITION_TABLE_OFFSET,
    VectorPartition,
    app_descriptor,
    arduino_esp8266_bytes,
    binary_partition_table,
    esp8266_rom_image_bytes,
    esp_image_bytes,
    merged_image_bytes,
)

FAMILY = sorted(firmware_file.CHIP_BY_NUMBER.items())


def app(number: int, **said) -> bytes:
    return esp_image_bytes(kind="app", chip_id=number, flash_size_code=2,
                           first_segment=app_descriptor(**said) if said else None)


def whole(number: int, bootloader_at: int) -> bytes:
    """A bootloader for the chip with *number* at *bootloader_at*, a partition table 0x8000 in,
    and an app after it."""
    bootloader = esp_image_bytes(kind="bootloader", chip_id=number, flash_size_code=2)
    image = bytearray(b"\xff" * 0x10000)
    image[bootloader_at:bootloader_at + len(bootloader)] = bootloader
    table = binary_partition_table(4 * MIB)
    image[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + len(table)] = table
    return bytes(image) + app(number)


def read(file: bytes) -> FirmwareFile:
    return firmware_file.read(file[:firmware_file.HEAD])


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


def test_a_table_with_no_bootloader_before_it_is_not_known():
    image = bytearray(b"\xff" * 0x10000)
    table = binary_partition_table(4 * MIB)
    image[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + len(table)] = table

    assert read(bytes(image)).kind == UNKNOWN


# -- an app ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("number, chip", FAMILY)
def test_an_app_is_known_by_its_mark_and_says_its_chip(number, chip):
    assert read(app(number, project=b"marauder", version=b"v1.4.6")) == FirmwareFile(
        APP, chip, "marauder", "v1.4.6")


def test_an_app_for_a_chip_this_app_does_not_know_is_still_an_app():
    answer = read(app(77))

    assert (answer.kind, answer.chip) == (APP, "")
    assert answer.found == ("an app for a chip with the number 77, which this app does not know")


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
    {1: 0}, {1: 17}, {23: 2}, {23: 0xFF}, {0: 0xEA},
], ids=["no segments", "seventeen segments", "a hash byte of 2", "a hash byte of 255",
        "another first byte"])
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

def test_every_chip_number_is_the_one_esptool_has():
    targets = pytest.importorskip("esptool.targets")
    theirs = {loader.IMAGE_CHIP_ID: loader.CHIP_NAME.replace("-", "").lower()
              for loader in vars(targets).values()
              if isinstance(loader, type) and getattr(loader, "IMAGE_CHIP_ID", None) is not None}

    assert len(theirs) >= 14, "esptool's families were not found"
    assert firmware_file.CHIP_BY_NUMBER == theirs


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
    assert firmware_file.app_place(no_table) is None


def test_a_table_is_read_up_to_its_first_record_that_is_none():
    cut = FACTORY_ONLY[:64] + b"\xff" * 32 + FACTORY_ONLY[64:]

    assert [record.name for record in firmware_file.partitions(cut)] == ["nvs", "phy_init"]


def test_a_table_that_ends_with_its_last_record_is_read_whole():
    assert [record.name for record in firmware_file.partitions(FACTORY_ONLY[:4 * 32])] == [
        "nvs", "phy_init", "factory", "storage"]


def test_a_name_that_fills_its_sixteen_bytes_is_read_whole():
    full = table(VectorPartition("abcdefghijklmnop", 0, 0, 0x10000, 0x100000))

    assert firmware_file.partitions(full)[0].name == "abcdefghijklmnop"


def test_a_name_in_a_table_is_shown_as_plain_text():
    raw = bytearray(FACTORY_ONLY)
    raw[12:28] = b"n\x1b[2Jvs\xff".ljust(16, b"\x00")

    assert firmware_file.partitions(bytes(raw))[0].name == "n[2Jvs"


def test_an_app_goes_into_the_factory_partition_where_the_table_has_one():
    assert firmware_file.app_place(FACTORY_ONLY) == firmware_file.AppPlace(
        "factory", 0x10000, 0x2D0000, None)


def test_an_app_goes_into_the_first_slot_where_the_table_has_no_factory_partition():
    """And the answer says where the data lies that says which slot is started."""
    assert firmware_file.app_place(TWO_SLOTS) == firmware_file.AppPlace(
        "ota_0", 0x20000, 0x2A0000, (0xF000, 0x2000))


def test_the_factory_partition_is_the_place_also_where_the_table_has_slots():
    both = table(VectorPartition("otadata", 1, 0, 0xD000, 0x2000),
                 VectorPartition("ota_1", 0, 0x11, 0x210000, 0x100000),
                 VectorPartition("ota_0", 0, 0x10, 0x110000, 0x100000),
                 VectorPartition("factory", 0, 0, 0x10000, 0x100000))

    assert firmware_file.app_place(both) == firmware_file.AppPlace(
        "factory", 0x10000, 0x100000, (0xD000, 0x2000))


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
    assert firmware_file.app_place(table(*entries)) is None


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
