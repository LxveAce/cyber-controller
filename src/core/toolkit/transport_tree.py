"""TCP and UDP fields, checksum verification and session-scoped conversations."""

from __future__ import annotations

import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal, NamedTuple

from .capture_flow import CapturedFrame
from .field_registry import (
    ByteSpan, DispatchKey, Field, FieldRegistry, Layer, Opaque, Payload, ProtocolNode,
)
from .ip_tree import DecodedFrame, FragmentMap, FrameRef, analyze_ip


_PROTOCOLS = {6: "tcp", 17: "udp"}
_FRAGMENT_LIMITS = {"fragment set limit", "fragment count limit"}
_FLAGS = ("fin", "syn", "rst", "psh", "ack", "urg", "ece", "cwr")
_OPTION_LENGTHS = {2: (4,), 3: (3,), 4: (2,), 5: (10, 18, 26, 34), 8: (10,)}


def _options(data: bytes, end: int) -> Iterator[Field]:
    pos = 20
    while pos < end:
        kind = data[pos]
        yield Field("option_kind", kind, ByteSpan(pos, 1))
        if kind == 0:
            if pos + 1 < end:
                yield Field("padding", data[pos + 1:end], ByteSpan(pos + 1, end - pos - 1))
            return
        if kind == 1:
            pos += 1
            continue
        if pos + 1 == end:
            yield Field("diagnostic", "missing option length", ByteSpan(pos, 1))
            return
        size = data[pos + 1]
        yield Field("option_length", size, ByteSpan(pos + 1, 1))
        if size < 2 or pos + size > end:
            yield Field("diagnostic", "invalid option length", ByteSpan(pos + 1, 1))
            yield Field("malformed", data[pos:end], ByteSpan(pos, end - pos))
            return
        if kind in _OPTION_LENGTHS and size not in _OPTION_LENGTHS[kind]:
            yield Field("diagnostic", "unexpected option length", ByteSpan(pos + 1, 1))
            yield Field("malformed", data[pos:pos + size], ByteSpan(pos, size))
        elif kind == 2:
            yield Field("mss", struct.unpack_from("!H", data, pos + 2)[0], ByteSpan(pos + 2, 2))
        elif kind == 3:
            yield Field("window_scale", data[pos + 2], ByteSpan(pos + 2, 1))
        elif kind == 4:
            yield Field("sack_permitted", True, ByteSpan(pos, 2))
        elif kind == 5:
            for block in range(pos + 2, pos + size, 8):
                left, right = struct.unpack_from("!II", data, block)
                yield Field("sack_left", left, ByteSpan(block, 4))
                yield Field("sack_right", right, ByteSpan(block + 4, 4))
        elif kind == 8:
            stamp, echo = struct.unpack_from("!II", data, pos + 2)
            yield Field("timestamp", stamp, ByteSpan(pos + 2, 4))
            yield Field("timestamp_echo", echo, ByteSpan(pos + 6, 4))
        else:
            yield Field("option", data[pos:pos + size], ByteSpan(pos, size))
        pos += size


def _ports(data: bytes) -> list[Field]:
    src, dst = struct.unpack_from("!HH", data)
    return [Field("src_port", src, ByteSpan(0, 2)), Field("dst_port", dst, ByteSpan(2, 2))]


def _tcp(data: bytes) -> Layer | None:
    if len(data) < 20:
        return None
    seq, ack, control, window, checksum, urgent = struct.unpack_from("!IIHHHH", data, 4)
    size = (control >> 12) * 4
    fields = [
        *_ports(data),
        Field("seq", seq, ByteSpan(4, 4)),
        Field("ack_number", ack, ByteSpan(8, 4)),
        Field("header_length", size, ByteSpan(12, 1)),
        Field("reserved", (control >> 9) & 7, ByteSpan(12, 1)),
        Field("flags", control & 0x1FF, ByteSpan(12, 2)),
        Field("window", window, ByteSpan(14, 2)),
        Field("checksum", checksum, ByteSpan(16, 2)),
        Field("urgent_pointer", urgent, ByteSpan(18, 2)),
    ]
    for bit, name in enumerate(_FLAGS):
        fields.append(Field(name, bool(control & (1 << bit)), ByteSpan(13, 1)))
    if not 20 <= size <= len(data):
        fields.append(Field("diagnostic", "invalid header length", ByteSpan(12, 1)))
        fields.append(Field("malformed", data[20:], ByteSpan(20, len(data) - 20)))
        return Layer(tuple(fields))
    fields.extend(_options(data, size))
    payloads = ()
    if size < len(data):
        payloads = (Payload(DispatchKey("tcp", "data"), ByteSpan(size, len(data) - size)),)
    return Layer(tuple(fields), payloads)


def _udp(data: bytes) -> Layer | None:
    if len(data) < 8:
        return None
    size, checksum = struct.unpack_from("!HH", data, 4)
    fields = [
        *_ports(data),
        Field("length", size, ByteSpan(4, 2)),
        Field("checksum", checksum, ByteSpan(6, 2)),
    ]
    payloads = []
    if not 8 <= size <= len(data):
        fields.append(Field("diagnostic", "invalid datagram length", ByteSpan(4, 2)))
        fields.append(Field("malformed", data[8:], ByteSpan(8, len(data) - 8)))
    else:
        if size > 8:
            payloads.append(Payload(DispatchKey("udp", "data"), ByteSpan(8, size - 8)))
        if size < len(data):
            tail = ByteSpan(size, len(data) - size)
            payloads.append(Payload(DispatchKey("udp", "trailing"), tail))
    return Layer(tuple(fields), tuple(payloads))


