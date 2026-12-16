"""Read bounded btsnoop H4 captures into privacy-preserving Bluetooth events."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import BinaryIO, Iterator


MAX_RECORD_BYTES = 1024 * 1024
_EPOCH_US = 0x00DC_DDB3_0F2F_8000


class HciReaderError(ValueError):
    """Malformed or unsupported btsnoop data."""


@dataclass(frozen=True)
class HciEvent:
    source: str
    timestamp_ns: int
    direction: str
    kind: str
    alias: str | None
    drop_count: int
    packet_type: int
    offset: int

    @property
    def summary(self) -> str:
        name = self.kind.replace("_", " ")
        return f"{name} {self.alias}" if self.alias else name


def _read_exact(stream: BinaryIO, size: int, offset: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        part = stream.read(size - len(data))
        if not part:
            raise HciReaderError(f"incomplete btsnoop data at offset {offset + len(data)}")
        data.extend(part)
    return bytes(data)


def _inquiry_addresses(code: int, params: bytes) -> list[bytes]:
    if not params:
        raise HciReaderError("incomplete inquiry result")
    count = params[0]
    width = {0x02: 13, 0x22: 14, 0x2F: 254}[code]
    if code == 0x2F and count != 1:
        raise HciReaderError("invalid extended inquiry count")
    if len(params) != 1 + count * width:
        raise HciReaderError("invalid inquiry result length")
    return [params[1 + index * 6:7 + index * 6] for index in range(count)]


def _le_addresses(params: bytes) -> list[bytes]:
    if len(params) < 2:
        raise HciReaderError("incomplete LE report")
    count = params[1]
    position = 2
    addresses = []
    for _ in range(count):
        if len(params) - position < 10:
            raise HciReaderError("incomplete LE report")
        address = params[position + 2:position + 8]
        data_size = params[position + 8]
        position += 10 + data_size
        if position > len(params):
            raise HciReaderError("incomplete LE payload")
        addresses.append(address)
    if position != len(params):
        raise HciReaderError("invalid LE report length")
    return addresses


class HciReader:
    """Stream H4 btsnoop records without exposing addresses or payloads."""

    def __init__(self, stream: BinaryIO, *, source: str):
        if not isinstance(source, str) or not source:
            raise ValueError("source is required")
        self.stream = stream
        self.source = source
        header = _read_exact(stream, 16, 0)
        if header[:8] != b"btsnoop\0" or struct.unpack(">II", header[8:]) != (1, 1002):
            raise HciReaderError("unsupported btsnoop header")
        self._offset = 16
        self._aliases: dict[bytes, str] = {}

    def _alias(self, address: bytes) -> str:
        if address not in self._aliases:
            self._aliases[address] = f"peer-{len(self._aliases) + 1}"
        return self._aliases[address]

    def records(self) -> Iterator[HciEvent]:
        while True:
            first = self.stream.read(1)
            if not first:
                return
            offset = self._offset
            header = first + _read_exact(self.stream, 23, offset + 1)
            original, included, flags, drops, timestamp_us = struct.unpack(">IIIIQ", header)
            if included > original or included > MAX_RECORD_BYTES:
                raise HciReaderError(f"invalid record length at offset {offset}")
            packet = _read_exact(self.stream, included, offset + 24)
            self._offset += 24 + included
            packet_type = packet[0] if packet else 0
            direction = "received" if flags & 1 else "sent"
            timestamp_ns = (timestamp_us - _EPOCH_US) * 1000
            kind = "opaque"
            addresses: list[bytes] = []
            if packet_type == 4:
                if len(packet) < 3 or len(packet) != 3 + packet[2]:
                    raise HciReaderError(f"invalid HCI event length at offset {offset}")
                code, params = packet[1], packet[3:]
                if code in (0x02, 0x22, 0x2F):
                    kind = "classic_inquiry"
                    addresses = _inquiry_addresses(code, params)
                elif code == 0x3E and params and params[0] == 0x02:
                    kind = "le_advertisement"
                    addresses = _le_addresses(params)
            for address in addresses:
                yield HciEvent(self.source, timestamp_ns, direction, kind,
                               self._alias(address), drops, packet_type, offset)
            if not addresses:
                yield HciEvent(self.source, timestamp_ns, direction, kind,
                               None, drops, packet_type, offset)
