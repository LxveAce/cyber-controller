"""Files for the tools that are not esptool, each built from its layout.

A UF2 block by the table of microsoft/uf2's README, a DfuSe file as dfu-util's dfuse-pack.py
packs one, a package of Nordic's DFU as adafruit-nrfutil's package.py makes one, a Flipper
package as qflipper_tool.extract_firmware_dfu reads one, and Intel HEX text by intelhex's
``_decode_record``. They know nothing of the code they are held against.
"""
from __future__ import annotations

import io
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path

UF2_MARKS = (0x0A324655, 0x9E5D5157)
UF2_LAST_MARK = 0x0AB16F30
UF2_FAMILY_PRESENT = 0x00002000
#: A board family's number. It is told as a number and held against nothing.
FAMILY_ID = 0x12345678
#: Two records of Intel HEX: eight bytes of data at 0, and the end of the file.
INTEL_HEX = b":080000000102030405060708D4\r\n:00000001FF\r\n"


def uf2_block(number=0, total=2, *, flags=UF2_FAMILY_PRESENT, field=FAMILY_ID,
              marks=UF2_MARKS, last=UF2_LAST_MARK) -> bytes:
    """One block of 512 bytes: eight words, 476 bytes of data padded with zeros, the last mark."""
    words = struct.pack("<8I", *marks, flags, 0x2000 + 256 * number, 256, number, total, field)
    return words + bytes(range(256)).ljust(476, b"\0") + struct.pack("<I", last)


def uf2_file(**block) -> bytes:
    return uf2_block(0, **block) + uf2_block(1)


def dfuse_file(*, prefix=b"DfuSe", version=1, ufd=b"UFD", body=bytes(range(256)) * 8) -> bytes:
    """A DfuSe file with one target of one element, as dfuse-pack.py builds one."""
    element = struct.pack("<2I", 0x08000000, len(body)) + body
    target = struct.pack("<6sBI255s2I", b"Target", 0, 1, b"ST...", len(element), 1) + element
    data = struct.pack("<5sBIB", prefix, version, 11 + len(target) + 16, 1) + target
    data += struct.pack("<4H3sB", 0, 0xDF11, 0x0483, 0x011A, ufd, 16)
    crc = 0xFFFFFFFF & -zlib.crc32(data) - 1
    return data + struct.pack("<I", crc)


def zip_file(path, *names) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, b"{}" if name.endswith(".json") else b"\x5a" * 64)
    return Path(path)


def tar_file(path, *names, mode="w:gz") -> Path:
    with tarfile.open(path, mode) as archive:
        for name in names:
            data = dfuse_file() if name.endswith(".dfu") else b"manifest"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return Path(path)


def nrf_package(path) -> Path:
    return zip_file(path, "manifest.json", "app.bin", "app.dat")


def flipper_package(path) -> Path:
    return tar_file(path, "f7-update-x/firmware.dfu", "f7-update-x/update.fuf")
