import struct

import pytest

from src.core.toolkit.field_registry import (
    ByteSpan,
    DispatchKey,
    Field,
    FieldRegistry,
    Layer,
    Opaque,
    ProtocolNode,
)
from src.core.toolkit.link_tree import register_link_decoders


ETH = DispatchKey("link", 1)
MACS = bytes.fromhex("ffffffffffff 020000000001")
ARP = bytes.fromhex(
    "0001 0800 06 04 0001"
    "020000000001 c0000201"
    "000000000000 c0000202"
)


@pytest.fixture
def registry():
    registry = FieldRegistry()
    register_link_decoders(registry)
    return registry


def ethernet(kind, body, tags=()):
    headers = b"".join(struct.pack("!HH", tpid, control) for tpid, control in tags)
    return MACS + headers + struct.pack("!H", kind) + body


def test_stacked_tags_and_arp_highlight_original_bytes(registry):
    data = ethernet(0x0806, ARP + b"\x00\x00", [(0x88A8, 0xB123), (0x8100, 0x4007)])
    root = registry.decode(ETH, data)
    assert root.protocol == "eth"
    assert root.fields == (
        Field("dst", "ff:ff:ff:ff:ff:ff", ByteSpan(0, 6)),
        Field("src", "02:00:00:00:00:01", ByteSpan(6, 6)),
        Field("type", 0x88A8, ByteSpan(12, 2)),
    )
    (outer,) = root.children
    (inner,) = outer.children
    assert outer.protocol == inner.protocol == "vlan"
    assert outer.fields == (
        Field("pcp", 5, ByteSpan(14, 1)),
        Field("dei", True, ByteSpan(14, 1)),
        Field("id", 0x123, ByteSpan(14, 2)),
        Field("type", 0x8100, ByteSpan(16, 2)),
    )
    assert inner.fields == (
        Field("pcp", 2, ByteSpan(18, 1)),
        Field("dei", False, ByteSpan(18, 1)),
        Field("id", 7, ByteSpan(18, 2)),
        Field("type", 0x0806, ByteSpan(20, 2)),
    )
    (arp,) = inner.children
    assert arp.protocol == "arp"
    assert arp.span == ByteSpan(22, 30)
    assert arp.fields == (
        Field("htype", 1, ByteSpan(22, 2)),
        Field("ptype", 0x0800, ByteSpan(24, 2)),
        Field("hlen", 6, ByteSpan(26, 1)),
        Field("plen", 4, ByteSpan(27, 1)),
        Field("opcode", 1, ByteSpan(28, 2)),
        Field("sender_hw", "02:00:00:00:00:01", ByteSpan(30, 6)),
        Field("sender_proto", "192.0.2.1", ByteSpan(36, 4)),
        Field("target_hw", "00:00:00:00:00:00", ByteSpan(40, 6)),
        Field("target_proto", "192.0.2.2", ByteSpan(46, 4)),
    )
    (trailing,) = arp.children
    assert trailing.span == ByteSpan(50, 2)
    assert trailing.data == data[50:]


def test_arp_uses_declared_address_widths(registry):
    body = struct.pack("!HHBBH", 99, 0x1234, 2, 3, 2) + bytes(range(10))
    (arp,) = registry.decode(ETH, ethernet(0x0806, body)).children
    assert arp.fields[-4:] == (
        Field("sender_hw", "00:01", ByteSpan(22, 2)),
        Field("sender_proto", "020304", ByteSpan(24, 3)),
        Field("target_hw", "05:06", ByteSpan(27, 2)),
        Field("target_proto", "070809", ByteSpan(29, 3)),
    )
    assert arp.children == ()


def test_short_arp_preserves_ethernet_and_the_undecoded_body(registry):
    for size in range(1, len(ARP)):
        root = registry.decode(ETH, ethernet(0x0806, ARP[:size]))
        assert root.protocol == "eth"
        assert root.children == (
            Opaque(DispatchKey("ethertype", 0x0806), ByteSpan(14, size), ARP[:size], "undecoded"),
        )


