"""What a firmware file is, read from its own bytes.

A build from a firmware's releases is known by its name. A file a person brings has no name the
app can go by. An image for the ESP32 family says what it is in its first bytes: which chip it
was built for, and whether it is a whole flash or an app alone. This module reads that and
nothing else of the file. It starts no tool and asks no board.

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
- A partition table is records of 32 bytes that begin with AA 50: a type, a subtype, where the
  partition begins, how large it is, and its name (ESP-IDF, ``gen_esp32part.py``,
  ``STRUCT_FORMAT``). An app is type 0. Its subtype is 0 for the factory app and 0x10 and up
  for the slots that are updated over the air. The data partition of subtype 0 says which slot
  is started.
"""

from __future__ import annotations

import struct
from typing import NamedTuple, Optional

from src.core import flash_core

#: Bootloader, partition table and app in one file. It is written from the start of the flash.
WHOLE = "whole image"
#: An app alone. It is written into the board's app partition.
APP = "app"
#: A partition table alone.
PARTITIONS = "partition table"
#: Not known for what it is.
UNKNOWN = "unknown"

#: How much of a file has to be read to say what it is.
HEAD = flash_core.MERGED_IMAGE_HEAD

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


class FirmwareFile(NamedTuple):
    """What a file says it is."""

    kind: str
    #: The chip the image was built for, as esptool names it after ``--chip``. Empty when the
    #: file names none, or names one by a number this app does not know.
    chip: str = ""
    #: What an app says of itself, where it does.
    project: str = ""
    version: str = ""
    #: For a file that is not known for what it is, or whose chip is not: what was found in it.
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


def _said(head: bytes, at: int) -> str:
    """A name an app gives of itself: what stands before the first zero byte, as far as it is
    plain text. It is shown to a person, so nothing else is let through."""
    text = head[at:at + _NAME_BYTES].split(b"\x00", 1)[0].decode("ascii", "replace")
    return "".join(letter for letter in text if letter.isprintable() and letter != "�").strip()


def read(head: bytes) -> FirmwareFile:
    """Say what the file is whose first ``HEAD`` bytes are *head*. A shorter file is read as
    far as it goes. Nothing in a file makes this fail: what cannot be read is not known."""
    head = bytes(head)
    if head[:2] == b"\xaa\x50":
        return FirmwareFile(PARTITIONS, found="a partition table by itself")
    number = _chip_number_at(head, 0)
    if number is not None and len(head) >= _APP_MARK_AT + 4 and (
            struct.unpack_from("<I", head, _APP_MARK_AT)[0] == _APP_MARK):
        chip = CHIP_BY_NUMBER.get(number, "")
        return FirmwareFile(APP, chip, _said(head, _PROJECT_AT), _said(head, _VERSION_AT),
                            "" if chip else f"an app for a chip with the number {number}, "
                                            "which this app does not know")
    if flash_core.partitions_end(head) is not None:
        for at in (0x0, 0x1000, 0x2000):
            found = _chip_number_at(head, at)
            chip = "" if found is None else CHIP_BY_NUMBER.get(found, "")
            if chip and int(flash_core._bootloader_offset(chip), 16) == at:
                return FirmwareFile(WHOLE, chip)
        return FirmwareFile(UNKNOWN, found="a partition table, and no bootloader where the "
                                           "bootloader of any chip this app knows lies")
    if number is not None:
        return FirmwareFile(UNKNOWN, CHIP_BY_NUMBER.get(number, ""),
                            found="an image with no app in it and no partition table after it: "
                                  "a bootloader alone, or an image that was not made with ESP-IDF")
    return FirmwareFile(UNKNOWN, found="no image of the ESP32 family at its start, and no "
                                       "partition table")
