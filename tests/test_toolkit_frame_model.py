from dataclasses import FrozenInstanceError
from fractions import Fraction
import json

import pytest

from src.core.toolkit import FramePacket


def frame(**changes):
    values = dict(
        section=2,
        interface=3,
        ordinal=7,
        source_offset=128,
        timestamp_ticks=1_700_000_000_123_456_789,
        timestamp_scale=Fraction(1, 1_000_000_000),
        link_type=1,
        original_length=9,
        captured=b"\x00\xff\x01",
    )
    values.update(changes)
    return FramePacket(**values)


def test_truncated_frame_round_trips_through_json():
    packet = frame()
    restored = FramePacket.from_record(json.loads(json.dumps(packet.to_record())))
    assert restored == packet
    assert restored.captured_length == 3
    assert restored.truncated
    assert restored.source_offset == 128
    with pytest.raises(FrozenInstanceError):
        restored.captured = b"changed"


def test_untimed_generated_frame_round_trips():
    packet = frame(source_offset=None, timestamp_ticks=None, timestamp_scale=None,
                   original_length=3)
    restored = FramePacket.from_record(json.loads(json.dumps(packet.to_record())))
    assert restored == packet
    assert not restored.truncated


def test_two_clock_scales_keep_exact_ticks():
    micro = frame(timestamp_ticks=1_700_000_000_123_456,
                  timestamp_scale=Fraction(1, 1_000_000))
    nano = frame()
    for packet in (micro, nano):
        assert FramePacket.from_record(packet.to_record()) == packet
    assert micro.timestamp_ticks * micro.timestamp_scale == Fraction(1_700_000_000_123_456, 1_000_000)
    assert nano.timestamp_ticks * nano.timestamp_scale == Fraction(1_700_000_000_123_456_789, 1_000_000_000)
    assert micro.timestamp_scale != nano.timestamp_scale


@pytest.mark.parametrize("changes", [
    {"original_length": 2},
    {"original_length": -1},
    {"original_length": True},
    {"source_offset": -1},
    {"section": -1},
    {"interface": -1},
    {"ordinal": -1},
    {"link_type": -1},
    {"timestamp_ticks": None},
    {"timestamp_ticks": True},
    {"timestamp_scale": None},
    {"timestamp_scale": Fraction(0, 1)},
    {"timestamp_scale": 1e-9},
    {"captured": bytearray(b"abc")},
])
def test_rejects_invalid_frame(changes):
    with pytest.raises(ValueError):
        frame(**changes)


def test_rejects_invalid_saved_record():
    record = frame().to_record()
    for bad in ("xx", "0", 123):
        with pytest.raises(ValueError):
            FramePacket.from_record({**record, "captured_hex": bad})
    with pytest.raises(ValueError):
        FramePacket.from_record({**record, "timestamp_scale": [1, 0]})
