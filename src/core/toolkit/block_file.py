"""Bounded PCAPNG section, interface, and packet serialization."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from fractions import Fraction
from typing import BinaryIO, Callable

SECTION = 0x0A0D0D0A
INTERFACE = 1
SIMPLE_PACKET = 3
ENHANCED_PACKET = 6
BYTE_ORDER_MAGIC = 0x1A2B3C4D
DEFAULT_MAX_BLOCK = 16 * 1024 * 1024


class BlockFileError(ValueError):
    """Malformed or unsupported packet file."""


@dataclass(frozen=True)
class Option:
    code: int
    value: bytes


def _comment(options: tuple[Option, ...]) -> str | None:
    for option in options:
        if option.code == 1:
            return option.value.decode("utf-8", errors="replace")
    return None


@dataclass
class Interface:
    link_type: int
    snap_length: int = 0
    options: tuple[Option, ...] = ()
    offset: int | None = None
    interface_id: int | None = None
    byte_order: str = "<"

    @property
    def comment(self) -> str | None:
        return _comment(self.options)

    @property
    def timestamp_resolution(self) -> Fraction:
        for option in self.options:
            if option.code == 9 and len(option.value) == 1:
                exponent = option.value[0] & 0x7F
                base = 2 if option.value[0] & 0x80 else 10
                return Fraction(1, base**exponent)
        return Fraction(1, 1_000_000)

    @property
    def timestamp_offset(self) -> int:
        for option in self.options:
            if option.code == 14 and len(option.value) == 8:
                return struct.unpack(self.byte_order + "q", option.value)[0]
        return 0


@dataclass
class Packet:
    data: bytes
    original_length: int
    interface_id: int = 0
    timestamp_ticks: int | None = None
    options: tuple[Option, ...] = ()
    offset: int | None = None
    simple: bool = False
    interface: Interface | None = None
    byte_order: str = "<"

    @property
    def comment(self) -> str | None:
        return _comment(self.options)

    @property
    def drop_count(self) -> int | None:
        for option in self.options:
            if option.code == 4 and len(option.value) == 8:
                return struct.unpack(self.byte_order + "Q", option.value)[0]
        return None

    @property
    def timestamp(self) -> Fraction | None:
        if self.timestamp_ticks is None or self.interface is None:
            return None
        return (self.timestamp_ticks * self.interface.timestamp_resolution
                + self.interface.timestamp_offset)


@dataclass
class UnknownBlock:
    block_type: int
    body: bytes
    offset: int | None = None


Block = Interface | Packet | UnknownBlock


@dataclass
class Section:
    byte_order: str = "<"
    major: int = 1
    minor: int = 0
    section_length: int = -1
    options: tuple[Option, ...] = ()
    blocks: list[Block] = field(default_factory=list)
    offset: int | None = None

    @property
    def comment(self) -> str | None:
        return _comment(self.options)

    @property
    def interfaces(self) -> list[Interface]:
        return [block for block in self.blocks if isinstance(block, Interface)]

    @property
    def packets(self) -> list[Packet]:
        return [block for block in self.blocks if isinstance(block, Packet)]


def _padding(size: int) -> int:
    return (-size) & 3


def _options(data: bytes, endian: str) -> tuple[Option, ...]:
    result: list[Option] = []
    cursor = 0
    while cursor < len(data):
        if len(data) - cursor < 4:
            raise BlockFileError("torn option header")
        code, length = struct.unpack_from(endian + "HH", data, cursor)
        cursor += 4
        if code == 0:
            if length or cursor != len(data):
                raise BlockFileError("invalid option terminator")
            return tuple(result)
        end = cursor + length
        padded_end = end + _padding(length)
        if padded_end > len(data):
            raise BlockFileError("torn option value")
        result.append(Option(code, data[cursor:end]))
        cursor = padded_end
    return tuple(result)


def _encode_options(options: tuple[Option, ...], endian: str) -> bytes:
    if not options:
        return b""
    out = bytearray()
    for option in options:
        if not 0 < option.code <= 0xFFFF or len(option.value) > 0xFFFF:
            raise BlockFileError("invalid option")
        out += struct.pack(endian + "HH", option.code, len(option.value))
        out += option.value + bytes(_padding(len(option.value)))
    return bytes(out) + struct.pack(endian + "HH", 0, 0)


def _block(kind: int, body: bytes, endian: str, max_block_size: int) -> bytes:
    length = len(body) + 12
    if length > max_block_size or length < 12 or length & 3:
        raise BlockFileError("invalid block size")
    return struct.pack(endian + "II", kind, length) + body + struct.pack(endian + "I", length)


@dataclass
class BlockFile:
    sections: list[Section] = field(default_factory=list)

    @classmethod
    def from_bytes(cls, data: bytes, *, max_block_size: int = DEFAULT_MAX_BLOCK) -> BlockFile:
        return cls.read(io.BytesIO(data), max_block_size=max_block_size)

    @classmethod
    def read(cls, stream: BinaryIO, *, max_block_size: int = DEFAULT_MAX_BLOCK,
             on_damage: Callable[[str], None] | None = None) -> BlockFile:
        if max_block_size < 28:
            raise ValueError("maximum block size is too small")
        result = cls()
        offset = 0
        current: Section | None = None
        section_end: int | None = None
        interfaces: list[Interface] = []

        def truncated(message: str) -> BlockFile:
            if on_damage is None or current is None:
                raise BlockFileError(message)
            on_damage(f"truncated record at offset {offset}")
            return result

        while header := stream.read(8):
            if len(header) != 8:
                return truncated("torn block header")
            if header[:4] == SECTION.to_bytes(4):
                magic = stream.read(4)
                if len(magic) != 4:
                    return truncated("torn section header")
                if magic == b"\x4d\x3c\x2b\x1a":
                    endian = "<"
                elif magic == b"\x1a\x2b\x3c\x4d":
                    endian = ">"
                else:
                    raise BlockFileError("invalid byte order magic")
                kind = SECTION
                length = struct.unpack(endian + "I", header[4:])[0]
                prefix = magic
                if section_end is not None and offset != section_end:
                    raise BlockFileError("section length mismatch")
            else:
                if current is None:
                    raise BlockFileError("block before section")
                endian = current.byte_order
                kind, length = struct.unpack(endian + "II", header)
                prefix = b""
            if length < (28 if kind == SECTION else 12) or length & 3 or length > max_block_size:
                raise BlockFileError("invalid block length")
            remainder = stream.read(length - 8 - len(prefix))
            if len(remainder) != length - 8 - len(prefix):
                return truncated("torn block")
            if remainder[-4:] != struct.pack(endian + "I", length):
                raise BlockFileError("block trailer mismatch")
            body = prefix + remainder[:-4]
            if kind == SECTION:
                if len(body) < 16:
                    raise BlockFileError("short section")
                _, major, minor, section_length = struct.unpack_from(endian + "IHHq", body)
                if section_length < -1:
                    raise BlockFileError("invalid section length")
                current = Section(endian, major, minor, section_length,
                                  _options(body[16:], endian), offset=offset)
                section_end = offset + length + section_length if section_length >= 0 else None
                result.sections.append(current)
                interfaces = []
            elif kind == INTERFACE:
                if len(body) < 8:
                    raise BlockFileError("short interface")
                link_type, _, snap_length = struct.unpack_from(endian + "HHI", body)
                interface = Interface(link_type, snap_length, _options(body[8:], endian),
                                      offset, len(interfaces), endian)
                current.blocks.append(interface)
                interfaces.append(interface)
            elif kind == ENHANCED_PACKET:
                if len(body) < 20:
                    raise BlockFileError("short enhanced packet")
                interface_id, high, low, captured, original = struct.unpack_from(
                    endian + "IIIII", body)
                if interface_id >= len(interfaces):
                    raise BlockFileError("orphan interface")
                end = 20 + captured
                option_start = end + _padding(captured)
                if option_start > len(body) or captured > original:
                    raise BlockFileError("invalid captured length")
                packet = Packet(body[20:end], original, interface_id, (high << 32) | low,
                                _options(body[option_start:], endian), offset, False,
                                interfaces[interface_id], endian)
                current.blocks.append(packet)
            elif kind == SIMPLE_PACKET:
                if len(body) < 4 or not interfaces:
                    raise BlockFileError("orphan interface or short simple packet")
                original = struct.unpack_from(endian + "I", body)[0]
                available = len(body) - 4
                snap = interfaces[0].snap_length
                captured = min(original, snap) if snap else min(original, available)
                if captured > available or available - captured != _padding(captured):
                    raise BlockFileError("invalid simple packet length")
                current.blocks.append(Packet(body[4:4 + captured], original, 0, None,
                                             (), offset, True, interfaces[0], endian))
            else:
                current.blocks.append(UnknownBlock(kind, body, offset))
            offset += length
            if section_end is not None and offset > section_end:
                raise BlockFileError("block exceeds section")
        if section_end is not None and offset != section_end:
            raise BlockFileError("section length mismatch")
        return result

    def to_bytes(self, *, max_block_size: int = DEFAULT_MAX_BLOCK) -> bytes:
        output = io.BytesIO()
        self.write(output, max_block_size=max_block_size)
        return output.getvalue()

    def write(self, stream: BinaryIO, *, max_block_size: int = DEFAULT_MAX_BLOCK) -> None:
        for section in self.sections:
            endian = section.byte_order
            if endian not in ("<", ">"):
                raise BlockFileError("invalid byte order")
            body = struct.pack(endian + "IHHq", BYTE_ORDER_MAGIC, section.major,
                               section.minor, section.section_length)
            header = _block(SECTION, body + _encode_options(section.options, endian),
                            endian, max_block_size)
            stream.write(header)
            section_bytes = 0
            interfaces: list[Interface] = []
            for item in section.blocks:
                if isinstance(item, Interface):
                    body = struct.pack(endian + "HHI", item.link_type, 0, item.snap_length)
                    encoded = _block(INTERFACE, body + _encode_options(item.options, endian),
                                     endian, max_block_size)
                    stream.write(encoded)
                    section_bytes += len(encoded)
                    interfaces.append(item)
                elif isinstance(item, Packet):
                    if item.interface_id >= len(interfaces) or item.interface_id < 0:
                        raise BlockFileError("orphan interface")
                    captured = len(item.data)
                    if captured > item.original_length:
                        raise BlockFileError("captured length exceeds original")
                    if item.simple:
                        if (item.interface_id != 0 or item.options
                                or item.timestamp_ticks is not None):
                            raise BlockFileError("simple packet has unsupported fields")
                        snap = interfaces[0].snap_length
                        if snap and captured != min(item.original_length, snap):
                            raise BlockFileError("simple packet length disagrees with interface")
                        body = struct.pack(endian + "I", item.original_length)
                        body += item.data + bytes(_padding(captured))
                        kind = SIMPLE_PACKET
                    else:
                        if item.timestamp_ticks is None or not 0 <= item.timestamp_ticks < 1 << 64:
                            raise BlockFileError("invalid timestamp")
                        body = struct.pack(endian + "IIIII", item.interface_id,
                                           item.timestamp_ticks >> 32,
                                           item.timestamp_ticks & 0xFFFFFFFF,
                                           captured, item.original_length)
                        body += item.data + bytes(_padding(captured))
                        body += _encode_options(item.options, endian)
                        kind = ENHANCED_PACKET
                    encoded = _block(kind, body, endian, max_block_size)
                    stream.write(encoded)
                    section_bytes += len(encoded)
                elif isinstance(item, UnknownBlock):
                    encoded = _block(item.block_type, item.body, endian, max_block_size)
                    stream.write(encoded)
                    section_bytes += len(encoded)
                else:
                    raise TypeError("unsupported block")
            if section.section_length >= 0 and section.section_length != section_bytes:
                raise BlockFileError("section length mismatch")
