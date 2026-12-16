"""Bounded statistics for offline frames and the current display selection."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from fractions import Fraction

from .capture_flow import CapturedFrame
from .display_query import DisplayQuery, Scalar
from .field_registry import DispatchKey, FieldRegistry, Opaque, ProtocolNode
from .frame_model import FramePacket


@dataclass(frozen=True, slots=True)
class DirectionTotals:
    packets: int = 0
    bytes: int = 0


@dataclass(frozen=True, slots=True)
class ConversationTotals:
    forward: DirectionTotals
    reverse: DirectionTotals


@dataclass(frozen=True, slots=True)
class ScopeStats:
    packets: int
    bytes: int
    protocol_hierarchy: dict[tuple[str, ...], DirectionTotals]
    endpoints: dict[str, DirectionTotals]
    conversations: dict[tuple[str, str, str], ConversationTotals]
    length_distribution: dict[str, DirectionTotals]
    time_buckets: dict[Fraction, DirectionTotals]
    unknown_time: DirectionTotals
    overflow: dict[str, DirectionTotals]


@dataclass(frozen=True, slots=True)
class TrafficStats:
    all: ScopeStats
    displayed: ScopeStats

    @classmethod
    def compute(
        cls,
        frames: Iterable[FramePacket | CapturedFrame],
        registry: FieldRegistry,
        *,
        display: str | DisplayQuery | None = None,
        bucket_width: Fraction = Fraction(1),
        max_groups: int = 1000,
    ) -> TrafficStats:
        if type(bucket_width) is not Fraction or bucket_width <= 0:
            raise ValueError("bucket width must be a positive Fraction")
        if type(max_groups) is not int or max_groups < 1:
            raise ValueError("max groups must be a positive integer")
        query = DisplayQuery(display) if isinstance(display, str) else display
        if query is not None and not isinstance(query, DisplayQuery):
            raise TypeError("display must be a query or expression")
        entire = _Scope(max_groups)
        selected = _Scope(max_groups)
        for item in frames:
            frame = item.frame if isinstance(item, CapturedFrame) else item
            if not isinstance(frame, FramePacket):
                raise TypeError("frames must contain frame records")
            tree = registry.decode(DispatchKey("link", frame.link_type), frame.captured)
            facts = _facts(tree)
            clock = (frame.timestamp_ticks * frame.timestamp_scale
                     if frame.timestamp_ticks is not None else None)
            entire.add(frame, facts, clock, bucket_width)
            if query is None or query.matches(facts.fields):
                selected.add(frame, facts, clock, bucket_width)
        return cls(entire.freeze(), selected.freeze())


@dataclass(slots=True)
class _Facts:
    fields: dict[str, Scalar | list[Scalar]] = field(default_factory=dict)
    paths: set[tuple[str, ...]] = field(default_factory=set)
    source: str | None = None
    destination: str | None = None
    protocol: str | None = None


def _facts(tree: ProtocolNode | Opaque) -> _Facts:
    facts = _Facts()

    def visit(node: ProtocolNode | Opaque, path: tuple[str, ...]) -> None:
        if isinstance(node, Opaque):
            facts.paths.add((*path, f"opaque:{node.key.namespace}:{node.key.value}"))
            return
        path = (*path, node.protocol)
        facts.paths.add(path)
        values = {item.name: item.value for item in node.fields}
        for item in node.fields:
            value = item.value.hex() if isinstance(item.value, bytes) else item.value
            key = f"{node.protocol}.{item.name}"
            previous = facts.fields.get(key)
            if previous is None:
                facts.fields[key] = value
            elif isinstance(previous, list):
                previous.append(value)
            else:
                facts.fields[key] = [previous, value]
        if node.protocol in ("ipv4", "ipv6", "eth"):
            source, destination = values.get("src"), values.get("dst")
            if isinstance(source, str) and isinstance(destination, str):
                facts.source, facts.destination = source, destination
        if node.protocol in ("tcp", "udp"):
            source_port, destination_port = values.get("src_port"), values.get("dst_port")
            if facts.source is not None and type(source_port) is int and type(destination_port) is int:
                source = f"[{facts.source}]" if ":" in facts.source else facts.source
                destination = f"[{facts.destination}]" if ":" in facts.destination else facts.destination
                facts.source = f"{source}:{source_port}"
                facts.destination = f"{destination}:{destination_port}"
                facts.protocol = node.protocol
        for child in node.children:
            visit(child, path)

    visit(tree, ())
    return facts


def _length_band(length: int) -> str:
    for ceiling in (64, 128, 256, 512, 1024, 1518):
        if length <= ceiling:
            return f"<= {ceiling}"
    return "> 1518"


class _Scope:
    def __init__(self, max_groups: int) -> None:
        self.max_groups = max_groups
        self.packets = 0
        self.bytes = 0
        self.tables: dict[str, dict] = {
            "protocol_hierarchy": {}, "endpoints": {}, "conversations": {},
            "length_distribution": {}, "time_buckets": {},
        }
        self.overflow: dict[str, DirectionTotals] = {}
        self.unknown_time = DirectionTotals()

    def _add(self, table: str, key: object, length: int, reverse: bool = False) -> None:
        rows = self.tables[table]
        if key not in rows and len(rows) >= self.max_groups:
            prior = self.overflow.get(table, DirectionTotals())
            self.overflow[table] = DirectionTotals(prior.packets + 1, prior.bytes + length)
            return
        if table == "conversations":
            prior = rows.get(key, ConversationTotals(DirectionTotals(), DirectionTotals()))
            side = prior.reverse if reverse else prior.forward
            updated = DirectionTotals(side.packets + 1, side.bytes + length)
            rows[key] = (ConversationTotals(prior.forward, updated) if reverse
                         else ConversationTotals(updated, prior.reverse))
        else:
            prior = rows.get(key, DirectionTotals())
            rows[key] = DirectionTotals(prior.packets + 1, prior.bytes + length)

    def add(self, frame: FramePacket, facts: _Facts, clock: Fraction | None,
            width: Fraction) -> None:
        length = frame.original_length
        self.packets += 1
        self.bytes += length
        for path in sorted(facts.paths):
            self._add("protocol_hierarchy", path, length)
        if facts.source is not None and facts.destination is not None:
            self._add("endpoints", facts.source, length)
            self._add("endpoints", facts.destination, length)
            first, second = sorted((facts.source, facts.destination))
            self._add("conversations", (facts.protocol or "address", first, second),
                      length, facts.source != first)
        self._add("length_distribution", _length_band(length), length)
        if clock is None:
            self.unknown_time = DirectionTotals(self.unknown_time.packets + 1,
                                                self.unknown_time.bytes + length)
        else:
            self._add("time_buckets", (clock // width) * width, length)

    def freeze(self) -> ScopeStats:
        return ScopeStats(self.packets, self.bytes, **self.tables,
                          unknown_time=self.unknown_time, overflow=self.overflow)
