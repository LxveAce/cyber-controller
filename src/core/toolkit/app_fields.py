"""Bounded application metadata from recorded transport payloads."""

from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass

from .field_registry import ByteSpan, Field


MAX_RECORD = 65535
MAX_ITEMS = 128


@dataclass(frozen=True, slots=True)
class OpaquePart:
    kind: str
    span: ByteSpan


@dataclass(frozen=True, slots=True)
class FieldTree:
    name: str
    fields: tuple[Field, ...]
    children: tuple[FieldTree, ...] = ()


@dataclass(frozen=True, slots=True)
class AppRecord:
    protocol: str
    fields: tuple[Field, ...]
    diagnostics: tuple[str, ...]
    opaque: tuple[OpaquePart, ...] = ()
    complete: bool = True

    @property
    def tree(self) -> FieldTree:
        direct = []
        grouped: dict[str, list[Field]] = {}
        for field in self.fields:
            if "." in field.name:
                branch, name = field.name.split(".", 1)
                grouped.setdefault(branch, []).append(Field(name, field.value, field.span))
            else:
                direct.append(field)
        children = tuple(FieldTree(name, tuple(fields)) for name, fields in grouped.items())
        return FieldTree(self.protocol, tuple(direct), children)


def _field(name: str, value: int | str, start: int, size: int, base: int) -> Field:
    return Field(name, value, ByteSpan(base + start, size))


def _name(data: bytes, start: int) -> tuple[str, int]:
    labels = []
    visited = set()
    cursor = start
    next_cursor = None
    for _ in range(MAX_ITEMS):
        if cursor >= len(data):
            raise ValueError("truncated DNS name")
        if cursor in visited:
            raise ValueError("DNS compression cycle")
        visited.add(cursor)
        size = data[cursor]
        if size & 0xC0 == 0xC0:
            if cursor + 1 >= len(data):
                raise ValueError("truncated DNS pointer")
            target = ((size & 0x3F) << 8) | data[cursor + 1]
            if target >= len(data):
                raise ValueError("DNS pointer out of bounds")
            if next_cursor is None:
                next_cursor = cursor + 2
            cursor = target
            continue
        if size & 0xC0 or size > 63:
            raise ValueError("invalid DNS label")
        cursor += 1
        if not size:
            return ".".join(labels) or ".", next_cursor or cursor
        if cursor + size > len(data):
            raise ValueError("truncated DNS label")
        label = data[cursor:cursor + size]
        labels.append(label.decode("ascii", "backslashreplace"))
        if sum(map(len, labels)) + len(labels) > 255:
            raise ValueError("DNS name too long")
        cursor += size
    raise ValueError("DNS name limit")


def parse_dns(data: bytes, *, offset: int = 0) -> AppRecord:
    if len(data) > MAX_RECORD:
        return AppRecord("dns", (), ("DNS record limit",), complete=False)
    if len(data) < 12:
        return AppRecord("dns", (), ("truncated DNS header",), complete=False)
    fields = []
    issues = []
    identifier, flags, qd, an, ns, ar = struct.unpack_from("!6H", data)
    for name, value, pos in (("id", identifier, 0), ("flags", flags, 2),
                             ("questions", qd, 4), ("answers", an, 6),
                             ("authority", ns, 8), ("additional", ar, 10)):
        fields.append(_field(name, value, pos, 2, offset))
    pos = 12
    for section, count in (("question", qd), ("answer", an),
                           ("authority", ns), ("additional", ar)):
        if count > MAX_ITEMS or len(fields) + count * 3 > MAX_ITEMS * 4:
            issues.append("DNS item limit")
            break
        for _ in range(count):
            start = pos
            try:
                name, pos = _name(data, pos)
            except ValueError as error:
                issues.append(str(error))
                return AppRecord("dns", tuple(fields), tuple(issues), complete=False)
            fields.append(_field(f"{section}.name", name, start, pos - start, offset))
            minimum = 4 if section == "question" else 10
            if pos + minimum > len(data):
                issues.append("truncated DNS item")
                return AppRecord("dns", tuple(fields), tuple(issues), complete=False)
            kind, record_class = struct.unpack_from("!HH", data, pos)
            fields.append(_field(f"{section}.type", kind, pos, 2, offset))
            fields.append(_field(f"{section}.class", record_class, pos + 2, 2, offset))
            pos += 4
            if section == "question":
                continue
            ttl, size = struct.unpack_from("!IH", data, pos)
            fields.append(_field(f"{section}.ttl", ttl, pos, 4, offset))
            fields.append(_field(f"{section}.length", size, pos + 4, 2, offset))
            pos += 6
            if pos + size > len(data):
                issues.append("truncated DNS value")
                return AppRecord("dns", tuple(fields), tuple(issues), complete=False)
            if kind in (1, 28) and size == (4 if kind == 1 else 16):
                address = str(ipaddress.ip_address(data[pos:pos + size]))
                fields.append(_field(f"{section}.address", address, pos, size, offset))
            pos += size
    return AppRecord("dns", tuple(fields), tuple(issues), complete=not issues)


