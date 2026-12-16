import hashlib
import struct
from dataclasses import fields

import pytest

from src.core.toolkit.image_ranges import (
    ImageError,
    ImageMap,
    ImageRange,
    parse_intel_hex,
    parse_uf2,
)
from tests.tool_file_vectors import FAMILY_ID, INTEL_HEX, uf2_block, uf2_file


def hex_line(kind, offset=0, data=b""):
    body = struct.pack(">BHB", len(data), offset, kind) + data
    return b":" + body.hex().encode() + b"%02X\n" % (-sum(body) & 255)


EOF = b":00000001FF\n"
DATA = hex_line(0, 8, b"abcd")


def test_inspection_results_describe_only_the_file():
    assert parse_intel_hex(INTEL_HEX) == ImageMap(
        "intel hex", (ImageRange(0, bytes(range(1, 9))),)
    )
    assert parse_uf2(uf2_file(), expected_family=FAMILY_ID) == ImageMap(
        "uf2", (ImageRange(0x2000, bytes(range(256)) * 2),), FAMILY_ID
    )
    assert {field.name for field in fields(ImageMap)} == {"kind", "ranges", "family_id"}


def test_hex_maps_only_data_and_preserves_a_large_gap():
    image = (
        hex_line(4, data=b"\xff\xff")
        + hex_line(0, 0xfffe, b"xy")
        + hex_line(2, data=b"\x00\x10")
        + hex_line(0, 2, b"cd")
        + hex_line(0, 0, b"ab")
        + hex_line(5, data=b"\0\0\x01\0")
        + EOF.rstrip()
    )
    result = parse_intel_hex(image)
    assert result.ranges == (ImageRange(0x100, b"abcd"), ImageRange(0xfffffffe, b"xy"))
    assert result.ranges[-1].end == 1 << 32


def test_hex_segment_wrap_and_linear_carry():
    image = (
        hex_line(2, data=b"\0\x10")
        + hex_line(0, 0xffff, b"ab")
        + hex_line(4, data=b"\0\x02")
        + hex_line(0, 0xffff, b"cd")
        + hex_line(3, data=bytes(4))
        + EOF
    )
    assert parse_intel_hex(image).ranges == (
        ImageRange(0x100, b"b"), ImageRange(0x100ff, b"a"), ImageRange(0x2ffff, b"cd")
    )


@pytest.mark.parametrize(("bad", "message"), [
    (b":00000001FE\n", "checksum"),
    (b":01000001ff\n", "byte count"),
    (b":00000001FG\n", "hexadecimal"),
    (b":0000 0001FF\n", "hexadecimal"),
    (b"00000001FF\n", "invalid"),
    (hex_line(6), "type"),
    (hex_line(1, 1), "address"),
    (hex_line(1, data=b"x"), "length"),
    (hex_line(2, data=b"x"), "length"),
    (hex_line(3, 1, bytes(4)), "address"),
    (hex_line(4, data=bytes(4)), "length"),
    (hex_line(5, data=bytes(2)), "length"),
    (hex_line(0, 6, b"123"), "overlap"),
    (DATA, "overlap"),
])
def test_hex_reports_the_first_bad_line_even_before_another_error(bad, message):
    with pytest.raises(ImageError, match=message) as error:
        parse_intel_hex(DATA + bad + b"junk\n" + EOF)
    assert error.value.record == 2


@pytest.mark.parametrize(("image", "message"), [
    (b"", "missing EOF"),
    (DATA, "missing EOF"),
    (EOF, "no addressable data"),
    (DATA + EOF + EOF, "after EOF"),
    (DATA + EOF + DATA, "after EOF"),
    (DATA + hex_line(3, data=bytes(4)) + hex_line(5, data=bytes(4)) + EOF, "duplicate"),
    (hex_line(4, data=b"\xff\xff") + hex_line(0, 0xffff, b"ab") + EOF, "32-bit"),
    (hex_line(2, data=b"\0\x10") + DATA + hex_line(4, data=bytes(2))
     + hex_line(0, 0x108, b"x") + EOF, "overlap"),
])
def test_hex_requires_a_complete_unambiguous_map(image, message):
    with pytest.raises(ImageError, match=message):
        parse_intel_hex(image)


def with_word(block, offset, value):
    return block[:offset] + struct.pack("<I", value) + block[offset + 4:]


