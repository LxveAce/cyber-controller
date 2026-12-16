"""Inspect complete Intel HEX and UF2 images in memory, independently of flash jobs."""

from __future__ import annotations

import binascii
import hashlib
import struct
from bisect import bisect_right
from dataclasses import dataclass
from typing import Literal


class ImageError(ValueError):
    """The record is the one-based line or physical block, including a missing next record."""

    def __init__(self, record: int, reason: str):
        self.record = record
        super().__init__(f"Record {record}: {reason}")


@dataclass(frozen=True, slots=True)
class ImageRange:
    start: int
    data: bytes

    @property
    def end(self) -> int:
        """Exclusive upper address."""
        return self.start + len(self.data)


@dataclass(frozen=True, slots=True)
class ImageMap:
    kind: Literal["intel hex", "uf2"]
    ranges: tuple[ImageRange, ...]
    family_id: int | None = None


class _Ranges:
    def __init__(self):
        self.parts: list[ImageRange] = []
        self.occupied: dict[int, int] = {}

    def add(self, record: int, start: int, data: bytes) -> None:
        end = start + len(data)
        if end > 1 << 32:
            raise ImageError(record, "data exceeds the 32-bit address space")

        # A bit per byte in touched pages detects overlaps in input order, even
        # when a later record sorts before the one it overlaps.
        cursor = start
        while cursor < end:
            page, offset = divmod(cursor, 512)
            count = min(end - cursor, 512 - offset)
            mask = ((1 << count) - 1) << offset
            occupied = self.occupied.get(page, 0)
            if occupied & mask:
                raise ImageError(record, "data overlaps an earlier record")
            self.occupied[page] = occupied | mask
            cursor += count
        if data:
            self.parts.append(ImageRange(start, data))

    def finish(self, record: int) -> tuple[ImageRange, ...]:
        if not self.parts:
            raise ImageError(record, "image contains no addressable data")
        self.parts.sort(key=lambda part: part.start)
        ranges = []
        start = self.parts[0].start
        data = bytearray()
        for part in self.parts:
            if part.start != start + len(data):
                ranges.append(ImageRange(start, bytes(data)))
                start = part.start
                data = bytearray()
            data.extend(part.data)
        ranges.append(ImageRange(start, bytes(data)))
        return tuple(ranges)


_HEX_LENGTHS = {1: 0, 2: 2, 3: 4, 4: 2, 5: 4}


def _hex_record(line: bytes, record: int) -> tuple[int, int, bytes]:
    if not line.startswith(b":") or not 11 <= len(line) <= 521:
        raise ImageError(record, "invalid Intel HEX record")
    try:
        raw = binascii.unhexlify(line[1:])
    except binascii.Error:
        raise ImageError(record, "expected pairs of hexadecimal digits") from None
    count, offset, kind = struct.unpack_from(">BHB", raw)
    if count != len(raw) - 5:
        raise ImageError(record, "incorrect byte count")
    if sum(raw) & 0xFF:
        raise ImageError(record, "incorrect Intel HEX checksum")
    if kind != 0 and (offset != 0 or _HEX_LENGTHS.get(kind) != count):
        raise ImageError(record, "invalid record type, address or length")
    return kind, offset, raw[4:-1]


def parse_intel_hex(image: bytes) -> ImageMap:
    """Validate all records through the final EOF. Start addresses add no data."""
    ranges = _Ranges()
    base = 0
    segmented = False
    has_start = False
    lines = image.splitlines()
    for record, line in enumerate(lines, 1):
        kind, offset, data = _hex_record(line, record)
        if kind == 0:
            if segmented and offset + len(data) > 0x10000:
                # Segment offsets wrap within the selected segment.
                split = 0x10000 - offset
                ranges.add(record, base + offset, data[:split])
                ranges.add(record, base, data[split:])
            else:
                ranges.add(record, base + offset, data)
        elif kind == 1:
            if record != len(lines):
                raise ImageError(record + 1, "content after EOF")
            return ImageMap("intel hex", ranges.finish(record))
        elif kind in (2, 4):
            segmented = kind == 2
            base = int.from_bytes(data, "big") << (4 if segmented else 16)
        elif has_start:
            raise ImageError(record, "duplicate start address")
        else:
            has_start = True
    raise ImageError(len(lines) + 1, "missing EOF record")


