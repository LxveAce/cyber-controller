import struct

import pytest

from src.core.toolkit.capture_flow import CapturedFrame
from src.core.toolkit.field_registry import ByteSpan, DispatchKey, Field, FieldRegistry, Opaque
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.ip_tree import FrameRef, register_ip_decoders
from src.core.toolkit.link_tree import register_link_decoders
from src.core.toolkit.transport_tree import (
    ConversationKey, Endpoint, SourceSpan, analyze_transport, register_transport_decoders,
)


TCP = bytes.fromhex(
    "3039 01bb 12345678 00000009 d012 4000 2052 0000"
    "020405b4 01030307 0402 080a 000000aa 000000bb 050a 00112233 44556677 00ff"
    "616263"
)
UDP = bytes.fromhex("3039 01bb 000d 060a 68656c6c6f")
UDP6 = bytes.fromhex("3039 01bb 000d 2e99 68656c6c6f")


def ipv4(data, proto=6, *, offset=0, more=False, reverse=False):
    hosts = (0xC0000201, 0xC0000202)
    return struct.pack(
        "!BBHHHBBHII", 0x45, 0, 20 + len(data), 9, (more << 13) | (offset // 8),
        64, proto, 0, *(hosts[::-1] if reverse else hosts),
    ) + data


def ipv6(data, proto=17):
    return struct.pack("!IHBB", 6 << 28, len(data), proto, 64) + bytes.fromhex(
        "20010db8000000000000000000000001 20010db8000000000000000000000002"
    ) + data


def analyze(*wires, session="one"):
    frames = (CapturedFrame("file", FramePacket(0, 0, i, i * 100, None, None, 101,
                                                len(wire), wire))
              for i, wire in enumerate(wires))
    return list(analyze_transport(frames, session_id=session))


@pytest.fixture
def registry():
    result = FieldRegistry()
    register_link_decoders(result)
    register_ip_decoders(result)
    register_transport_decoders(result)
    return result


def test_registered_tcp_fields_and_options_have_frame_offsets(registry):
    wire = bytes(12) + b"\x08\x00" + ipv4(TCP)
    ip, = registry.decode(DispatchKey("link", 1), wire).children
    tcp, = ip.children
    assert tcp.protocol == "tcp"
    assert tcp.span == ByteSpan(34, len(TCP))
    expected = [
        ("src_port", 12345, 0, 2), ("dst_port", 443, 2, 2),
        ("seq", 0x12345678, 4, 4), ("ack_number", 9, 8, 4),
        ("header_length", 52, 12, 1), ("flags", 18, 12, 2),
        ("syn", True, 13, 1), ("ack", True, 13, 1), ("fin", False, 13, 1),
        ("window", 16384, 14, 2), ("checksum", 0x2052, 16, 2),
        ("urgent_pointer", 0, 18, 2), ("mss", 1460, 22, 2),
        ("window_scale", 7, 27, 1), ("sack_permitted", True, 28, 2),
        ("timestamp", 170, 32, 4), ("timestamp_echo", 187, 36, 4),
        ("sack_left", 0x112233, 42, 4), ("sack_right", 0x44556677, 46, 4),
        ("padding", b"\xff", 51, 1),
    ]
    for name, value, offset, length in expected:
        assert Field(name, value, ByteSpan(34 + offset, length)) in tcp.fields
    assert [f.value for f in tcp.fields if f.name == "option_kind"] == [2, 1, 3, 4, 8, 5, 0]
    payload, = tcp.children
    assert isinstance(payload, Opaque) and payload.data == b"abc"
    assert wire[payload.span.offset:payload.span.end] == payload.data


@pytest.mark.parametrize("options,reason", [
    ("01010102", "missing option length"),
    ("02000000", "invalid option length"),
    ("fe010000", "invalid option length"),
    ("080a0000", "invalid option length"),
    ("02030100", "unexpected option length"),
    ("05040000", "unexpected option length"),
])
def test_bad_option_sizes_cannot_consume_payload(registry, options, reason):
    data = TCP[:12] + b"\x60" + TCP[13:20] + bytes.fromhex(options) + b"payload"
    node = registry.decode(DispatchKey("ip.proto", 6), data)
    assert [f.value for f in node.fields if f.name == "diagnostic"] == [reason]
    assert all(f.span.end <= 24 and f.name not in ("mss", "sack_left") for f in node.fields)
    assert node.children[0].data == b"payload"


def test_unknown_option_preserves_bytes_and_next_option(registry):
    data = TCP[:12] + b"\x70" + TCP[13:20] + bytes.fromhex("fe04beef 020405b4")
    node = registry.decode(DispatchKey("ip.proto", 6), data)
    assert Field("option", data[20:24], ByteSpan(20, 4)) in node.fields
    assert Field("mss", 1460, ByteSpan(26, 2)) in node.fields


@pytest.mark.parametrize("size", [0, 4, 15])
def test_bad_tcp_offset_never_exposes_payload(registry, size):
    data = TCP[:12] + bytes([size << 4]) + TCP[13:]
    node = registry.decode(DispatchKey("ip.proto", 6), data)
    assert Field("diagnostic", "invalid header length", ByteSpan(12, 1)) in node.fields
    assert not node.children


@pytest.mark.parametrize("proto,header", [(6, TCP[:20]), (17, UDP[:8])])
def test_short_headers_stay_opaque(registry, proto, header):
    key = DispatchKey("ip.proto", proto)
    for end in range(len(header)):
        assert registry.decode(key, header[:end]) == Opaque(
            key, ByteSpan(0, end), header[:end], "undecoded",
        )


@pytest.mark.parametrize("wire", [
    ipv4(TCP), ipv4(UDP, 17), ipv6(UDP6),
    ipv6(TCP[:16] + b"\x48\xe1" + TCP[18:], 6),
    ipv6(b"\x11" + bytes(7) + UDP6, 60),
])
def test_checksums_cover_odd_last_byte_and_ip_addresses(wire):
    changed = bytearray(wire)
    changed[8 if wire[0] == 0x60 else 12] ^= 1
    records = analyze(wire, wire[:-1] + b"!", bytes(changed), wire[:-1])
    assert [r.checksum_status for r in records] == ["valid", "invalid", "invalid", "unknown"]


def test_udp_declared_length_excludes_trailing_bytes_and_keeps_source_spans():
    result, = analyze(ipv4(UDP + b"pad", 17))
    assert result.checksum_status == "valid"
    assert result.node.fields == (
        Field("src_port", 12345, ByteSpan(0, 2)), Field("dst_port", 443, ByteSpan(2, 2)),
        Field("length", 13, ByteSpan(4, 2)), Field("checksum", 0x060A, ByteSpan(6, 2)),
    )
    data, trailing = result.node.children
    assert data.data == b"hello" and trailing.data == b"pad"
    assert result.source_spans(data.span) == (
        SourceSpan(FrameRef("file", 0, 0, 0, 0), ByteSpan(28, 5)),
    )
    with pytest.raises(ValueError):
        result.source_spans(ByteSpan(16, 1))


@pytest.mark.parametrize("length", [0, 7, 14, 65535])
def test_bad_udp_length_cannot_validate(length):
    data = UDP[:4] + struct.pack("!H", length) + UDP[6:]
    result, = analyze(ipv4(data, 17))
    assert result.checksum_status == "unknown"
    assert Field("diagnostic", "invalid datagram length", ByteSpan(4, 2)) in result.node.fields
    assert not result.node.children


def test_zero_udp_checksum_depends_on_ip_version():
    data = UDP[:6] + b"\0\0" + UDP[8:]
    v4, v6 = analyze(ipv4(data, 17), ipv6(data))
    assert (v4.checksum_status, v6.checksum_status) == ("absent", "invalid")


def test_key_keeps_endpoint_pairs_together_and_separates_protocol_and_session():
    reply = bytes.fromhex("01bb 3039 0008 49e6")
    request, response, swapped, tcp = analyze(
        ipv4(UDP, 17), ipv4(reply, 17, reverse=True), ipv4(reply, 17), ipv4(TCP),
    )
    assert request.conversation == response.conversation == ConversationKey(
        "one", "udp", Endpoint("192.0.2.1", 12345), Endpoint("192.0.2.2", 443),
    )
    assert response.checksum_status == "valid"
    assert request.reverse is False and response.reverse is True
    later, = analyze(ipv4(UDP, 17), session="two")
    assert len({r.conversation for r in (request, swapped, tcp, later)}) == 4
    with pytest.raises(ValueError):
        analyze(ipv4(TCP), session=" ")


def test_missing_or_conflicting_fragments_never_produce_a_checksum_or_ports():
    head = ipv4(TCP[:24], more=True)
    tail = ipv4(TCP[32:], offset=32)
    for wires in [(head,), (tail,), (head, tail), (head, ipv4(bytes(39), offset=16))]:
        result, = analyze(*wires)
        assert result.origin.missing or result.origin.conflicts
        assert result.node is result.conversation is None
        assert result.checksum_status == "unknown"


def test_missing_udp_tail_leaves_even_a_zero_checksum_unknown():
    result, = analyze(ipv4(UDP[:6] + bytes(2), 17, more=True))
    assert result.protocol == "udp"
    assert result.origin.missing == ((8, None),)
    assert result.checksum_status == "unknown"


def test_reverse_tcp_and_reused_ports():
    reply = TCP[2:4] + TCP[:2] + TCP[4:]
    first, second = analyze(ipv4(TCP), ipv4(reply, reverse=True))
    assert first.conversation == second.conversation
    assert first.reverse is False and second.reverse is True
    later, = analyze(ipv4(reply, reverse=True), session="two")
    assert later.conversation != second.conversation


def test_reordered_fragments_map_a_split_option_back_to_both_frames():
    result, = analyze(ipv4(TCP[48:], offset=48), ipv4(TCP[:48], more=True))
    assert result.checksum_status == "valid"
    field, = (f for f in result.node.fields if f.name == "sack_right")
    assert result.source_spans(field.span) == (
        SourceSpan(FrameRef("file", 0, 0, 1, 100), ByteSpan(66, 2)),
        SourceSpan(FrameRef("file", 0, 0, 0, 0), ByteSpan(20, 2)),
    )


def test_ipv6_extension_after_fragment_header_shifts_source_only():
    first = ipv6(struct.pack("!BBHI", 60, 0, 1, 23) + b"\x11" + bytes(7) + UDP6[:8], 44)
    last = ipv6(struct.pack("!BBHI", 60, 0, 16, 23) + UDP6[8:], 44)
    result, = analyze(first, last)
    assert result.checksum_status == "valid"
    assert result.source_spans(result.node.fields[0].span)[0].span == ByteSpan(56, 2)
    assert result.source_spans(result.node.children[0].span)[0].span == ByteSpan(48, 5)


def test_unrelated_traffic_is_not_interpreted_as_transport():
    assert analyze(ipv4(TCP, 1), ipv6(UDP6, 50), b"") == []