def parse_dhcp(data: bytes, *, offset: int = 0) -> AppRecord:
    if len(data) > MAX_RECORD:
        return AppRecord("dhcp", (), ("DHCP record limit",), complete=False)
    if len(data) < 240:
        return AppRecord("dhcp", (), ("truncated DHCP header",), complete=False)
    fields = [_field("op", data[0], 0, 1, offset),
              _field("transaction_id", int.from_bytes(data[4:8], "big"), 4, 4, offset)]
    if data[236:240] != b"\x63\x82\x53\x63":
        return AppRecord("dhcp", tuple(fields), ("invalid DHCP cookie",), complete=False)
    pos = 240
    issues = []
    items = 0
    while pos < len(data) and items < MAX_ITEMS:
        kind = data[pos]
        if kind == 255:
            fields.append(_field("option.end", kind, pos, 1, offset))
            break
        if kind == 0:
            pos += 1
            continue
        if pos + 1 >= len(data):
            issues.append("truncated DHCP option length")
            break
        size = data[pos + 1]
        if pos + 2 + size > len(data):
            issues.append("truncated DHCP option")
            break
        fields.append(_field("option.code", kind, pos, 1, offset))
        fields.append(_field("option.length", size, pos + 1, 1, offset))
        if kind == 53 and size == 1:
            fields.append(_field("message_type", data[pos + 2], pos + 2, 1, offset))
        elif kind == 51 and size == 4:
            fields.append(_field("lease_seconds", int.from_bytes(data[pos + 2:pos + 6], "big"),
                                 pos + 2, 4, offset))
        elif kind == 54 and size == 4:
            fields.append(_field("server", str(ipaddress.IPv4Address(data[pos + 2:pos + 6])),
                                 pos + 2, 4, offset))
        pos += size + 2
        items += 1
    else:
        if items == MAX_ITEMS:
            issues.append("DHCP option limit")
        else:
            issues.append("missing DHCP option end")
    return AppRecord("dhcp", tuple(fields), tuple(issues), complete=not issues)


def parse_tls(data: bytes, *, offset: int = 0) -> AppRecord:
    if len(data) > MAX_RECORD:
        return AppRecord("tls", (), ("TLS record limit",), complete=False)
    fields = []
    opaque = []
    issues = []
    pos = 0
    while pos < len(data) and len(opaque) < MAX_ITEMS:
        if len(data) - pos < 5:
            issues.append("partial TLS header")
            break
        kind, version, size = struct.unpack_from("!BHH", data, pos)
        fields.extend((_field("content_type", kind, pos, 1, offset),
                       _field("version", version, pos + 1, 2, offset),
                       _field("record_length", size, pos + 3, 2, offset)))
        if size > 18432:
            issues.append("TLS record length limit")
            break
        available = min(size, len(data) - pos - 5)
        opaque.append(OpaquePart("encrypted" if kind == 23 else "unparsed TLS content",
                                 ByteSpan(offset + pos + 5, available)))
        pos += 5 + available
        if available < size:
            issues.append("partial TLS record")
            break
    if len(opaque) == MAX_ITEMS and pos < len(data):
        issues.append("TLS record count limit")
    return AppRecord("tls", tuple(fields), tuple(issues), tuple(opaque), not issues)