_UF2_NOT_MAIN_FLASH = 0x0001
_UF2_FAMILY = 0x2000
_UF2_MD5 = 0x4000
_UF2_TAGS = 0x8000
_UF2_FLAGS = _UF2_NOT_MAIN_FLASH | _UF2_FAMILY | _UF2_MD5 | _UF2_TAGS
_UF2_HEADER = struct.Struct("<8I")
_UF2_CHECKSUM = struct.Struct("<II16s")


def _check_tags(block: bytes, pos: int, end: int, record: int) -> None:
    """Each tag includes a four-byte header and starts on a word boundary."""
    while pos < end:
        length = block[pos]
        if block[pos:pos + 4] == bytes(4):
            return
        if length < 4 or pos + length > end:
            raise ImageError(record, "invalid UF2 extension tag length")
        pos += (length + 3) & ~3
    raise ImageError(record, "missing UF2 extension terminator")


def _check_digests(
    ranges: tuple[ImageRange, ...], checks: dict[tuple[int, int, bytes], int]
) -> None:
    # A checksum can cover several blocks in any file order.
    for (start, length, digest), record in checks.items():
        index = bisect_right(ranges, start, key=lambda part: part.start) - 1
        if index < 0 or not length or start + length > ranges[index].end:
            raise ImageError(record, "UF2 checksum covers unmapped data")
        part = ranges[index]
        offset = start - part.start
        data = memoryview(part.data)[offset:offset + length]
        if hashlib.md5(data, usedforsecurity=False).digest() != digest:
            raise ImageError(record, "incorrect UF2 checksum")


def parse_uf2(image: bytes, *, expected_family: int | None = None) -> ImageMap:
    """Check one numbered UF2 image against an optional reference family ID.

    Non-flash blocks count toward completeness but supply no mapped bytes.
    File containers use file offsets and are outside this address space.
    """
    if expected_family is not None and (
        type(expected_family) is not int or not 0 < expected_family < 1 << 32
    ):
        raise ValueError("Expected a nonzero 32-bit family ID")

    ranges = _Ranges()
    seen: set[int] = set()
    checks: dict[tuple[int, int, bytes], int] = {}
    total = None
    family = None
    for pos in range(0, len(image), 512):
        record = pos // 512 + 1
        block = image[pos:pos + 512]
        if len(block) != 512:
            raise ImageError(record, "truncated UF2 block")
        first, second, flags, start, size, number, count, field = _UF2_HEADER.unpack_from(block)
        last = int.from_bytes(block[508:], "little")
        if (first, second, last) != (0x0A324655, 0x9E5D5157, 0x0AB16F30):
            raise ImageError(record, "incorrect UF2 magic")
        if flags & ~_UF2_FLAGS:
            raise ImageError(record, "unsupported UF2 flags")
        end = 508
        if flags & _UF2_MD5:
            end -= _UF2_CHECKSUM.size
            checks.setdefault(_UF2_CHECKSUM.unpack_from(block, end), record)
        if not 1 <= size <= end - 32:
            raise ImageError(record, "invalid UF2 payload size")
        if flags & _UF2_TAGS:
            _check_tags(block, 32 + ((size + 3) & ~3), end, record)
        if total is None:
            total = count
        if count != total or number >= count:
            raise ImageError(record, "invalid UF2 block number or count")
        if number in seen:
            raise ImageError(record, f"duplicate UF2 block number {number}")
        seen.add(number)

        declared = field if flags & _UF2_FAMILY else None
        if declared == 0:
            raise ImageError(record, "zero UF2 family ID")
        if expected_family is not None and declared != expected_family:
            found = "none" if declared is None else f"0x{declared:08x}"
            raise ImageError(record, f"expected UF2 family 0x{expected_family:08x}, found {found}")
        if record == 1:
            family = declared
        elif declared != family:
            raise ImageError(record, "inconsistent UF2 family declarations")
        if not flags & _UF2_NOT_MAIN_FLASH:
            ranges.add(record, start, block[32:32 + size])

    if total is None:
        raise ImageError(1, "empty UF2 image")
    if len(seen) != total:
        missing = next(i for i in range(len(seen) + 1) if i not in seen)
        raise ImageError(len(seen) + 1, f"missing UF2 block number {missing}")
    mapped = ranges.finish(len(seen))
    _check_digests(mapped, checks)
    return ImageMap("uf2", mapped, family)
