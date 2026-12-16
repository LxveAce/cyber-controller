"""Decode capture link types under 'link' and dispatch payloads by 'ethertype'.

Each VLAN tag consumes one registry depth level. Raw IP and loopback use
the same IPv4 and IPv6 dispatch keys as Ethernet.
"""

from __future__ import annotations

import struct
from functools import partial
from ipaddress import ip_address

from .field_registry import ByteSpan, DispatchKey, Field, FieldRegistry, Layer, Payload

_IP_TYPES = {4: 0x0800, 6: 0x86DD}
_FAMILY_VERSION = {2: 4, 10: 6, 24: 6, 28: 6, 30: 6}


def _tail(data: bytes, offset: int, key: DispatchKey) -> tuple[Payload, ...]:
    if offset == len(data):
        return ()
    return (Payload(key, ByteSpan(offset, len(data) - offset)),)


def _encapsulated(data: bytes, offset: int, *fields: Field) -> Layer:
    span = ByteSpan(offset, 2)
    value = int.from_bytes(data[offset : span.end], "big")
    if value > 1500:
        return Layer(
            (*fields, Field("type", value, span)),
            _tail(data, span.end, DispatchKey("ethertype", value)),
        )

    length = min(value, len(data) - span.end)
    payloads = _tail(data, span.end + length, DispatchKey("802.3", "trailing"))
    if length:
        llc = Payload(DispatchKey("802.3", "llc"), ByteSpan(span.end, length))
        payloads = (llc, *payloads)
    return Layer((*fields, Field("length", value, span)), payloads)


def _ethernet(data: bytes) -> Layer | None:
    if len(data) < 14:
        return None
    return _encapsulated(
        data, 12,
        Field("dst", data[:6].hex(":"), ByteSpan(0, 6)),
        Field("src", data[6:12].hex(":"), ByteSpan(6, 6)),
    )


def _vlan(data: bytes) -> Layer | None:
    if len(data) < 4:
        return None
    control = int.from_bytes(data[:2], "big")
    return _encapsulated(
        data, 2,
        Field("pcp", control >> 13, ByteSpan(0, 1)),
        Field("dei", bool(control & 0x1000), ByteSpan(0, 1)),
        Field("id", control & 0x0FFF, ByteSpan(0, 2)),
    )


def _arp(data: bytes) -> Layer | None:
    if len(data) < 8:
        return None
    hardware, protocol, hlen, plen, opcode = struct.unpack_from("!HHBBH", data)
    if not hlen or not plen or len(data) < 8 + 2 * (hlen + plen):
        return None

    fields = [
        Field("htype", hardware, ByteSpan(0, 2)),
        Field("ptype", protocol, ByteSpan(2, 2)),
        Field("hlen", hlen, ByteSpan(4, 1)),
        Field("plen", plen, ByteSpan(5, 1)),
        Field("opcode", opcode, ByteSpan(6, 2)),
    ]
    offset = 8
    for role in ("sender", "target"):
        hw = data[offset : offset + hlen]
        fields.append(Field(f"{role}_hw", hw.hex(":"), ByteSpan(offset, hlen)))
        offset += hlen
        address = data[offset : offset + plen]
        if (protocol, plen) in ((0x0800, 4), (0x86DD, 16)):
            value = str(ip_address(address))
        else:
            value = address.hex()
        fields.append(Field(f"{role}_proto", value, ByteSpan(offset, plen)))
        offset += plen
    return Layer(tuple(fields), _tail(data, offset, DispatchKey("arp", "trailing")))


def _raw(data: bytes, *, expected: int | None = None) -> Layer | None:
    if not data:
        return None
    version = data[0] >> 4
    if version not in _IP_TYPES or (expected is not None and version != expected):
        return None
    return Layer(
        (Field("version", version, ByteSpan(0, 1)),),
        _tail(data, 0, DispatchKey("ethertype", _IP_TYPES[version])),
    )


def _loopback(data: bytes, *, native: bool) -> Layer | None:
    if len(data) < 4:
        return None
    family = int.from_bytes(data[:4], "big")
    # NULL records use the writer's byte order. LOOP always uses network order.
    if native and family not in _FAMILY_VERSION:
        family = int.from_bytes(data[:4], "little")
    version = _FAMILY_VERSION.get(family)
    if version is None:
        return None
    return Layer(
        (Field("family", family, ByteSpan(0, 4)),),
        _tail(data, 4, DispatchKey("ethertype", _IP_TYPES[version])),
    )


def register_link_decoders(registry: FieldRegistry) -> None:
    """Install link decoders for registry.decode(DispatchKey("link", link_type), data)."""
    registry.register(
        "eth", 1, (DispatchKey("link", 1),),
        {"dst": str, "src": str, "type": int, "length": int}, _ethernet,
    )
    registry.register(
        "vlan", 1, tuple(DispatchKey("ethertype", tag) for tag in (0x8100, 0x88A8, 0x9100)),
        {"pcp": int, "dei": bool, "id": int, "type": int, "length": int}, _vlan,
    )
    registry.register(
        "arp", 1, (DispatchKey("ethertype", 0x0806),),
        {
            "htype": int, "ptype": int, "hlen": int, "plen": int, "opcode": int,
            "sender_hw": str, "sender_proto": str, "target_hw": str, "target_proto": str,
        },
        _arp,
    )
    registry.register("raw", 1, (DispatchKey("link", 101),), {"version": int}, _raw)
    for link, version in ((228, 4), (229, 6)):
        registry.register(
            f"raw_ipv{version}", 1, (DispatchKey("link", link),),
            {"version": int}, partial(_raw, expected=version),
        )
    for link, name in ((0, "null"), (108, "loop")):
        registry.register(
            name, 1, (DispatchKey("link", link),),
            {"family": int}, partial(_loopback, native=link == 0),
        )
