from __future__ import annotations

import struct
from fractions import Fraction

import pytest

from src.core.toolkit.block_file import (
    BlockFile,
    BlockFileError,
    Interface,
    Option,
    Packet,
    Section,
    UnknownBlock,
)


def test_opposite_endian_sections_reuse_interface_zero_and_preserve_metadata():
    little = Section(
        byte_order="<",
        options=(Option(1, b"first section"),),
        blocks=[
            Interface(1, 64, (Option(1, b"ethernet"), Option(9, b"\x09"),
                              Option(14, struct.pack("<q", -2)))),
            Packet(b"one", 3, timestamp_ticks=2_000_000_001,
                   options=(Option(1, b"first packet"),
                            Option(4, struct.pack("<Q", 7)))),
            UnknownBlock(0x80000042, b"opaque data\x00"),
        ],
    )
    big = Section(
        byte_order=">",
        blocks=[
            Interface(127, 4, (Option(9, b"\x82"),)),
            Packet(b"ABCD", 6, simple=True),
            Packet(b"xy", 2, timestamp_ticks=5,
                   options=(Option(4, struct.pack(">Q", 11)),)),
        ],
    )
    original = BlockFile([little, big]).to_bytes()
    parsed = BlockFile.from_bytes(original)
    assert parsed.to_bytes() == original
    assert [section.byte_order for section in parsed.sections] == ["<", ">"]
    first, second = parsed.sections
    assert first.comment == "first section"
    assert first.interfaces[0].interface_id == second.interfaces[0].interface_id == 0
    assert first.interfaces[0].timestamp_resolution == Fraction(1, 10**9)
    assert first.interfaces[0].timestamp_offset == -2
    assert second.interfaces[0].timestamp_resolution == Fraction(1, 4)
    assert first.packets[0].timestamp == Fraction(1, 10**9)
    assert second.packets[0].timestamp is None
    assert second.packets[1].timestamp == Fraction(5, 4)
    assert [packet.drop_count for packet in first.packets + second.packets] == [7, None, 11]
    assert first.packets[0].comment == "first packet"
    assert first.offset == 0
    assert first.interfaces[0].offset is not None
    assert first.packets[0].offset > first.interfaces[0].offset
    assert first.blocks[2].offset > first.packets[0].offset
    assert second.offset > first.blocks[2].offset


def test_bounded_read_and_write_reject_large_blocks():
    data = BlockFile([Section(blocks=[Interface(1), Packet(b"x" * 100, 100,
                                                         timestamp_ticks=1)])]).to_bytes()
    with pytest.raises(BlockFileError, match="block length"):
        BlockFile.from_bytes(data, max_block_size=80)
    with pytest.raises(BlockFileError, match="block size"):
        BlockFile([Section(blocks=[Interface(1), Packet(b"x" * 100, 100,
                                                         timestamp_ticks=1)])]).to_bytes(
                                                             max_block_size=80)


def test_torn_trailer_and_orphan_interface_are_rejected():
    good = BlockFile([Section(blocks=[Interface(1), Packet(b"a", 1,
                                                         timestamp_ticks=0)])]).to_bytes()
    with pytest.raises(BlockFileError, match="trailer"):
        BlockFile.from_bytes(good[:-4] + b"\x00\x00\x00\x00")
    with pytest.raises(BlockFileError, match="torn"):
        BlockFile.from_bytes(good[:-2])
    orphan = BlockFile([Section(blocks=[Interface(1), Packet(b"a", 1, interface_id=1,
                                                           timestamp_ticks=0)])])
    with pytest.raises(BlockFileError, match="orphan"):
        orphan.to_bytes()
    detached = BlockFile([Section(blocks=[Packet(b"a", 1, timestamp_ticks=0)])])
    with pytest.raises(BlockFileError, match="orphan"):
        detached.to_bytes()


def test_orphan_interface_on_read_after_new_section():
    first = BlockFile([Section(blocks=[Interface(1)])]).to_bytes()
    second = BlockFile([Section(blocks=[Interface(1), Packet(b"a", 1,
                                                            timestamp_ticks=0)])]).to_bytes()
    packet_offset = len(first) + BlockFile.from_bytes(second).sections[0].packets[0].offset
    data = bytearray(first + second)
    struct.pack_into("<I", data, packet_offset + 8, 1)
    with pytest.raises(BlockFileError, match="orphan"):
        BlockFile.from_bytes(bytes(data))


def test_declared_section_length_excludes_header():
    blocks = [Interface(1), Packet(b"ab", 2, timestamp_ticks=0)]
    section = Section(blocks=blocks)
    encoded = BlockFile([section]).to_bytes()
    header_size = 28
    section.section_length = len(encoded) - header_size
    declared = BlockFile([section]).to_bytes()
    assert BlockFile.from_bytes(declared).sections[0].section_length == len(declared) - header_size
    overstated = bytearray(declared)
    struct.pack_into("<q", overstated, 16, section.section_length + 4)
    with pytest.raises(BlockFileError, match="section length"):
        BlockFile.from_bytes(bytes(overstated))
    section.section_length -= 4
    with pytest.raises(BlockFileError, match="section length"):
        BlockFile([section]).to_bytes()
