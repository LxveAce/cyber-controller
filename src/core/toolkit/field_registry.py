"""Dispatch frame bytes to registered decoders.

Decoders report spans relative to their input and return None for data they
cannot interpret. The resulting tree uses offsets from the start of the frame.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

type FieldValue = bool | int | float | str | bytes


@dataclass(frozen=True, slots=True)
class DispatchKey:
    namespace: str
    value: int | str


@dataclass(frozen=True, slots=True)
class ByteSpan:
    offset: int
    length: int

    def __post_init__(self) -> None:
        if any(type(n) is not int or n < 0 for n in (self.offset, self.length)):
            raise ValueError("Byte offsets and lengths must be nonnegative integers")

    @property
    def end(self) -> int:
        return self.offset + self.length

    def within(self, parent: ByteSpan) -> ByteSpan:
        if self.end > parent.length:
            raise ValueError("Byte span extends beyond decoder input")
        return ByteSpan(parent.offset + self.offset, self.length)


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    value: FieldValue
    span: ByteSpan


@dataclass(frozen=True, slots=True)
class Payload:
    key: DispatchKey
    span: ByteSpan


@dataclass(frozen=True, slots=True)
class Layer:
    """Fields may share bytes. Payloads occupy disjoint spans in wire order."""

    fields: tuple[Field, ...] = ()
    payloads: tuple[Payload, ...] = ()


@dataclass(frozen=True, slots=True)
class Decoder:
    protocol: str
    version: int
    fields: Mapping[str, type[FieldValue]]
    decode: Callable[[bytes], Layer | None]


@dataclass(frozen=True, slots=True)
class Opaque:
    key: DispatchKey
    span: ByteSpan
    data: bytes
    reason: Literal["unknown", "depth", "undecoded"]


@dataclass(frozen=True, slots=True)
class ProtocolNode:
    protocol: str
    version: int
    span: ByteSpan
    fields: tuple[Field, ...]
    children: tuple[ProtocolNode | Opaque, ...]


class FieldRegistry:
    """Each dispatch key selects exactly one protocol version."""

    def __init__(self, *, max_depth: int = 16) -> None:
        if type(max_depth) is not int or not 0 <= max_depth <= 64:
            raise ValueError("Decoder depth must be an integer between 0 and 64")
        self._max_depth = max_depth
        self._decoders: dict[DispatchKey, Decoder] = {}
        self._versions: set[tuple[str, int]] = set()

    def register(
        self,
        protocol: str,
        version: int,
        keys: tuple[DispatchKey, ...],
        fields: Mapping[str, type[FieldValue]],
        decode: Callable[[bytes], Layer | None],
    ) -> None:
        if not protocol.strip() or type(version) is not int or version < 1:
            raise ValueError("A protocol name and positive integer version are required")
        if (protocol, version) in self._versions:
            raise ValueError(f"Already registered {protocol} version {version}")
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("Provide one or more distinct dispatch keys")
        for key in keys:
            if not key.namespace.strip() or key in self._decoders:
                raise ValueError(f"Invalid or conflicting dispatch key {key}")
        for name, kind in fields.items():
            if not name.strip() or kind not in (bool, int, float, str, bytes):
                raise ValueError(f"Invalid field definition for {name!r}")

        decoder = Decoder(protocol, version, MappingProxyType(dict(fields)), decode)
        self._decoders.update(dict.fromkeys(keys, decoder))
        self._versions.add((protocol, version))

    def lookup(self, key: DispatchKey) -> Decoder | None:
        return self._decoders.get(key)

    def decode(self, key: DispatchKey, data: bytes) -> ProtocolNode | Opaque:
        return self._decode(key, data, ByteSpan(0, len(data)), self._max_depth)

    def _decode(
        self, key: DispatchKey, data: bytes, span: ByteSpan, remaining: int
    ) -> ProtocolNode | Opaque:
        if not remaining:
            return Opaque(key, span, data, "depth")
        decoder = self.lookup(key)
        if decoder is None:
            return Opaque(key, span, data, "unknown")
        layer = decoder.decode(data)
        if layer is None:
            return Opaque(key, span, data, "undecoded")

        fields = []
        for field in layer.fields:
            if type(field.value) is not decoder.fields.get(field.name):
                raise ValueError(f"Field does not match schema for {decoder.protocol}.{field.name}")
            fields.append(Field(field.name, field.value, field.span.within(span)))

        children = []
        end = 0
        for payload in layer.payloads:
            local = payload.span
            if local.offset < end or not local.length:
                raise ValueError("Payload spans must be nonempty and ordered without overlap")
            child_span = local.within(span)
            end = local.end
            children.append(
                self._decode(payload.key, data[local.offset:end], child_span, remaining - 1)
            )
        return ProtocolNode(decoder.protocol, decoder.version, span, tuple(fields), tuple(children))
