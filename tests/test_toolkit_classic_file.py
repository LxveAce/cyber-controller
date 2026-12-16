"""Classic PCAP byte layout and lossless streaming boundaries."""

from io import BytesIO
import pytest

from src.core.toolkit.classic_file import (
    ClassicFile,
    ClassicFileError,
    ClassicHeader,
    ClassicRecord,
    MAX_RECORD_BYTES,
)


GOLDEN = {
    ("little", "us"): bytes.fromhex(
        "d4c3b2a1 0200 0400 00000000 00000000 04000000 01000000 "
        "01000000 02000000 02000000 03000000 aabb"
    ),
    ("big", "us"): bytes.fromhex(
        "a1b2c3d4 0002 0004 00000000 00000000 00000004 00000001 "
        "00000001 00000002 00000002 00000003 aabb"
    ),
    ("little", "ns"): bytes.fromhex(
        "4d3cb2a1 0200 0400 00000000 00000000 04000000 01000000 "
        "01000000 d0070000 02000000 03000000 aabb"
    ),
    ("big", "ns"): bytes.fromhex(
        "a1b23c4d 0002 0004 00000000 00000000 00000004 00000001 "
        "00000001 000007d0 00000002 00000003 aabb"
    ),
}


class TinyReads(BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 1))


@pytest.mark.parametrize("variant", GOLDEN)
def test_four_variants_match_golden_and_stream(variant):
    order, precision = variant
    header = ClassicHeader(order, precision, 4, 1)
    record = ClassicRecord(1_000_002_000, b"\xaa\xbb", 3, 1)
    output = BytesIO()
    assert ClassicFile.write(output, header, iter((record,))) == 1
    assert output.getvalue() == GOLDEN[variant]

    reader = ClassicFile(TinyReads(output.getvalue()))
    assert reader.header == header
    assert list(reader) == [ClassicRecord(record.timestamp_ns, record.data, 3, 1, 24)]


def test_records_are_lazy_and_offsets_follow_wire_lengths():
    header = ClassicHeader("little", "ns", 4, 1)
    output = BytesIO()
    ClassicFile.write(output, header, [
        ClassicRecord(0, b"ab", 4, 1),
        ClassicRecord(9, b"c", 1, 1),
    ])
    stream = TinyReads(output.getvalue())
    reader = ClassicFile(stream)
    records = iter(reader)
    first = next(records)
    assert first.offset == 24
    assert stream.tell() == 24 + 16 + 2
    assert next(records).offset == 42
    with pytest.raises(StopIteration):
        next(records)


def test_nanosecond_fraction_is_preserved():
    output = BytesIO()
    header = ClassicHeader("big", "ns", 4, 1)
    ClassicFile.write(output, header, [ClassicRecord(1_000_000_001, b"x", 1, 1)])
    assert list(ClassicFile(BytesIO(output.getvalue())))[0].timestamp_ns == 1_000_000_001


@pytest.mark.parametrize("bad", [
    ClassicRecord(1, b"ab", 2, 1),
    ClassicRecord(0, b"ab", 2, 2),
    ClassicRecord(0, b"abcde", 5, 1),
    ClassicRecord(0, b"ab", 1, 1),
    ClassicRecord(0, b"ab", 0x100000000, 1),
])
def test_writer_rejects_late_invalid_record_before_destination_changes(bad):
    destination = BytesIO(b"untouched")
    good = ClassicRecord(0, b"a", 1, 1)
    with pytest.raises(ClassicFileError):
        ClassicFile.write(destination, ClassicHeader("little", "us", 4, 1),
                          iter((good, bad)))
    assert destination.getvalue() == b"untouched"


def test_reader_rejects_oversize_and_incomplete_data():
    valid = GOLDEN[("little", "us")]
    with pytest.raises(ClassicFileError, match="incomplete"):
        list(ClassicFile(BytesIO(valid[:-1])))
    huge = bytearray(valid)
    huge[32:36] = (MAX_RECORD_BYTES + 1).to_bytes(4, "little")
    with pytest.raises(ClassicFileError, match="length"):
        list(ClassicFile(BytesIO(huge)))
    with pytest.raises(ClassicFileError, match="incomplete"):
        ClassicFile(BytesIO(valid[:23]))


def test_reader_rejects_invalid_fraction():
    raw = bytearray(GOLDEN[("big", "us")])
    raw[28:32] = (1_000_000).to_bytes(4, "big")
    with pytest.raises(ClassicFileError, match="timestamp"):
        list(ClassicFile(BytesIO(raw)))