def register_transport_decoders(registry: FieldRegistry) -> None:
    """Install header decoders. Checksum verification also needs the IP context."""
    common = {"src_port": int, "dst_port": int, "checksum": int, "diagnostic": str,
              "malformed": bytes}
    registry.register(
        "tcp", 1, (DispatchKey("ip.proto", 6),),
        {**common, "seq": int, "ack_number": int, "header_length": int, "reserved": int,
         "flags": int, **dict.fromkeys(_FLAGS, bool), "window": int, "urgent_pointer": int,
         "option_kind": int, "option_length": int, "option": bytes, "padding": bytes,
         "mss": int, "window_scale": int, "sack_permitted": bool, "sack_left": int,
         "sack_right": int, "timestamp": int, "timestamp_echo": int}, _tcp,
    )
    registry.register("udp", 1, (DispatchKey("ip.proto", 17),), {**common, "length": int}, _udp)


class Endpoint(NamedTuple):
    address: str
    port: int


class ConversationKey(NamedTuple):
    session_id: str
    protocol: str
    first: Endpoint
    second: Endpoint


class SourceSpan(NamedTuple):
    ref: FrameRef
    span: ByteSpan


type ChecksumStatus = Literal["valid", "invalid", "absent", "unknown"]


@dataclass(frozen=True, slots=True)
class Transport:
    """Node spans are relative to the transport header. Sources use frame offsets."""

    protocol: str
    origin: SourceSpan | FragmentMap
    node: ProtocolNode | Opaque | None
    checksum_status: ChecksumStatus = "unknown"
    conversation: ConversationKey | None = None
    reverse: bool | None = None

    def source_spans(self, span: ByteSpan) -> tuple[SourceSpan, ...]:
        if self.node is None or span.end > self.node.span.end:
            raise ValueError("No transport bytes cover this span")
        if isinstance(self.origin, SourceSpan):
            return (SourceSpan(self.origin.ref, span.within(self.origin.span)),)
        start = self.origin.upper_offset + span.offset
        result = []
        for part in sorted(self.origin.fragments, key=lambda p: p.offset):
            left = max(start, part.offset)
            right = min(start + span.length, part.offset + part.span.length)
            if left < right:
                local = ByteSpan(left - part.offset, right - left)
                result.append(SourceSpan(part.ref, local.within(part.span)))
        return tuple(result)


def _checksum(src: str, dst: str, proto: int, data: bytes) -> ChecksumStatus:
    source = ip_address(src)
    length = len(data)
    if proto == 17:
        length, checksum = struct.unpack_from("!HH", data, 4)
        if not 8 <= length <= len(data):
            return "unknown"
        if not checksum:
            return "absent" if source.version == 4 else "invalid"
    if source.version == 4:
        suffix = struct.pack("!xBH", proto, length)
    else:
        suffix = struct.pack("!I3xB", length, proto)
    pseudo = source.packed + ip_address(dst).packed + suffix
    words = pseudo + data[:length] + bytes(length % 2)
    total = sum(word for word, in struct.iter_unpack("!H", words))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return "valid" if total == 0xFFFF else "invalid"


def _ip_header(frame: DecodedFrame) -> ProtocolNode | None:
    node = frame.tree
    while isinstance(node, ProtocolNode):
        if node.protocol in ("ipv4", "ipv6"):
            return node
        if not node.children:
            break
        node = node.children[0]
    return None


def analyze_transport(
    frames: Iterable[CapturedFrame], *, session_id: str,
) -> Iterator[Transport]:
    """Analyze one session at a time. Joined datagrams follow individual frames.

    Supply a new ID when endpoints are reused in a new session. Reverse means
    the source sorts after the destination in the bidirectional key.
    """
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("A session ID is required")
    registry = FieldRegistry()
    register_transport_decoders(registry)
    addresses: dict[FrameRef, tuple[str, str]] = {}
    for record in analyze_ip(frames):
        if isinstance(record, DecodedFrame):
            ip = _ip_header(record)
            if ip is None:
                continue
            values = {f.name: f.value for f in ip.fields}
            src, dst = values["src"], values["dst"]
            if values.get("more") or values.get("offset"):
                if _FRAGMENT_LIMITS.intersection(record.diagnostics):
                    continue
                if addresses.setdefault(record.ref, (src, dst)) != (src, dst):
                    raise ValueError("Fragment reference has conflicting IP addresses")
                continue
            proto = values.get("proto", values.get("next"))
            if proto not in _PROTOCOLS or not ip.children:
                continue
            body = ip.children[0]
            origin = SourceSpan(record.ref, body.span)
            if isinstance(body, Opaque) and body.key == DispatchKey("ip", "truncated"):
                yield Transport(_PROTOCOLS[proto], origin, None)
                continue
        else:
            first = record.fragments[0]
            if record.payload is None:
                if first.protocol in _PROTOCOLS:
                    yield Transport(_PROTOCOLS[first.protocol], record, None)
                continue
            src, dst = addresses[first.ref]
            body = record.upper
            origin = record
        if not isinstance(body, Opaque) or body.key.namespace != "ip.proto":
            continue
        proto = body.key.value
        if proto not in _PROTOCOLS:
            continue
        node = registry.decode(body.key, body.data)
        if isinstance(node, Opaque):
            yield Transport(_PROTOCOLS[proto], origin, node)
            continue
        fields = {f.name: f.value for f in node.fields}
        source = Endpoint(src, fields["src_port"])
        destination = Endpoint(dst, fields["dst_port"])
        key = ConversationKey(session_id, node.protocol, *sorted((source, destination)))
        status = _checksum(src, dst, proto, body.data)
        yield Transport(node.protocol, origin, node, status, key, source > destination)
