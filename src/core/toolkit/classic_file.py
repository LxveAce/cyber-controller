"""Read and write classic PCAP streams without decoding packet payloads."""

from __future__ import annotations

import shutil
import struct
from dataclasses import dataclass
from tempfile import SpooledTemporaryFile
from typing import BinaryIO, Iterable, Iterator

MAX_RECORD_BYTES = 16 * 1024 * 1024
_MAGIC = {
    ("little", "us"): b"\xd4\xc3\xb2\xa1",
    ("big", "us"): b"\xa1\xb2\xc3\xd4",
    ("little", "ns"): b"\x4d\x3c\xb2\xa1",
    ("big", "ns"): b"\xa1\xb2\x3c\x4d",
}


class ClassicFileError(ValueError):
    """The stream cannot be represented as a valid classic PCAP file."""


@dataclass(frozen=True)
class ClassicHeader:
    byte_order: str
    precision: str
    snaplen: int
    link_type: int
    version_major: int = 2
    version_minor: int = 4


@dataclass(frozen=True)
class ClassicRecord:
    timestamp_ns: int
    data: bytes
    original_length: int
    link_type: int
    offset: int = 0


class IncompleteRecord(ClassicFileError):
    """The stream ended inside a header or payload."""


def _read_exact(stream: BinaryIO, count: int, offset: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        part = stream.read(count - len(chunks))
        if not part:
            raise IncompleteRecord(f"incomplete PCAP data at offset {offset + len(chunks)}")
        chunks.extend(part)
    return bytes(chunks)


def _validate_header(header: ClassicHeader) -> None:
    if (header.byte_order, header.precision) not in _MAGIC:
        raise ClassicFileError("unsupported byte order or timestamp precision")
    if (header.version_major, header.version_minor) != (2, 4):
        raise ClassicFileError("unsupported PCAP version")
    if not 1 <= header.snaplen <= MAX_RECORD_BYTES:
        raise ClassicFileError("invalid snapshot length")
    if not 0 <= header.link_type <= 0xFFFFFFFF:
        raise ClassicFileError("invalid link type")


class ClassicFile:
    """A classic PCAP file over a binary stream.

    Reader instances expose the parsed header and yield records one at a time.
    Use :meth:`write` to validate an iterable before changing its destination.
    """

    def __init__(self, stream: BinaryIO):
        self.stream = stream
        raw = _read_exact(stream, 24, 0)
        variant = next((key for key, magic in _MAGIC.items() if raw[:4] == magic), None)
        if variant is None:
            raise ClassicFileError("unknown classic PCAP magic")
        byte_order, precision = variant
        endian = "<" if byte_order == "little" else ">"
        major, minor, _reserved1, _reserved2, snaplen, link_type = struct.unpack(
            endian + "HHIIII", raw[4:]
        )
        self.header = ClassicHeader(byte_order, precision, snaplen, link_type, major, minor)
        _validate_header(self.header)
        self._offset = 24

    @staticmethod
    def recognizes(magic: bytes) -> bool:
        return magic in _MAGIC.values()

    @property
    def record_offset(self) -> int:
        return self._offset

    def records(self) -> Iterator[ClassicRecord]:
        endian = "<" if self.header.byte_order == "little" else ">"
        scale = 1000 if self.header.precision == "us" else 1
        limit = 1_000_000 if self.header.precision == "us" else 1_000_000_000
        while True:
            first = self.stream.read(1)
            if not first:
                return
            record_offset = self._offset
            raw = first + _read_exact(self.stream, 15, record_offset + 1)
            seconds, fraction, included, original = struct.unpack(endian + "IIII", raw)
            if fraction >= limit:
                raise ClassicFileError(f"invalid timestamp at offset {record_offset}")
            if included > self.header.snaplen or included > MAX_RECORD_BYTES or included > original:
                raise ClassicFileError(f"invalid record length at offset {record_offset}")
            data = _read_exact(self.stream, included, record_offset + 16)
            self._offset += 16 + included
            yield ClassicRecord(
                seconds * 1_000_000_000 + fraction * scale,
                data,
                original,
                self.header.link_type,
                record_offset,
            )

    def __iter__(self) -> Iterator[ClassicRecord]:
        return self.records()

    @staticmethod
    def write(stream: BinaryIO, header: ClassicHeader, records: Iterable[ClassicRecord]) -> int:
        """Write one link type after checking the complete input iterable."""
        _validate_header(header)
        endian = "<" if header.byte_order == "little" else ">"
        divisor = 1000 if header.precision == "us" else 1
        count = 0
        with SpooledTemporaryFile(max_size=1024 * 1024) as staged:
            for record in records:
                if record.link_type != header.link_type:
                    raise ClassicFileError("mixed link types")
                size = len(record.data)
                if size > header.snaplen or size > MAX_RECORD_BYTES or size > record.original_length:
                    raise ClassicFileError("invalid record length")
                if record.original_length > 0xFFFFFFFF:
                    raise ClassicFileError("original length exceeds PCAP limit")
                if record.timestamp_ns < 0 or record.timestamp_ns % divisor:
                    raise ClassicFileError("timestamp precision loss")
                seconds, remainder_ns = divmod(record.timestamp_ns, 1_000_000_000)
                if seconds > 0xFFFFFFFF:
                    raise ClassicFileError("timestamp exceeds PCAP limit")
                staged.write(struct.pack(endian + "IIII", seconds, remainder_ns // divisor,
                                         size, record.original_length))
                staged.write(record.data)
                count += 1
            staged.seek(0)
            stream.write(_MAGIC[(header.byte_order, header.precision)])
            stream.write(struct.pack(endian + "HHIIII", 2, 4, 0, 0,
                                     header.snaplen, header.link_type))
            shutil.copyfileobj(staged, stream)
        return count
