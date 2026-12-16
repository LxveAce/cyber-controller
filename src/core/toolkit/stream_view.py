"""Bounded views of decoded transport payloads with capture-frame provenance."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .field_registry import Opaque
from .ip_tree import FrameRef
from .transport_tree import ConversationKey, Transport


@dataclass(frozen=True, slots=True)
class ByteRange:
    start: int
    end: int
    kind: Literal["data", "gap", "conflict", "duplicate"]
    data: bytes = b""
    frames: tuple[FrameRef, ...] = ()


@dataclass(frozen=True, slots=True)
class Datagram:
    data: bytes
    frames: tuple[FrameRef, ...]


@dataclass(frozen=True, slots=True)
class DirectionView:
    ranges: tuple[ByteRange, ...] = ()
    duplicates: tuple[ByteRange, ...] = ()
    datagrams: tuple[Datagram, ...] = ()
    limited: bool = False

    @property
    def known_prefix(self) -> bytes:
        prefix = bytearray()
        for part in self.ranges:
            if part.kind != "data":
                break
            prefix.extend(part.data)
        return bytes(prefix)


@dataclass(slots=True)
class _Direction:
    anchor: int | None = None
    beginning: int | None = None
    end: int | None = None
    bytes_by_offset: dict[int, tuple[int | None, set[FrameRef]]] = field(default_factory=dict)
    duplicate_offsets: set[int] = field(default_factory=set)
    datagrams: list[Datagram] = field(default_factory=list)
    limited: bool = False


def _frames(transport: Transport, span) -> tuple[FrameRef, ...]:
    return tuple(dict.fromkeys(source.ref for source in transport.source_spans(span)))


def _ranges(direction: _Direction) -> tuple[ByteRange, ...]:
    positions = sorted(direction.bytes_by_offset)
    if not positions:
        return ()
    start = min(positions[0], direction.beginning if direction.beginning is not None else positions[0])
    end = max(positions[-1] + 1, direction.end if direction.end is not None else positions[-1] + 1)
    result: list[ByteRange] = []
    run_start = start
    run_kind: Literal["data", "gap", "conflict"] = "gap"
    run_data = bytearray()
    run_frames: tuple[FrameRef, ...] = ()

    def flush(stop: int) -> None:
        if run_start < stop:
            result.append(ByteRange(run_start, stop, run_kind, bytes(run_data), run_frames))

    cursor = start
    for pos in positions:
        if cursor < pos:
            if run_kind != "gap":
                flush(cursor)
                run_start, run_kind, run_data, run_frames = cursor, "gap", bytearray(), ()
            cursor = pos
        value, sources = direction.bytes_by_offset[pos]
        kind = "conflict" if value is None else "data"
        refs = tuple(sorted(sources, key=lambda ref: (ref.source_id, ref.section, ref.interface,
                                                      ref.ordinal, ref.source_offset or 0)))
        if run_kind != kind or run_frames != refs:
            flush(pos)
            run_start, run_kind, run_data, run_frames = pos, kind, bytearray(), refs
        if value is not None:
            run_data.append(value)
        cursor = pos + 1
    if cursor < end:
        flush(cursor)
        run_start, run_kind, run_data, run_frames = cursor, "gap", bytearray(), ()
    flush(end)
    return tuple(result)


def _duplicates(direction: _Direction) -> tuple[ByteRange, ...]:
    result: list[ByteRange] = []
    for pos in sorted(direction.duplicate_offsets):
        refs = tuple(sorted(direction.bytes_by_offset[pos][1], key=lambda ref: (
            ref.source_id, ref.section, ref.interface, ref.ordinal, ref.source_offset or 0)))
        if result and result[-1].end == pos and result[-1].frames == refs:
            prior = result[-1]
            result[-1] = ByteRange(prior.start, pos + 1, "duplicate", frames=refs)
        else:
            result.append(ByteRange(pos, pos + 1, "duplicate", frames=refs))
    return tuple(result)


class StreamView:
    """Accumulate decoded transport records under their analysis session IDs.

    The caller supplies a distinct session ID to ``analyze_transport`` for each
    capture. A limit rejects whole payloads; it never discards earlier evidence.
    """

    def __init__(self, *, max_buffered_bytes: int = 1_048_576) -> None:
        if type(max_buffered_bytes) is not int or max_buffered_bytes < 1:
            raise ValueError("max_buffered_bytes must be positive")
        self.max_buffered_bytes = max_buffered_bytes
        self._directions: dict[tuple[ConversationKey, bool], _Direction] = {}
        self._size = 0

    def add(self, transport: Transport) -> bool:
        """Return false when a truncated or opaque record has no safe payload."""
        if transport.conversation is None or transport.reverse is None or transport.node is None:
            return False
        if any(item.name == "diagnostic" for item in transport.node.fields):
            return False
        key = (transport.conversation, transport.reverse)
        direction = self._directions.setdefault(key, _Direction())
        payloads = [child for child in transport.node.children
                    if isinstance(child, Opaque) and child.key.value == "data"]
        payload = payloads[0] if payloads else None
        data = payload.data if payload is not None else b""
        if transport.protocol == "udp":
            if payload is None and not any(item.name == "length" and item.value == 8
                                           for item in transport.node.fields):
                return False
            cost = max(1, len(data))
            if self._size + cost > self.max_buffered_bytes:
                direction.limited = True
                return False
            span = payload.span if payload is not None else transport.node.fields[0].span
            direction.datagrams.append(Datagram(data, _frames(transport, span)))
            self._size += cost
            return True
        if transport.protocol != "tcp":
            return False
        fields = {item.name: item.value for item in transport.node.fields}
        seq = fields["seq"]
        if direction.anchor is None:
            direction.anchor = seq
        relative = ((seq - direction.anchor + 2**31) % 2**32) - 2**31
        start = relative + int(fields["syn"])
        if not data and not fields["syn"] and not fields["fin"]:
            return False
        novel = sum(start + index not in direction.bytes_by_offset for index in range(len(data)))
        if self._size + novel > self.max_buffered_bytes:
            direction.limited = True
            return False
        if fields["syn"]:
            direction.beginning = start if direction.beginning is None else min(direction.beginning, start)
        if fields["fin"]:
            finish = start + len(data)
            direction.end = finish if direction.end is None else max(direction.end, finish)
        refs = _frames(transport, payload.span) if payload is not None else ()
        for index, value in enumerate(data):
            pos = start + index
            entry = direction.bytes_by_offset.get(pos)
            if entry is None:
                direction.bytes_by_offset[pos] = (value, set(refs))
                self._size += 1
            else:
                old, sources = entry
                sources.update(refs)
                if old == value:
                    direction.duplicate_offsets.add(pos)
                else:
                    direction.bytes_by_offset[pos] = (None, sources)
        return True

    def follow(self, conversation: ConversationKey, *, reverse: bool = False) -> DirectionView:
        direction = self._directions.get((conversation, reverse))
        if direction is None:
            return DirectionView()
        if conversation.protocol == "udp":
            return DirectionView(datagrams=tuple(direction.datagrams), limited=direction.limited)
        return DirectionView(_ranges(direction), _duplicates(direction), limited=direction.limited)

    @property
    def conversations(self) -> tuple[ConversationKey, ...]:
        return tuple(dict.fromkeys(key for key, _ in self._directions))
