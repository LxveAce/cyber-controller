"""What a firmware file is, read from its own bytes.

A build from a firmware's releases is known by its name. A file a person brings has no name the
app can go by. An image for the ESP32 family says what it is in its first bytes: which chip it
was built for, and whether it is a whole flash or an app alone. The image an ESP8266 starts
from is known by its layout. This module reads that and nothing else of the file. It starts no
tool and asks no board.

The layout is esptool's and ESP-IDF's:

- Every image begins with eight bytes, the first of them 0xE9, the second the number of its
  segments. An image of the ESP32 family goes on with sixteen more, and the chip's number is
  the two bytes at 12 (esptool 5.3.0, ``bin_image.py``: ``load_common_header`` and
  ``EXTENDED_HEADER_STRUCT_FMT``). The last of the sixteen is 0 or 1, and esptool takes no other.
- An app begins its first segment with ``esp_app_desc_t``: the word 0xABCD5432, and 16 and 48
  bytes after it the app's version and the name of its project, 32 bytes each (esptool,
  ``cmds.py``, ``APP_DESC_STRUCT_FMT``). The segment's own eight bytes come before it, so the
  word is 32 bytes into the file.
- A whole image carries its partition table 0x8000 in, and its bootloader where that chip's
  bootloader lies: at 0x0, 0x1000 or 0x2000 (``flash_core._bootloader_offset``).
- The image the ROM of an ESP8266 loads has no more header than the eight bytes. Its segments
  follow, each behind its load address and its length, and after the last one the checksum:
  0xEF and every byte of every segment, XORed, in the last byte of a block of sixteen
  (``ESP8266ROMFirmwareImage``, ``read_checksum``). esptool finds nothing unusual in a segment
  that is loaded from 0x3FFE0000 to 0x40200000 and holds 65536 bytes at most
  (``warn_if_unusual_segment``). An image that a bootloader of the chip loads is another
  thing: it begins with 0xEA (``ESP8266V2FirmwareImage``), or with 0xE9 and segments that are
  mapped from flash, above that range (``ESP8266V3FirmwareImage``). It lies behind its
  bootloader, and at the start of the flash it would replace it.
- A partition table is records of 32 bytes that begin with AA 50: a type, a subtype, where the
  partition begins, how large it is, and its name (ESP-IDF, ``gen_esp32part.py``,
  ``STRUCT_FORMAT``). An app is type 0. Its subtype is 0 for the factory app and 0x10 and up
  for the slots that are updated over the air. The data partition of subtype 0 says which slot
  is started. After the records stands a record that begins EB EB and holds their MD5, unless
  the table was made without one, and then a record of 0xFF that ends the table
  (``to_binary``, ``from_binary``). The bootloader starts from no table that fails either,
  or that has a partition past the flash (ESP-IDF, ``esp_partition_table_verify``).
- A file in Intel HEX form is text. Each of its lines is a record: a colon, then pairs of
  hexadecimal digits, five pairs at least (intelhex 2.3.0, ``_decode_record``). The records
  carry the addresses their bytes go to. esptool turns a file that begins with a colon and
  loads as Intel HEX into binary pieces, and writes each at its own address, whatever address
  it was handed with the file (esptool 5.3.0, ``bin_image.py``, ``intel_hex_to_bin``).

The tools that are not esptool take files of their own kinds:

- A UF2 file is blocks of 512 bytes. Each begins with the words 0x0A324655 and 0x9E5D5157 and
  ends with 0x0AB16F30. The word 28 bytes in is the board family's number where the flag
  0x00002000 is set in the word 8 bytes in, and a size or zero where it is not (microsoft/uf2,
  ``README.md``, and esptool 5.3.0, ``uf2_writer.py``).
- A DfuSe file begins with ``DfuSe`` and the version 1, and ends with sixteen bytes: four words
  of two bytes, the letters ``UFD``, the number 16, and a CRC (dfu-util, ``dfuse-pack.py``).
- A package of Nordic's DFU is a zip that holds ``manifest.json`` (adafruit-nrfutil,
  ``package.py``).
- An update package of the Flipper Zero is a tar, most often compressed, that holds a file
  called ``firmware.dfu`` (``qflipper_tool.extract_firmware_dfu``).
- A zip begins with ``PK`` and 3 4, or 5 6 when it is empty. A tar has ``ustar`` 257 bytes in.
  A gzip file begins with 0x1F 0x8B (Python 3.12, ``zipfile``, ``tarfile`` and ``gzip``). A
  bzip2 file begins with ``BZh`` and has ``1AY&SY`` four bytes in. An xz file begins with
  0xFD and ``7zXZ``, and one of the legacy lzma kind with 5D 00 00 80 (``tarfile.py``,
  ``getcomptype``, which opens each of them as a tar; ``lzma.py`` names the two kinds).
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import tarfile
import zipfile
import zlib
from typing import List, NamedTuple, Optional, Union

from src.core import flash_core, qflipper_tool

#: Bootloader, partition table and app in one file. It is written from the start of the flash.
WHOLE = "whole image"
#: An app alone. It is written into the board's app partition.
APP = "app"
#: A partition table alone.
PARTITIONS = "partition table"
#: The image the ROM of an ESP8266 loads. It is written from the start of the flash.
ESP8266_IMAGE = "esp8266 image"
#: Text in Intel HEX form. It says itself where its bytes go, so the app writes none.
INTEL_HEX = "intel hex"
#: A file for the UF2 bootloader of a board, which is copied to the drive the board shows.
UF2 = "uf2"
#: A DfuSe file, which dfu-util writes.
DFUSE = "dfuse"
#: A package of Nordic's DFU, which nrfutil writes.
NRF_DFU_PACKAGE = "nrf dfu package"
#: An update package of the Flipper Zero, whose firmware qFlipper writes.
FLIPPER_PACKAGE = "flipper package"
#: Any other zip or tar, and a file compressed with gzip, bzip2 or xz.
ARCHIVE = "archive"
#: Not known for what it is.
UNKNOWN = "unknown"

#: The number an image header carries for each chip, with the id esptool takes after ``--chip``
#: (esptool 5.3.0, ``targets/*.py``, ``IMAGE_CHIP_ID``).
CHIP_BY_NUMBER = {0: "esp32", 2: "esp32s2", 5: "esp32c3", 9: "esp32s3", 12: "esp32c2",
                  13: "esp32c6", 16: "esp32h2", 18: "esp32p4", 20: "esp32c61", 23: "esp32c5",
                  25: "esp32h21", 28: "esp32h4", 31: "esp32e22", 32: "esp32s31"}

_IMAGE_MAGIC = 0xE9
_HEADER_BYTES = 24
_MOST_SEGMENTS = 16
_APP_MARK = 0xABCD5432
#: The header, then the eight bytes that begin the first segment.
_APP_MARK_AT = _HEADER_BYTES + 8
_VERSION_AT, _PROJECT_AT, _NAME_BYTES = _APP_MARK_AT + 16, _APP_MARK_AT + 48, 32

#: Where the ROM of an ESP8266 loads a segment, and how many bytes one holds at most.
_ROM_LOADS_FROM, _ROM_LOADS_TO, _ROM_SEGMENT_MOST = 0x3FFE0000, 0x40200000, 0x10000
_CHECKSUM_BEGINS = 0xEF
#: The first byte of an image that a bootloader of an ESP8266 loads.
_BEHIND_A_BOOTLOADER = 0xEA

#: How much of a file has to be read to say what it is: the longest image the ROM of an ESP8266
#: loads, with its eight bytes of header, sixteen segments behind eight bytes each, and the
#: eight bytes its checksum ends. A whole image has its partition table well before that.
HEAD = 8 + _MOST_SEGMENTS * (8 + _ROM_SEGMENT_MOST) + 8

_RECORD_BYTES = 32
_APP, _DATA = 0x00, 0x01
_FACTORY, _FIRST_SLOT, _LAST_SLOT = 0x00, 0x10, 0x1F
_WHICH_SLOT = 0x00
#: What begins the record that holds the MD5 of a table's records, in its second half, and the
#: record that ends a table (``gen_esp32part.py``, ``MD5_PARTITION_BEGIN`` and ``from_binary``).
_MD5_MARK, _END_OF_TABLE = b"\xeb\xeb", b"\xff" * _RECORD_BYTES
#: How long the data is that says which slot a board starts (``gen_esp32part.py``: "otadata
#: partition must have size = 0x2000").
SLOT_DATA_BYTES = 0x2000

#: A first line that has the form of a record of Intel HEX. esptool reads such a file as text,
#: so a line ends at CR or LF. This takes more files than esptool turns into pieces: esptool
#: also asks each record for its length, its type and its checksum, and every line for a record.
_HEX_RECORD = re.compile(rb":(?:[0-9A-Fa-f]{2}){5,}(?=[\r\n]|\Z)")

_UF2_BLOCK = 512
_UF2_MARKS = (0x0A324655, 0x9E5D5157)
_UF2_LAST_MARK = 0x0AB16F30
_UF2_FAMILY_PRESENT = 0x00002000
_DFUSE_START = b"DfuSe\x01"
_DFUSE_END_BYTES = 16
_NRF_MANIFEST = "manifest.json"
_ZIP_STARTS = (b"PK\x03\x04", b"PK\x05\x06")
_GZIP_START = b"\x1f\x8b"
_TAR_MARK, _TAR_MARK_AT = b"ustar", 257
_BZIP2_START, _BZIP2_BLOCK, _BZIP2_BLOCK_AT = b"BZh", b"1AY&SY", 4
#: The starts of an xz file, and of a file of the legacy lzma kind, as a compressed file is told
#: by them, and what each is.
_LZMA_STARTS = {b"\xfd7zXZ": "an xz file", b"\x5d\x00\x00\x80": "a legacy lzma file"}


class FirmwareFile(NamedTuple):
    """What a file says it is."""

    kind: str
    #: The chip the image was built for, as esptool names it after ``--chip``. Empty when the
    #: file names none, or names one by a number this app does not know. A chip is taken
    #: from a header only where a second sign says the file is an image of the ESP32 family:
    #: the mark of an app, or a partition table behind a bootloader. An image for an ESP8266
    #: begins with the same byte, and has the length of its first segment where the number is.
    #: It carries no number, and is known for an ESP8266's by its whole layout.
    chip: str = ""
    #: What an app says of itself, where it does.
    project: str = ""
    version: str = ""
    #: For a file the app writes nowhere by itself, or whose chip is not known: what was found
    #: in it.
    found: str = ""


def _chip_number_at(head: bytes, at: int) -> Optional[int]:
    """The chip's number in the image header that begins *at*, or None when no header of the
    ESP32 family begins there."""
    header = head[at:at + _HEADER_BYTES]
    if len(header) < _HEADER_BYTES or header[0] != _IMAGE_MAGIC:
        return None
    if not 1 <= header[1] <= _MOST_SEGMENTS or header[23] not in (0, 1):
        return None
    return struct.unpack_from("<H", header, 12)[0]


def _text(field: bytes) -> str:
    """A name as a file holds it: what stands before the first zero byte, as far as it is
    plain text. It is shown to a person, so nothing else is let through."""
    text = field.split(b"\x00", 1)[0].decode("ascii", "replace")
    return "".join(letter for letter in text
                   if letter.isprintable() and letter != "\ufffd").strip()


def shown_partition(name: str) -> str:
    """A table name inside quotation marks, with boundaries and hidden bytes visible."""
    shown = []
    for sign in name:
        if sign in ('"', "\\"):
            shown.append("\\" + sign)
        elif sign.isprintable():
            shown.append(sign)
        else:
            code = ord(sign)
            if 0xDC80 <= code <= 0xDCFF:
                code -= 0xDC00  # A byte that was not UTF-8, kept by surrogateescape.
            if code <= 0xFF:
                shown.append(f"\\x{code:02x}")
            elif code <= 0xFFFF:
                shown.append(f"\\u{code:04x}")
            else:
                shown.append(f"\\U{code:08x}")
    return '"' + "".join(shown) + '"'


def _partition_name(field: bytes) -> str:
    """Keep a table name through its first zero, including bytes needing visible escapes."""
    return field.split(b"\x00", 1)[0].decode("utf-8", "surrogateescape")


def _said(head: bytes, at: int) -> str:
    """A name an app gives of itself, in the 32 bytes that begin *at*."""
    return _text(head[at:at + _NAME_BYTES])


def _is_loaded_by_the_rom_of_an_esp8266(head: bytes) -> bool:
    """Whether *head* begins with an image the ROM of an ESP8266 loads, by its whole layout:
    0xE9, one to sixteen segments, each of them one esptool finds nothing unusual in and whole
    in the file, and after them the checksum, which has to match.

    The first byte says too little. An image of the ESP32 family begins with it too, and has
    its pins where the first load address stands here. An image for an ESP8266 that a
    bootloader loads can begin with it as well, and its first segment is mapped from flash."""
    if len(head) < 8 or head[0] != _IMAGE_MAGIC or not 1 <= head[1] <= _MOST_SEGMENTS:
        return False
    at, checksum = 8, _CHECKSUM_BEGINS
    for _segment in range(head[1]):
        if len(head) < at + 8:
            return False
        address, length = struct.unpack_from("<II", head, at)
        at += 8
        if not _ROM_LOADS_FROM <= address <= _ROM_LOADS_TO or length > _ROM_SEGMENT_MOST:
            return False
        for byte in head[at:at + length]:
            checksum ^= byte
        at += length
    # A segment that runs past the end of the file leaves no checksum to find there.
    at += 15 - at % 16
    return len(head) > at and head[at] == checksum


def read(head: bytes) -> FirmwareFile:
    """Say what the file is whose first ``HEAD`` bytes are *head*. A shorter file is read as
    far as it goes. Nothing in a file makes this fail: what cannot be read is not known."""
    head = bytes(head)
    if _HEX_RECORD.match(head):
        return FirmwareFile(INTEL_HEX, found="text in Intel HEX form, which carries the "
                                             "addresses its bytes go to")
    if (len(head) >= _UF2_BLOCK and struct.unpack_from("<2I", head) == _UF2_MARKS
            and struct.unpack_from("<I", head, _UF2_BLOCK - 4)[0] == _UF2_LAST_MARK):
        flags, family = struct.unpack_from("<I", head, 8)[0], struct.unpack_from("<I", head, 28)[0]
        return FirmwareFile(UF2, found="the marks of a UF2 block at its start" + (
            f", for the family {family:#010x}" if flags & _UF2_FAMILY_PRESENT else ""))
    if head.startswith(_ZIP_STARTS):
        return FirmwareFile(ARCHIVE, found="the start of a zip archive")
    if head.startswith(_GZIP_START):
        return FirmwareFile(ARCHIVE, found="the start of a gzip file")
    if head.startswith(_BZIP2_START) and head[_BZIP2_BLOCK_AT:].startswith(_BZIP2_BLOCK):
        return FirmwareFile(ARCHIVE, found="the start of a bzip2 file")
    for start, compressed in _LZMA_STARTS.items():
        if head.startswith(start):
            return FirmwareFile(ARCHIVE, found=f"the start of {compressed}")
    if head[:2] == b"\xaa\x50":
        return FirmwareFile(PARTITIONS, found="a partition table by itself")
    if _is_loaded_by_the_rom_of_an_esp8266(head):
        return FirmwareFile(ESP8266_IMAGE, "esp8266")
    if head[:1] == bytes([_BEHIND_A_BOOTLOADER]):
        return FirmwareFile(UNKNOWN, found="a first byte of 0xEA, which begins an image that a "
                                           "bootloader of an ESP8266 loads and the chip itself "
                                           "does not")
    number = _chip_number_at(head, 0)
    if number is not None and len(head) >= _APP_MARK_AT + 4 and (
            struct.unpack_from("<I", head, _APP_MARK_AT)[0] == _APP_MARK):
        chip = CHIP_BY_NUMBER.get(number, "")
        return FirmwareFile(APP, chip, _said(head, _PROJECT_AT), _said(head, _VERSION_AT),
                            "" if chip else f"an app for a chip with the number {number}, "
                                            "which this app does not know")
    bounds = flash_core._partition_bounds(head)
    if bounds.end is not None or bounds.invalid_table:
        for at in (0x0, 0x1000, 0x2000):
            found = _chip_number_at(head, at)
            chip = "" if found is None else CHIP_BY_NUMBER.get(found, "")
            if chip and int(flash_core._bootloader_offset(chip), 16) == at:
                return FirmwareFile(WHOLE, chip)
        return FirmwareFile(UNKNOWN, found="a partition table, and no bootloader where the "
                                           "bootloader of any chip this app knows lies")
    if number is not None:
        return FirmwareFile(UNKNOWN,
                            found="an image with no app in it and no partition table after it: "
                                  "a bootloader alone, or an image that was not made with ESP-IDF")
    # Asked last, so that bytes inside an image are never taken for the mark of a tar.
    if head[_TAR_MARK_AT:_TAR_MARK_AT + len(_TAR_MARK)] == _TAR_MARK:
        return FirmwareFile(ARCHIVE, found="the start of a tar archive")
    return FirmwareFile(UNKNOWN, found="no image of the ESP32 family at its start, and no "
                                       "partition table")


def read_path(path) -> FirmwareFile:
    """Say what the file at *path* is. Besides what ``read`` sees in a head, this knows a DfuSe
    file, whose end says that it is one, and a package, which is an archive known by what it
    holds. Nothing in a file makes this fail. A file that cannot be read raises ``OSError``:
    it is no file of any kind, and a raw binary has no mark that would tell it from one."""
    with open(path, "rb") as file:
        head = file.read(HEAD)
        file.seek(max(file.seek(0, os.SEEK_END) - _DFUSE_END_BYTES, 0))
        end = file.read()
    if head.startswith(_DFUSE_START) and len(end) == _DFUSE_END_BYTES and (
            end[8:11] == b"UFD" and end[11] == _DFUSE_END_BYTES):
        return FirmwareFile(DFUSE, found="the start and the end of a DfuSe file")
    what = read(head)
    if what.kind != ARCHIVE:
        return what
    try:
        if head.startswith(_ZIP_STARTS):
            with zipfile.ZipFile(path) as archive:
                if _NRF_MANIFEST in archive.namelist():
                    return FirmwareFile(NRF_DFU_PACKAGE,
                                        found=f"a zip archive with {_NRF_MANIFEST} in it")
            return FirmwareFile(ARCHIVE, found=f"a zip archive with no {_NRF_MANIFEST} in it")
        with tarfile.open(path) as archive:
            members = archive.getmembers()
    except (OSError, EOFError, zlib.error, tarfile.TarError, zipfile.BadZipFile):
        return FirmwareFile(ARCHIVE, found="an archive that cannot be read")
    firmware = qflipper_tool._BUNDLE_FIRMWARE
    if any(member.isfile() and os.path.basename(member.name) == firmware for member in members):
        return FirmwareFile(FLIPPER_PACKAGE, found=f"a tar archive with {firmware} in it")
    return FirmwareFile(ARCHIVE, found=f"a tar archive with no {firmware} in it")


class Partition(NamedTuple):
    """One record of a partition table."""

    name: str
    type: int
    subtype: int
    offset: int
    size: int


def partitions(table: bytes) -> List[Partition]:
    """The records of the partition table that begins at the start of *table*, up to the first
    that is none. Nothing in the bytes makes this fail: what is no table has no records."""
    return [Partition(_partition_name(record.name), record.type, record.subtype,
                      record.offset, record.size)
            for record in flash_core._table_records(bytes(table))]


class AppPlace(NamedTuple):
    """Where an app that is written alone goes on a board, by the board's own table."""

    #: The partition the app is written into.
    name: str
    offset: int
    size: int
    #: Where the data lies that says which slot the board starts, or None when the table has
    #: no such partition. That data is ``SLOT_DATA_BYTES`` long.
    which_slot: Optional[int]


