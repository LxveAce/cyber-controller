import struct

import pytest

from src.core.toolkit.capture_flow import CaptureFlow, CapturedFrame
from src.core.toolkit.field_registry import (
    ByteSpan, DispatchKey, Field, FieldRegistry, Layer, Opaque, ProtocolNode,
)
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.ip_tree import FrameRef, FragmentMap, analyze_ip, register_ip_decoders
from src.core.toolkit.link_tree import register_link_decoders


ECHO = bytes.fromhex("0800 abcd 1234 0007")
ECHO6 = bytes.fromhex("8100 abcd 1234 0007")


def ipv4(body, *, proto=1, offset=0, more=False, options=b"", ident=21):
    size = 20 + len(options)
    return struct.pack(
        "!BBHHHBBHII", 0x40 | (size // 4), 0, size + len(body), ident,
        (more << 13) | (offset // 8), 32, proto, 0, 0xC0000201, 0xC0000202,
    ) + options + body


def ipv6(body, proto=58):
    return struct.pack("!IHBB", 0x6AB12345, len(body), proto, 63) + bytes.fromhex(
        "20010db8000000000000000000000001 20010db8000000000000000000000002"
    ) + body


def frag6(body, offset, more=False, proto=58, prefix=b""):
    header = struct.pack("!BBHI", proto, 0, offset | int(more), 0x12345678)
    return ipv6(prefix + header + body, 60 if prefix else 44)


def frame(data, ordinal=1, *, source="a", interface=0, section=0, link=101):
    return CapturedFrame(source, FramePacket(
        section, interface, ordinal, 100 * ordinal, None, None, link, len(data), data,
    ))


@pytest.fixture
def registry():
    result = FieldRegistry()
    register_link_decoders(result)
    register_ip_decoders(result)
    return result


def test_ipv4_options_echo_and_ethernet_padding(registry):
    prefix = bytes(12) + b"\x08\x00"
    data = prefix + ipv4(ECHO + b"hi", options=b"\x01\x01\x00\x00") + bytes(6)
    (ip,) = registry.decode(DispatchKey("link", 1), data).children
    assert ip.protocol == "ipv4"
    assert Field("src", "192.0.2.1", ByteSpan(26, 4)) in ip.fields
    assert Field("options", data[34:38], ByteSpan(34, 4)) in ip.fields
    echo, pad = ip.children
    assert echo.protocol == "icmp"
    assert echo.fields == (
        Field("type", 8, ByteSpan(38, 1)), Field("code", 0, ByteSpan(39, 1)),
        Field("checksum", 0xABCD, ByteSpan(40, 2)), Field("id", 0x1234, ByteSpan(42, 2)),
        Field("seq", 7, ByteSpan(44, 2)),
    )
    assert echo.children[0].data == b"hi"
    assert pad.data == bytes(6)
    assert pad.span == ByteSpan(48, 6)


def test_ipv6_variable_extensions_and_icmpv6(registry):
    headers = b"\x2b\x01" + bytes(14) + b"\x33" + bytes(7) + b"\x3a\x02" + bytes(14)
    body = bytes.fromhex("0200 0000 00010500") + b"quote"
    ip = registry.decode(DispatchKey("ethertype", 0x86DD), ipv6(headers + body, 0))
    assert ip.protocol == "ipv6"
    assert Field("traffic_class", 0xAB, ByteSpan(0, 2)) in ip.fields
    assert Field("flow_label", 0x12345, ByteSpan(1, 3)) in ip.fields
    assert Field("dst", "2001:db8::2", ByteSpan(24, 16)) in ip.fields
    assert [f for f in ip.fields if f.name == "extension"] == [
        Field("extension", 0, ByteSpan(40, 16)), Field("extension", 43, ByteSpan(56, 8)),
        Field("extension", 51, ByteSpan(64, 16)),
    ]
    (message,) = ip.children
    assert message.protocol == "icmpv6"
    assert message.fields[-1] == Field("mtu", 0x10500, ByteSpan(84, 4))
    assert message.children[0].data == b"quote"


@pytest.mark.parametrize("proto", [50, 59, 253, 1])
def test_opaque_ipv6_payloads_are_not_guessed(registry, proto):
    ip = registry.decode(DispatchKey("ethertype", 0x86DD), ipv6(ECHO, proto))
    (body,) = ip.children
    assert isinstance(body, Opaque)
    assert body.data == ECHO


@pytest.mark.parametrize("wire", [
    ipv4(ECHO, options=bytes(4)), ipv6(b"\x3a" + bytes(7) + ECHO6, 60),
    frag6(ECHO6, 0, True),
])
def test_every_truncation_preserves_captured_bytes(registry, wire):
    for end in range(len(wire) + 1):
        data = wire[:end]
        todo = [registry.decode(DispatchKey("link", 101), data)]
        covered = set()
        while todo:
            node = todo.pop()
            if isinstance(node, ProtocolNode):
                todo.extend(node.children)
                for item in node.fields:
                    covered.update(range(item.span.offset, item.span.end))
            else:
                assert node.data == data[node.span.offset:node.span.end]
                covered.update(range(node.span.offset, node.span.end))
        assert covered == set(range(end))


@pytest.mark.parametrize("wire", [
    b"\x44" + bytes(19), b"\x46" + bytes(23), ipv4(b"")[:2] + b"\x00\x13" + bytes(16),
    ipv6(ECHO6),
])
def test_bad_ipv4_header_is_undecoded(registry, wire):
    key = DispatchKey("ethertype", 0x0800)
    assert registry.decode(key, wire) == Opaque(key, ByteSpan(0, len(wire)), wire, "undecoded")


def test_reordered_duplicates_dispatch_exactly_once_after_last_observation(registry):
    bodies = []

    def observe(data):
        bodies.append(data)
        return Layer()

    registry.register("sample", 1, (DispatchKey("ip.proto", 17),), {}, observe)
    head = ipv4(b"abcdefgh", proto=17, more=True, options=bytes(4))
    tail = ipv4(b"xyz", proto=17, offset=8)
    flow = CaptureFlow(max_bytes=512, max_frames=4)
    flow.add_loopback("local", list(enumerate([tail, head, tail, head])), link_type=101)
    events = list(analyze_ip(flow.run(), registry))
    *frames, result = events
    assert all(isinstance(f.tree.children[0].children[0], Opaque) for f in frames)
    assert bodies == [b"abcdefghxyz"]
    assert result.payload == bodies[0]
    assert result.upper.protocol == "sample"
    assert result.diagnostics == result.conflicts == result.missing == ()
    assert [f.ref.ordinal for f in result.fragments] == [0, 1, 2, 3]
    assert result.fragments[1].span == ByteSpan(24, 8)


def test_late_overlap_preserves_exact_disagreements_and_all_contributors():
    head = ipv4(ECHO + b"abcdefgh", more=True)
    tail = ipv4(b"ijkl", offset=16)
    overlap = ipv4(b"abXXefgYijkl", offset=8)
    *_, result = analyze_ip([frame(head), frame(tail, 2), frame(overlap, 3)])
    assert result.conflicts == ((10, 12), (15, 16))
    assert result.diagnostics == ("conflicting bytes",)
    assert result.payload is result.upper is None
    assert [p.ref.source_offset for p in result.fragments] == [100, 200, 300]


def test_known_gaps_and_truncated_final_fragment():
    head = ipv4(ECHO, more=True)
    last = ipv4(b"abcdefgh", offset=16)[:-3]
    _, truncated, result = analyze_ip([frame(head), frame(last, 9)])
    assert truncated.diagnostics == ("truncated",)
    assert result.missing == ((8, 16), (21, 24))
    assert result.fragments[1].ref == FrameRef("a", 0, 0, 9, 900)
    assert result.fragments[1].span == ByteSpan(20, 5)
    assert result.payload is None


@pytest.mark.parametrize("other", [{"source": "b"}, {"interface": 1}, {"section": 1}])
def test_capture_boundaries_keep_unrelated_fragments_apart(other):
    first = frame(ipv4(ECHO, more=True))
    last = frame(ipv4(b"end", offset=8), 2, **other)
    _, _, left, right = analyze_ip([first, last])
    assert left.missing == ((8, None),)
    assert right.missing == ((0, 8),)
    assert left.diagnostics == right.diagnostics == ("incomplete",)
    assert left.payload is right.payload is None


def test_reordered_ipv6_resumes_extensions_after_reassembly():
    prefix = b"\x2c" + bytes(7)
    dest = b"\x3a" + bytes(7)
    first = frag6(dest, 0, True, 60, prefix)
    last = frag6(ECHO6, 8, False, 60, prefix)
    _, _, result = analyze_ip([frame(last), frame(first, 2)])
    assert result.payload == dest + ECHO6
    assert result.fragments[1].span == ByteSpan(56, 8)
    assert result.extensions[0] == Field("extension", 60, ByteSpan(0, 8))
    assert result.upper_offset == 8
    assert result.upper.protocol == "icmpv6"
    assert result.upper.fields[-1].value == 7


def test_atomic_ipv6_does_not_join_a_partial_set():
    atomic, _, result = analyze_ip([frame(frag6(ECHO6, 0)), frame(frag6(b"end", 8), 2)])
    assert atomic.tree.children[0].children[0].protocol == "icmpv6"
    assert result.missing == ((0, 8),)
    assert len(result.fragments) == 1


@pytest.mark.parametrize(("data", "reason"), [
    (b"\x3c" + bytes(7), "short extension"),
    (b"\x3a\x01" + bytes(6), "short extension"),
    ((b"\x3c" + bytes(7)) * 9 + ECHO6, "extension limit"),
    (b"\x3c\xff" + bytes(2046) + b"\x3a" + bytes(7) + ECHO6, "extension limit"),
])
def test_extension_diagnostics_keep_frame_and_opaque_remainder(data, reason):
    (event,) = analyze_ip([frame(ipv6(data, 60), 4)])
    assert event.ref == FrameRef("a", 0, 0, 4, 400)
    assert event.diagnostics == (reason,)
    ip = event.tree.children[0]
    assert ip.fields[-1].name == "diagnostic"
    if ip.children:
        (tail,) = ip.children
        assert isinstance(tail, Opaque)
        assert tail.data == data[tail.span.offset - 40:]


def test_fragment_boundary_does_not_reset_extension_budget():
    dest = b"\x3c" + bytes(7)
    prefix = dest * 6 + b"\x2c" + bytes(7)
    head = frag6(b"\x3a" + bytes(7), 0, True, 60, prefix)
    tail = frag6(ECHO6, 8, False, 60, prefix)
    _, _, result = analyze_ip([frame(head), frame(tail, 2)])
    assert result.diagnostics == ("extension limit",)
    assert isinstance(result.upper, Opaque)
    assert [p.ref.ordinal for p in result.fragments] == [1, 2]


@pytest.mark.parametrize(("wires", "reason"), [
    ([ipv4(b"short", more=True)], "invalid fragment length"),
    ([ipv4(b"12345678", offset=65528)], "datagram limit"),
    ([ipv4(ECHO, more=True), ipv4(b"a", offset=8), ipv4(b"ab", offset=8)], "conflicting ends"),
    ([frag6(ECHO6, 0, True), frag6(b"x", 8, proto=17)], "conflicting next headers"),
])
def test_inconsistent_fragments_never_dispatch(wires, reason):
    *_, result = analyze_ip(frame(data, i) for i, data in enumerate(wires))
    assert reason in result.diagnostics
    assert result.payload is result.upper is None


def test_limits_keep_original_frames_visible_and_suppress_partial_output():
    frames = [
        frame(ipv4(ECHO, more=True)), frame(ipv4(b"end", offset=8), 2),
        frame(ipv4(ECHO, more=True, ident=77), 3),
    ]
    _, extra, rejected, result = analyze_ip(frames, max_sets=1, max_fragments=1)
    assert extra.diagnostics == ("fragment count limit",)
    assert rejected.diagnostics == ("fragment set limit",)
    assert rejected.ref.ordinal == 3
    assert isinstance(result, FragmentMap)
    assert "fragment count limit" in result.diagnostics
    assert result.payload is None
    _, _, limited = analyze_ip(frames[:2], max_bytes=8)
    assert "datagram limit" in limited.diagnostics
    assert limited.payload is None
