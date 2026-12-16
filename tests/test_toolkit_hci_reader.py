"""Synthetic btsnoop records for the bounded Bluetooth event reader."""

import io
import struct

import pytest

from src.core.toolkit.hci_reader import HciReader, HciReaderError, MAX_RECORD_BYTES


EPOCH_US = 0x00DC_DDB3_0F2F_8000
HEADER = b"btsnoop\0" + struct.pack(">II", 1, 1002)
ADDRESS_A = bytes.fromhex("a1b2c3d4e5f6")
ADDRESS_B = bytes.fromhex("102030405060")


def record(packet, *, at=0, flags=1, drops=0, original=None):
    return struct.pack(">IIIIQ", len(packet) if original is None else original,
                       len(packet), flags, drops, EPOCH_US + at) + packet


def event(code, params):
    return bytes((4, code, len(params))) + params


def classic(addresses, *, rssi=False):
    count = len(addresses)
    params = (bytes((count,)) + b"".join(addresses) + b"\x01" * count
              + b"\x00" * count + b"\x01\x02\x03" * count
              + b"\x04\x05" * count)
    if rssi:
        params += b"\xd0" * count
    return event(0x22 if rssi else 0x02, params)


def le(address, payload=b"\x02\x01\x06"):
    return event(0x3E, b"\x02\x01\x00\x01" + address
                 + bytes((len(payload),)) + payload + b"\xc0")


def test_interleaved_records_keep_time_direction_drops_and_source_aliases():
    capture = (HEADER + record(classic([ADDRESS_A, ADDRESS_B]), at=11, drops=2)
               + record(b"\x99\x00" + ADDRESS_A, at=12, flags=0, drops=3)
               + record(le(ADDRESS_A), at=13, drops=3)
               + record(classic([ADDRESS_B], rssi=True), at=14, drops=4))
    events = list(HciReader(io.BytesIO(capture), source="trace-one").records())
    assert [(item.kind, item.alias, item.timestamp_ns, item.direction, item.drop_count)
            for item in events] == [
                ("classic_inquiry", "peer-1", 11000, "received", 2),
                ("classic_inquiry", "peer-2", 11000, "received", 2),
                ("opaque", None, 12000, "sent", 3),
                ("le_advertisement", "peer-1", 13000, "received", 3),
                ("classic_inquiry", "peer-2", 14000, "received", 4),
            ]
    assert all(item.source == "trace-one" for item in events)
    assert events[0].offset == events[1].offset == 16
    assert "peer-1" == list(HciReader(io.BytesIO(HEADER + record(le(ADDRESS_B))),
                                      source="trace-two").records())[0].alias
    rendered = repr(events) + " ".join(item.summary for item in events)
    assert ADDRESS_A.hex() not in rendered and ADDRESS_B.hex() not in rendered
    assert "a1:b2" not in rendered and "102030" not in rendered
    assert "020106" not in rendered


@pytest.mark.parametrize("capture", [
    HEADER[:-1],
    HEADER + b"\x00",
    HEADER + struct.pack(">IIIIQ", 20, 20, 1, 0, EPOCH_US) + b"\x04",
    HEADER + struct.pack(">IIIIQ", 1, 2, 1, 0, EPOCH_US) + b"\x00\x00",
    HEADER + struct.pack(">IIIIQ", MAX_RECORD_BYTES + 1, MAX_RECORD_BYTES + 1,
                         1, 0, EPOCH_US),
    HEADER + record(b"\x04\x02\x05\x01"),
    HEADER + record(event(0x02, b"\x01" + ADDRESS_A)),
    HEADER + record(le(ADDRESS_A)[:-1]),
])
def test_rejects_truncated_or_invalid_lengths(capture):
    with pytest.raises(HciReaderError):
        list(HciReader(io.BytesIO(capture), source="trace").records())


def test_unsupported_header_and_unknown_event_are_opaque():
    with pytest.raises(HciReaderError):
        HciReader(io.BytesIO(b"btsnoop\0" + struct.pack(">II", 1, 1001)), source="x")
    packet = event(0xFF, ADDRESS_A)
    result = list(HciReader(io.BytesIO(HEADER + record(packet)), source="x").records())
    assert len(result) == 1
    assert result[0].kind == "opaque"
    assert result[0].alias is None
    assert ADDRESS_A.hex() not in repr(result)


def test_extended_inquiry_and_multiple_le_reports():
    extended = event(0x2F, b"\x01" + ADDRESS_A + b"\x01\x00"
                     + b"\x01\x02\x03\x04\x05\xc0" + bytes(240))
    report = lambda address: b"\x00\x01" + address + b"\x00\xc0"
    le_multi = event(0x3E, b"\x02\x02" + report(ADDRESS_A) + report(ADDRESS_B))
    capture = HEADER + record(extended) + record(le_multi)
    found = list(HciReader(io.BytesIO(capture), source="trace").records())
    assert [(item.kind, item.alias) for item in found] == [
        ("classic_inquiry", "peer-1"),
        ("le_advertisement", "peer-1"),
        ("le_advertisement", "peer-2"),
    ]