def test_uf2_accepts_reordering_without_filling_gaps_or_mapping_padding():
    last = with_word(uf2_block(1), 12, 0xffffff00)
    first = with_word(uf2_block(0), 16, 4)
    result = parse_uf2(last + first, expected_family=FAMILY_ID)
    assert result.ranges == (
        ImageRange(0x2000, bytes(range(4))), ImageRange(0xffffff00, bytes(range(256)))
    )


def test_uf2_non_flash_blocks_count_but_do_not_add_data():
    metadata = uf2_block(1, flags=0x2001)
    assert parse_uf2(uf2_block() + metadata).ranges == (ImageRange(0x2000, bytes(range(256))),)
    with pytest.raises(ImageError, match="no addressable data"):
        parse_uf2(uf2_block(total=1, flags=0x2001))


def test_uf2_checksum_can_span_out_of_order_blocks_but_never_a_gap():
    data = bytes(range(256)) * 2
    digest = hashlib.md5(data[128:384], usedforsecurity=False).digest()
    block = uf2_block(1, flags=0x6000)
    checked = block[:484] + struct.pack("<II", 0x2080, 256) + digest + block[508:]
    assert parse_uf2(checked + uf2_block()).ranges == (ImageRange(0x2000, data),)
    with pytest.raises(ImageError, match="incorrect UF2 checksum") as error:
        parse_uf2(with_word(uf2_block(), 32 + 128, 0) + checked)
    assert error.value.record == 2
    with pytest.raises(ImageError, match="unmapped"):
        parse_uf2(with_word(uf2_block(), 16, 192) + checked)
    with pytest.raises(ImageError, match="payload"):
        parse_uf2(with_word(checked, 16, 453) + uf2_block())


def test_uf2_extension_tags_stay_outside_the_payload():
    block = uf2_block(total=1, flags=0xa000)
    tagged = block[:288] + b"\x05TAGx\0\0\0" + block[296:]
    assert parse_uf2(tagged).ranges == (ImageRange(0x2000, bytes(range(256))),)
    for length in (3, 221):
        with pytest.raises(ImageError, match="tag length"):
            parse_uf2(with_word(tagged, 288, length))
    with pytest.raises(ImageError, match="terminator"):
        parse_uf2(with_word(tagged, 288, 220))


def test_uf2_size_field_cannot_satisfy_a_family_reference():
    image = uf2_block(total=1, flags=0, field=FAMILY_ID)
    assert parse_uf2(image).family_id is None
    with pytest.raises(ImageError, match="family"):
        parse_uf2(image, expected_family=FAMILY_ID)


def test_uf2_requires_an_exact_family_match():
    with pytest.raises(ImageError, match="family") as error:
        parse_uf2(uf2_file(), expected_family=FAMILY_ID + 1)
    assert error.value.record == 1


@pytest.mark.parametrize("reference", [False, 1.0, 0, -1, 1 << 32])
def test_invalid_family_reference(reference):
    with pytest.raises(ValueError, match="family"):
        parse_uf2(uf2_file(), expected_family=reference)


@pytest.mark.parametrize(("offset", "value", "message"), [
    (0, 0, "magic"),
    (4, 0, "magic"),
    (508, 0, "magic"),
    (8, 0x1000, "flags"),
    (8, 0, "family"),
    (12, 0x1fff, "overlap"),
    (12, 0x20ff, "overlap"),
    (12, 0xffffff01, "32-bit"),
    (16, 0, "payload"),
    (16, 477, "payload"),
    (20, 0, "duplicate"),
    (20, 2, "number"),
    (24, 3, "count"),
    (28, FAMILY_ID + 1, "family"),
    (28, 0, "family"),
])
def test_uf2_checks_every_block_in_file_order(offset, value, message):
    image = uf2_block() + with_word(uf2_block(1), offset, value) + b"extra"
    with pytest.raises(ImageError, match=message) as error:
        parse_uf2(image)
    assert error.value.record == 2


@pytest.mark.parametrize(("image", "message", "record"), [
    (b"", "empty", 1),
    (uf2_block(total=0), "count", 1),
    (uf2_block(), "missing UF2 block number 1", 2),
    (uf2_block(0, 3) + uf2_block(2, 3), "missing UF2 block number 1", 3),
    (uf2_block(total=0xffffffff), "missing", 2),
    (uf2_file()[:-1], "truncated", 2),
    (uf2_file() + b"x", "truncated", 3),
    (uf2_file() + uf2_block(), "duplicate", 3),
])
def test_uf2_requires_the_complete_set_once(image, message, record):
    with pytest.raises(ImageError, match=message) as error:
        parse_uf2(image)
    assert error.value.record == record
