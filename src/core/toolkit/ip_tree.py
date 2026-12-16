"""Decode IP under ethertype and dispatch complete bodies under ip.proto.

analyze_ip streams the original frame trees, then one fragment map per
datagram identity in the supplied capture window. A later observation can
contradict an earlier, apparently complete set.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import partial
from ipaddress import ip_address

from .capture_flow import CapturedFrame
from .field_registry import (
    ByteSpan, DispatchKey, Field, FieldRegistry, Layer, Opaque, Payload, ProtocolNode,
)
from .link_tree import register_link_decoders


_EXTENSIONS = {0, 43, 44, 51, 60, 135, 139, 140}
_MAX_HEADERS = 8
_MAX_HEADER_BYTES = 2048


def _body(version: int, proto: int) -> DispatchKey:
    if (version, proto) in ((4, 58), (6, 1), (6, 59)):
        return DispatchKey("ip.opaque", proto)
    return DispatchKey("ip.proto", proto)


def _layer(data: bytes, fields: list[Field], start: int, length: int, key: DispatchKey) -> Layer:
    end = min(length, len(data))
    payloads = []
    if start < end:
        payloads.append(Payload(key, ByteSpan(start, end - start)))
    if end < len(data):
        payloads.append(Payload(DispatchKey("ip", "trailing"), ByteSpan(end, len(data) - end)))
    return Layer(tuple(fields), tuple(payloads))


def _ipv4(data: bytes) -> Layer | None:
    if len(data) < 20 or data[0] >> 4 != 4:
        return None
    size = (data[0] & 15) * 4
    length, ident, flags, ttl, proto, checksum = struct.unpack_from("!HHHBBH", data, 2)
    if not 20 <= size <= min(length, len(data)):
        return None
    fields = [
        Field("version", 4, ByteSpan(0, 1)),
        Field("header_length", size, ByteSpan(0, 1)),
        Field("tos", data[1], ByteSpan(1, 1)),
        Field("length", length, ByteSpan(2, 2)),
        Field("id", ident, ByteSpan(4, 2)),
        Field("df", bool(flags & 0x4000), ByteSpan(6, 1)),
        Field("more", bool(flags & 0x2000), ByteSpan(6, 1)),
        Field("offset", (flags & 0x1FFF) * 8, ByteSpan(6, 2)),
        Field("ttl", ttl, ByteSpan(8, 1)),
        Field("proto", proto, ByteSpan(9, 1)),
        Field("checksum", checksum, ByteSpan(10, 2)),
        Field("src", str(ip_address(data[12:16])), ByteSpan(12, 4)),
        Field("dst", str(ip_address(data[16:20])), ByteSpan(16, 4)),
    ]
    if size > 20:
        fields.append(Field("options", data[20:size], ByteSpan(20, size - 20)))
    key = _body(4, proto)
    if flags & 0x3FFF:
        key = DispatchKey("fragment", proto)
    if length > len(data):
        fields.append(Field("diagnostic", "truncated", ByteSpan(2, 2)))
        key = DispatchKey("ip", "truncated")
    return _layer(data, fields, size, length, key)


def _extensions(
    data: bytes, start: int, end: int, proto: int, fields: list[Field],
    *, count: int = 0, consumed: int = 0,
) -> tuple[int, DispatchKey]:
    seen_fragment = count > 0
    while proto in _EXTENSIONS:
        if count >= _MAX_HEADERS:
            reason = "extension limit"
            break
        if start + 2 > end:
            reason = "short extension"
            break
        next_header, units = data[start:start + 2]
        size = (units + 1) * 8
        if proto == 44:
            if seen_fragment:
                reason = "repeated fragment header"
                break
            size = 8
        elif proto == 51:
            size = (units + 2) * 4
            if size < 12:
                reason = "invalid authentication length"
                break
        if consumed + size > _MAX_HEADER_BYTES:
            reason = "extension limit"
            break
        if start + size > end:
            reason = "short extension"
            break
        fields.append(Field("extension", proto, ByteSpan(start, size)))
        fields.append(Field("next", next_header, ByteSpan(start, 1)))
        if proto == 44:
            seen_fragment = True
            flags, ident = struct.unpack_from("!HI", data, start + 2)
            fields.extend((
                Field("offset", flags & 0xFFF8, ByteSpan(start + 2, 2)),
                Field("more", bool(flags & 1), ByteSpan(start + 3, 1)),
                Field("id", ident, ByteSpan(start + 4, 4)),
            ))
            if flags & 0xFFF9:
                return start + size, DispatchKey("fragment", next_header)
        start += size
        count += 1
        consumed += size
        proto = next_header
    else:
        return start, _body(6, proto)
    fields.append(Field("diagnostic", reason, ByteSpan(start, end - start)))
    return start, DispatchKey("ip", "extension")


def _ipv6(data: bytes) -> Layer | None:
    if len(data) < 40 or data[0] >> 4 != 6:
        return None
    word, length, proto, hops = struct.unpack_from("!IHBB", data)
    fields = [
        Field("version", 6, ByteSpan(0, 1)),
        Field("traffic_class", (word >> 20) & 255, ByteSpan(0, 2)),
        Field("flow_label", word & 0xFFFFF, ByteSpan(1, 3)),
        Field("payload_length", length, ByteSpan(4, 2)),
        Field("next", proto, ByteSpan(6, 1)),
        Field("hop_limit", hops, ByteSpan(7, 1)),
        Field("src", str(ip_address(data[8:24])), ByteSpan(8, 16)),
        Field("dst", str(ip_address(data[24:40])), ByteSpan(24, 16)),
    ]
    end = 40 + length
    start, key = _extensions(data, 40, min(end, len(data)), proto, fields)
    if end > len(data):
        fields.append(Field("diagnostic", "truncated", ByteSpan(4, 2)))
        key = DispatchKey("ip", "truncated")
    return _layer(data, fields, start, end, key)


def _icmp(data: bytes, *, version: int) -> Layer | None:
    if len(data) < 8:
        return None
    kind, code, checksum, first, second = struct.unpack_from("!BBHHH", data)
    fields = [
        Field("type", kind, ByteSpan(0, 1)),
        Field("code", code, ByteSpan(1, 1)),
        Field("checksum", checksum, ByteSpan(2, 2)),
    ]
    if kind in ((0, 8) if version == 4 else (128, 129)):
        fields.extend((Field("id", first, ByteSpan(4, 2)), Field("seq", second, ByteSpan(6, 2))))
    elif version == 6 and kind == 2:
        fields.append(Field("mtu", first << 16 | second, ByteSpan(4, 4)))
    elif (version, kind, code) == (4, 3, 4):
        fields.append(Field("unused", first, ByteSpan(4, 2)))
        fields.append(Field("mtu", second, ByteSpan(6, 2)))
    else:
        fields.append(Field("rest", data[4:8], ByteSpan(4, 4)))
    return _layer(data, fields, 8, len(data), DispatchKey("icmp", "data"))


def register_ip_decoders(registry: FieldRegistry) -> None:
    common = {
        "version": int, "src": str, "dst": str, "id": int, "more": bool,
        "offset": int, "diagnostic": str,
    }
    registry.register(
        "ipv4", 1, (DispatchKey("ethertype", 0x0800),),
        {**common, "header_length": int, "tos": int, "length": int, "df": bool,
         "ttl": int, "proto": int, "checksum": int, "options": bytes}, _ipv4,
    )
    registry.register(
        "ipv6", 1, (DispatchKey("ethertype", 0x86DD),),
        {**common, "traffic_class": int, "flow_label": int, "payload_length": int,
         "next": int, "hop_limit": int, "extension": int}, _ipv6,
    )
    for version, name, proto in ((4, "icmp", 1), (6, "icmpv6", 58)):
        registry.register(
            name, 1, (DispatchKey("ip.proto", proto),),
            {"type": int, "code": int, "checksum": int, "id": int, "seq": int,
             "mtu": int, "unused": int, "rest": bytes}, partial(_icmp, version=version),
        )


@dataclass(frozen=True, slots=True)
class FrameRef:
    source_id: str
    section: int
    interface: int
    ordinal: int
    source_offset: int | None


@dataclass(frozen=True, slots=True)
class DecodedFrame:
    ref: FrameRef
    tree: ProtocolNode | Opaque
    diagnostics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Fragment:
    ref: FrameRef
    span: ByteSpan
    offset: int
    declared_length: int
    more: bool
    protocol: int

    @property
    def end(self) -> int:
        return self.offset + self.declared_length


@dataclass(frozen=True, slots=True)
class FragmentMap:
    """Half-open datagram ranges. None marks the unknown end of a missing tail.

    Fragment spans address original frames. Extension spans address the joined
    payload, and upper-layer spans start at payload[upper_offset:].
    """

    fragments: tuple[Fragment, ...]
    missing: tuple[tuple[int, int | None], ...]
    conflicts: tuple[tuple[int, int], ...]
    diagnostics: tuple[str, ...]
    payload: bytes | None = None
    extensions: tuple[Field, ...] = ()
    upper_offset: int = 0
    upper: ProtocolNode | Opaque | None = None


def _missing(parts: list[Fragment]) -> Iterator[tuple[int, int | None]]:
    cursor = 0
    for part in sorted(parts, key=lambda p: p.offset):
        if not part.span.length:
            continue
        if part.offset > cursor:
            yield cursor, part.offset
        cursor = max(cursor, part.offset + part.span.length)
    end = max(p.end for p in parts)
    if all(p.more for p in parts):
        yield cursor, None
    elif cursor < end:
        yield cursor, end


def _conflicts(marks: bytearray) -> Iterator[tuple[int, int]]:
    index = 0
    while (start := marks.find(2, index)) >= 0:
        index = start + 1
        while index < len(marks) and marks[index] == 2:
            index += 1
        yield start, index


@dataclass
class _Assembly:
    version: int
    proto: int
    limit: int
    fragments: list[Fragment] = field(default_factory=list)
    data: bytearray = field(default_factory=bytearray)
    marks: bytearray = field(default_factory=bytearray)
    errors: set[str] = field(default_factory=set)
    header_count: int = 0
    header_bytes: int = 0

    def add(self, part: Fragment, captured: bytes, node: ProtocolNode) -> None:
        self.fragments.append(part)
        if self.proto != part.protocol:
            self.errors.add("conflicting next headers")
        if not part.offset:
            overhead = part.span.offset - node.span.offset
            if self.version == 6:
                count = sum(f.name == "extension" for f in node.fields)
                self.header_count = max(self.header_count, count)
                self.header_bytes = max(self.header_bytes, overhead - 40)
                overhead -= 40 + 8  # Neither the base nor fragment header counts on reassembly.
            self.limit = min(self.limit, 65535 - overhead)
        if not part.declared_length or (part.more and part.declared_length % 8):
            self.errors.add("invalid fragment length")
        if max(part.end, len(self.data)) > self.limit:
            self.errors.add("datagram limit")
            return
        if part.end > len(self.data):
            padding = bytes(part.end - len(self.data))
            self.data.extend(padding)
            self.marks.extend(padding)
        for pos, value in enumerate(captured[part.span.offset:part.span.end], part.offset):
            if not self.marks[pos]:
                self.marks[pos] = 1
                self.data[pos] = value
            elif self.data[pos] != value:
                self.marks[pos] = 2

    def finish(self, registry: FieldRegistry) -> FragmentMap:
        missing = tuple(_missing(self.fragments))
        tails = {p.end for p in self.fragments if not p.more}
        last_more = max((p.end for p in self.fragments if p.more), default=-1)
        if len(tails) > 1 or (tails and last_more >= min(tails)):
            self.errors.add("conflicting ends")
        conflicts = tuple(_conflicts(self.marks))
        if conflicts:
            self.errors.add("conflicting bytes")
        if missing:
            self.errors.add("incomplete")
        parts = tuple(self.fragments)
        if self.errors:
            return FragmentMap(parts, missing, conflicts, tuple(sorted(self.errors)))

        data = bytes(self.data)
        fields = []
        offset, key = 0, _body(self.version, self.proto)
        if self.version == 6:
            offset, key = _extensions(
                data, 0, len(data), self.proto, fields,
                count=self.header_count, consumed=self.header_bytes,
            )
        issues = tuple(f.value for f in fields if f.name == "diagnostic")
        upper = registry.decode(key, data[offset:]) if offset < len(data) else None
        return FragmentMap(parts, (), (), issues, data, tuple(fields), offset, upper)


def analyze_ip(
    frames: Iterable[CapturedFrame], registry: FieldRegistry | None = None, *,
    max_sets: int = 128, max_fragments: int = 128, max_bytes: int = 65535,
) -> Iterator[DecodedFrame | FragmentMap]:
    """Use one window per capture. Limits apply to identities, parts and bytes per identity.

    A supplied registry must already include link and IP decoders. Frames over
    budget remain visible with diagnostics and cannot complete a partial set.
    """
    if any(type(v) is not int or v <= 0 for v in (max_sets, max_fragments, max_bytes)):
        raise ValueError("Fragment limits must be positive integers")
    if registry is None:
        registry = FieldRegistry()
        register_link_decoders(registry)
        register_ip_decoders(registry)
    groups = {}
    for item in frames:
        frame = item.frame
        ref = FrameRef(item.source_id, frame.section, frame.interface, frame.ordinal, frame.source_offset)
        root = registry.decode(DispatchKey("link", frame.link_type), frame.captured)
        node = root
        tags = []
        while isinstance(node, ProtocolNode) and node.protocol not in ("ipv4", "ipv6"):
            if node.protocol == "vlan":
                tags.extend(f.value for f in node.fields if f.name == "id")
            if not node.children:
                break
            node = node.children[0]
        if not isinstance(node, ProtocolNode) or node.protocol not in ("ipv4", "ipv6"):
            yield DecodedFrame(ref, root, ())
            continue
        values = {f.name: f.value for f in node.fields}
        issues = [f.value for f in node.fields if f.name == "diagnostic"]
        if not (values.get("offset") or values.get("more")):
            yield DecodedFrame(ref, root, tuple(issues))
            continue

        version = values["version"]
        # The IPv6 identification space is shared across next headers.
        key = (
            ref.source_id, ref.section, ref.interface, tuple(tags), version,
            values["src"], values["dst"], values["id"], values.get("proto"),
        )
        proto = values["proto"] if version == 4 else values["next"]
        if key not in groups:
            if len(groups) >= max_sets:
                yield DecodedFrame(ref, root, (*issues, "fragment set limit"))
                continue
            groups[key] = _Assembly(version, proto, min(65535, max_bytes))
        group = groups[key]
        if len(group.fragments) >= max_fragments:
            group.errors.add("fragment count limit")
        else:
            if version == 4:
                start = node.span.offset + values["header_length"]
                end = node.span.offset + values["length"]
            else:
                start = next(f.span.end for f in node.fields if f.name == "id")
                end = node.span.offset + 40 + values["payload_length"]
            span = ByteSpan(start, min(end, node.span.end) - start)
            part = Fragment(ref, span, values["offset"], end - start, values["more"], proto)
            group.add(part, frame.captured, node)
        issues.extend(sorted(group.errors))
        yield DecodedFrame(ref, root, tuple(issues))
    for group in groups.values():
        yield group.finish(registry)