def test_excess_tags_stop_at_the_configured_depth():
    registry = FieldRegistry(max_depth=3)
    register_link_decoders(registry)
    tags = [(0x8100, i) for i in range(100)]
    data = ethernet(0x0806, ARP, tags)
    root = registry.decode(ETH, data)
    (outer,) = root.children
    (inner,) = outer.children
    assert outer.protocol == inner.protocol == "vlan"
    assert inner.children == (
        Opaque(DispatchKey("ethertype", 0x8100), ByteSpan(22, len(data) - 22), data[22:], "depth"),
    )


def test_unknown_link_does_not_guess_ethernet(registry):
    data = ethernet(0x0806, ARP)
    key = DispatchKey("link", 9999)
    assert registry.decode(key, data) == Opaque(key, ByteSpan(0, len(data)), data, "unknown")


def test_unsupported_ethertype_stays_visible(registry):
    root = registry.decode(ETH, ethernet(0x88B5, b"\x00\xff"))
    assert root.children == (
        Opaque(DispatchKey("ethertype", 0x88B5), ByteSpan(14, 2), b"\x00\xff", "unknown"),
    )


def test_ethernet_length_excludes_trailing_bytes(registry):
    root = registry.decode(ETH, ethernet(3, b"abc\x00\x00"))
    assert root.fields[-1] == Field("length", 3, ByteSpan(12, 2))
    assert root.children == (
        Opaque(DispatchKey("802.3", "llc"), ByteSpan(14, 3), b"abc", "unknown"),
        Opaque(DispatchKey("802.3", "trailing"), ByteSpan(17, 2), b"\x00\x00", "unknown"),
    )


@pytest.mark.parametrize(
    "link, prefix, version, field",
    [
        (1, ethernet(0x0800, b""), 4, Field("type", 0x0800, ByteSpan(12, 2))),
        (101, b"", 4, Field("version", 4, ByteSpan(0, 1))),
        (101, b"", 6, Field("version", 6, ByteSpan(0, 1))),
        (228, b"", 4, Field("version", 4, ByteSpan(0, 1))),
        (229, b"", 6, Field("version", 6, ByteSpan(0, 1))),
        (0, struct.pack("<I", 2), 4, Field("family", 2, ByteSpan(0, 4))),
        (0, struct.pack(">I", 30), 6, Field("family", 30, ByteSpan(0, 4))),
        (108, struct.pack(">I", 24), 6, Field("family", 24, ByteSpan(0, 4))),
    ],
)
def test_ip_dispatch_includes_the_version_byte(registry, link, prefix, version, field):
    key = DispatchKey("ethertype", 0x0800 if version == 4 else 0x86DD)
    registry.register(
        "ip", 1, (key,), {"body": bytes},
        lambda data: Layer((Field("body", data, ByteSpan(0, len(data))),)),
    )
    body = bytes([version << 4, 0, 1, 2])
    root = registry.decode(DispatchKey("link", link), prefix + body)
    assert root.fields[-1] == field
    (ip,) = root.children
    assert ip.fields == (Field("body", body, ByteSpan(len(prefix), len(body))),)


@pytest.mark.parametrize(
    "link, data",
    [
        (1, MACS),
        (101, b""),
        (101, b"\x70"),
        (228, b"\x60"),
        (229, b"\x45"),
        (0, b"\x02\x00"),
        (108, struct.pack("<I", 2)),
        (0, b"\xff" * 4),
    ],
)
def test_invalid_or_short_link_header_is_opaque(registry, link, data):
    key = DispatchKey("link", link)
    assert registry.decode(key, data) == Opaque(key, ByteSpan(0, len(data)), data, "undecoded")


def test_every_truncation_of_tagged_arp_accounts_for_all_captured_bytes(registry):
    data = ethernet(0x0806, ARP, [(0x9100, 42), (0x8100, 0)])
    for end in range(len(data) + 1):
        node = registry.decode(ETH, data[:end])
        covered = set()
        while isinstance(node, ProtocolNode):
            for field in node.fields:
                covered.update(range(field.span.offset, field.span.end))
            if not node.children:
                break
            (node,) = node.children
        if isinstance(node, Opaque):
            assert node.data == data[node.span.offset:end]
            covered.update(range(node.span.offset, node.span.end))
        assert covered == set(range(end))