class NoPlace(NamedTuple):
    """Why a board's table gives an app no place. The words are for the person, and go on a
    sentence about the board."""

    why: str


def _wrong_end(table: bytes, records: int) -> str:
    """What is wrong with the way a table of *records* records ends, or "" when it ends as
    ESP-IDF's own tool ends one and reads one (``gen_esp32part.py``, ``to_binary`` and
    ``from_binary``): with the MD5 of its records where a record for that follows them, and
    then the end mark. The bootloader does not start from a table that ends another way."""
    at = records * _RECORD_BYTES
    if table[at:at + 2] == _MD5_MARK:
        md5 = hashlib.md5(table[:at], usedforsecurity=False).digest()
        if table[at + _RECORD_BYTES // 2:at + _RECORD_BYTES] != md5:
            return "its partition table does not match the checksum that stands after it"
        at += _RECORD_BYTES
    if table[at:at + _RECORD_BYTES] != _END_OF_TABLE:
        return "its partition table has no end mark"
    return ""


def app_place(table: bytes, flash_bytes: Optional[int] = None) -> Union[AppPlace, NoPlace]:
    """Where an app goes by a board's partition table, or why that table gives it no place.
    *flash_bytes* is the size of the board's flash, where the board said it.

    It is the factory app where the table has one, and the lowest slot where it has none. That
    is what the bootloader starts when the data that says which slot to start is empty
    (ESP-IDF, "OTA Data Partition": "the factory app if it is present in the partition table",
    and else "the first available OTA slot"). A board that was last updated over the air starts
    another slot. So an app that is written here is written together with that data emptied,
    and ``which_slot`` says where it lies.

    The table is what a board holds, and it gives a place only when the board itself would
    start from it: it ends as a table does, the partitions the app would use can be
    partitions, the data for the slot is as long as it always is, and no partition reaches
    past the flash. So no number of the board's is taken for a place or a length before then.
    The partitions the app writes begin at the start of a sector. No other occupied interval
    overlaps the app or slot-data erase interval.
    """
    records = partitions(table)
    if not records:
        return NoPlace("there is no partition table on it")
    wrong = _wrong_end(table, len(records))
    if wrong:
        return NoPlace(wrong)
    roles = {}
    for record in records:
        role = (record.type, record.subtype)
        if not ((record.type == _APP and (record.subtype == _FACTORY
                 or _FIRST_SLOT <= record.subtype <= _LAST_SLOT))
                or role == (_DATA, _WHICH_SLOT)):
            continue
        first = roles.get(role)
        if first is not None:
            return NoPlace(f"the partitions {shown_partition(first.name)} and "
                           f"{shown_partition(record.name)} of its table "
                           "both claim the same boot role")
        roles[role] = record
    apps = [record for record in records if record.type == _APP and (
        record.subtype == _FACTORY or _FIRST_SLOT <= record.subtype <= _LAST_SLOT)]
    if not apps:
        return NoPlace("its partition table has no partition for an app")
    place = min(apps, key=lambda record: record.subtype)
    which = next((record for record in records
                  if record.type == _DATA and record.subtype == _WHICH_SLOT), None)
    for used in filter(None, (place, which)):
        if used.offset < flash_core._PARTITIONS_FROM or used.size == 0:
            return NoPlace(f"the partition {shown_partition(used.name)} of its table is said "
                           "to begin at "
                           f"{hex(used.offset)} and to hold {used.size} bytes, and a partition "
                           f"begins at {hex(flash_core._PARTITIONS_FROM)} or later and holds "
                           "something")
        if used.offset % flash_core.SECTOR_BYTES:
            return NoPlace(f"the partition {shown_partition(used.name)} of its table is said "
                           "to begin at "
                           f"{hex(used.offset)}, inside a sector of "
                           f"{hex(flash_core.SECTOR_BYTES)} bytes, and a write there would erase "
                           "what lies before the partition in that sector")
    if which and which.size != SLOT_DATA_BYTES:
        return NoPlace(f"the partition {shown_partition(which.name)} of its table, "
                       "which says which slot is "
                       f"started, is said to hold {which.size} bytes, and it always holds "
                       f"{SLOT_DATA_BYTES}")
    for record in records:
        bounds = flash_core._record_bounds(
            record.type, record.subtype, record.offset, record.size)
        if bounds == flash_core._RecordBounds.EMPTY:
            return NoPlace(f"the partition {shown_partition(record.name)} of its table is said "
                           "to hold 0 bytes")
        if bounds == flash_core._RecordBounds.OUTSIDE:
            return NoPlace(f"the partition {shown_partition(record.name)} of its table "
                           "reaches past the flash "
                           "address range")
        if bounds in (flash_core._RecordBounds.BAD_SPECIAL, flash_core._RecordBounds.EARLY):
            return NoPlace(f"the partition {shown_partition(record.name)} of its table "
                           "has invalid bounds before "
                           "0x9000")
    sector = flash_core.SECTOR_BYTES
    erased_to = -(-(place.offset + place.size) // sector) * sector
    for other in records:
        if other is not place and erased_to - sector <= other.offset < erased_to:
            return NoPlace(f"the partition {shown_partition(other.name)} of its table is said "
                           "to begin at "
                           f"{hex(other.offset)}, inside the last sector of the partition "
                           f"{shown_partition(place.name)}, and a write into "
                           f"{shown_partition(place.name)} would erase the start "
                           f"of {shown_partition(other.name)}")
        if (other is not place and other.offset < erased_to
                and place.offset < other.offset + other.size):
            return NoPlace(f"the partition {shown_partition(other.name)} of its table "
                           "overlaps the erase of the "
                           f"partition {shown_partition(place.name)}")
    if which:
        slot_end = which.offset + SLOT_DATA_BYTES
        for other in records:
            if (other is not which and other.offset < slot_end
                    and which.offset < other.offset + other.size):
                return NoPlace(f"the partition {shown_partition(other.name)} of its table "
                               "overlaps the erase of "
                               f"the partition {shown_partition(which.name)}")
    end = max(record.offset + record.size for record in records)
    if flash_bytes and end > flash_bytes:
        return NoPlace(f"its partition table reaches {end} bytes into the flash, and the flash "
                       f"has {flash_bytes}")
    return AppPlace(place.name, place.offset, place.size, which.offset if which else None)
