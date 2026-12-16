"""Statistics over generated bidirectional and opaque offline frames."""

from fractions import Fraction

import pytest

from src.core.toolkit.field_registry import FieldRegistry
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.ip_tree import register_ip_decoders
from src.core.toolkit.link_tree import register_link_decoders
from src.core.toolkit.traffic_stats import TrafficStats
from src.core.toolkit.transport_tree import register_transport_decoders


def _registry():
    registry = FieldRegistry()
    register_link_decoders(registry)
    register_ip_decoders(registry)
    register_transport_decoders(registry)
    return registry


def _frame(ordinal, source, destination, source_port, destination_port, tick,
           *, length=None):
    udp = (source_port.to_bytes(2, "big") + destination_port.to_bytes(2, "big")
           + (8).to_bytes(2, "big") + b"\0\0")
    ip = (b"\x45\0" + (28).to_bytes(2, "big") + b"\0\0\0\0\x40\x11\0\0"
          + bytes(source) + bytes(destination) + udp)
    wire = bytes.fromhex("00112233445566778899aabb0800") + ip
    return FramePacket(0, 0, ordinal, None, tick,
                       Fraction(1, 10) if tick is not None else None,
                       1, len(wire) if length is None else length, wire)


def test_bidirectional_totals_filter_scope_and_unknown_time():
    frames = [
        _frame(0, (10, 0, 0, 1), (10, 0, 0, 2), 1000, 2000, 0),
        _frame(1, (10, 0, 0, 2), (10, 0, 0, 1), 2000, 1000, 11),
        _frame(2, (10, 0, 0, 1), (10, 0, 0, 2), 1000, 2000, None),
    ]
    result = TrafficStats.compute(frames, _registry(), display="udp.src_port == 1000")
    assert (result.all.packets, result.displayed.packets) == (3, 2)
    assert result.all.bytes == 3 * 42
    assert result.all.protocol_hierarchy[("eth", "ipv4", "udp")].packets == 3
    assert result.displayed.protocol_hierarchy[("eth", "ipv4", "udp")].packets == 2
    key = ("udp", "10.0.0.1:1000", "10.0.0.2:2000")
    assert result.all.conversations[key].forward.packets == 2
    assert result.all.conversations[key].reverse.packets == 1
    assert result.displayed.conversations[key].reverse.packets == 0
    assert result.all.endpoints["10.0.0.1:1000"].packets == 3
    assert result.all.length_distribution["<= 64"].packets == 3
    assert result.all.time_buckets[Fraction(0)].packets == 1
    assert result.all.time_buckets[Fraction(1)].packets == 1
    assert result.all.unknown_time.packets == 1
    assert result.displayed.unknown_time.packets == 1


def test_opaque_and_group_overflow_stay_visible():
    frames = [_frame(0, (10, 0, 0, 1), (10, 0, 0, 2), 1000, 2000, 0),
              _frame(1, (10, 0, 0, 2), (10, 0, 0, 1), 2000, 1000, 20)]
    opaque = FramePacket(0, 0, 2, None, None, None, 999, 3, b"abc")
    result = TrafficStats.compute([*frames, opaque], _registry(), max_groups=1)
    assert result.all.packets == 3
    assert result.all.overflow["time_buckets"].packets == 1
    assert result.all.unknown_time.packets == 1
    assert result.all.overflow["protocol_hierarchy"].packets > 0
    assert all("opaque" not in key[0] for key in result.all.conversations)


def test_bad_bounds_are_rejected():
    with pytest.raises(ValueError, match="bucket width"):
        TrafficStats.compute([], _registry(), bucket_width=Fraction(0))
    with pytest.raises(ValueError, match="max groups"):
        TrafficStats.compute([], _registry(), max_groups=0)