class AppFields:
    """Decode one datagram or a sequence of HTTP header chunks."""

    def __init__(self) -> None:
        self._http = bytearray()
        self._http_offset = 0

    def parse(self, protocol: str, data: bytes, *, offset: int = 0) -> AppRecord:
        if protocol == "dns":
            return parse_dns(data, offset=offset)
        if protocol == "dhcp":
            return parse_dhcp(data, offset=offset)
        if protocol == "tls":
            return parse_tls(data, offset=offset)
        raise ValueError("Unsupported application protocol")

    def feed_http(self, data: bytes, *, offset: int = 0, final: bool = False) -> AppRecord:
        if self._http and offset != self._http_offset + len(self._http):
            incomplete = OpaquePart("incomplete HTTP headers", ByteSpan(
                self._http_offset, len(self._http)))
            self._http = bytearray()
            return AppRecord("http/1", (), ("HTTP stream gap",), (incomplete,), False)
        if not self._http:
            self._http_offset = offset
        if len(self._http) + len(data) > MAX_RECORD:
            incomplete = OpaquePart("incomplete HTTP headers", ByteSpan(
                self._http_offset, len(self._http)))
            self._http = bytearray()
            return AppRecord("http/1", (), ("HTTP header limit",), (incomplete,), False)
        self._http.extend(data)
        end = self._http.find(b"\r\n\r\n")
        if end < 0:
            if final:
                incomplete = OpaquePart("incomplete HTTP headers", ByteSpan(
                    self._http_offset, len(self._http)))
                self._http = bytearray()
                return AppRecord("http/1", (), ("incomplete HTTP headers",),
                                 (incomplete,), False)
            return AppRecord("http/1", (), ("partial HTTP headers",), complete=False)
        raw = bytes(self._http)
        base = self._http_offset
        self._http = bytearray()
        first_end = raw.find(b"\r\n")
        first = raw[:first_end]
        parts = first.split(b" ")
        fields = []
        issues = []
        if len(parts) < 3 or not (parts[0].startswith(b"HTTP/1.") or parts[-1].startswith(b"HTTP/1.")):
            issues.append("invalid HTTP start line")
        else:
            if parts[0].startswith(b"HTTP/1."):
                fields.append(_field("version", parts[0].decode("ascii", "replace"), 0,
                                     len(parts[0]), base))
                if parts[1].isdigit():
                    fields.append(_field("status", int(parts[1]), len(parts[0]) + 1,
                                         len(parts[1]), base))
            else:
                fields.append(_field("method", parts[0].decode("ascii", "replace"), 0,
                                     len(parts[0]), base))
                version_start = first.rfind(parts[-1])
                fields.append(_field("version", parts[-1].decode("ascii", "replace"),
                                     version_start, len(parts[-1]), base))
        pos = first_end + 2
        count = 0
        while pos < end and count < MAX_ITEMS:
            line_end = raw.find(b"\r\n", pos, end + 2)
            if line_end < 0:
                issues.append("invalid HTTP header")
                break
            line = raw[pos:line_end]
            colon = line.find(b":")
            if colon < 1:
                issues.append("invalid HTTP header")
            else:
                name = line[:colon].decode("ascii", "replace").lower()
                if name in ("content-type", "content-length", "transfer-encoding"):
                    fields.append(_field("header.name", name, pos, colon, base))
                    if name == "content-length":
                        value = line[colon + 1:].strip()
                        if value.isdigit():
                            value_start = pos + line.find(value, colon + 1)
                            fields.append(_field("content_length", int(value), value_start,
                                                 len(value), base))
            pos = line_end + 2
            count += 1
        if count == MAX_ITEMS:
            issues.append("HTTP header count limit")
        body_start = end + 4
        opaque = (OpaquePart("HTTP body", ByteSpan(base + body_start, len(raw) - body_start)),)
        return AppRecord("http/1", tuple(fields), tuple(issues), opaque, not issues)
