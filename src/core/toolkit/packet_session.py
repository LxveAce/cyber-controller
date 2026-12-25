"""Headless navigation and analysis of one offline packet source."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .app_fields import parse_dns
from .block_file import SECTION
from .capture_flow import CapturedFrame, block_frames, classic_frames
from .classic_file import ClassicFile
from .field_registry import DispatchKey, FieldRegistry, Opaque, ProtocolNode
from .frame_model import FramePacket
from .ip_tree import register_ip_decoders
from .link_tree import register_link_decoders
from .packet_export import ExportResult, PacketExport
from .packet_index import IndexRow, PacketIndex
from .rule_book import RuleBook
from .stream_view import DirectionView, StreamView
from .traffic_stats import TrafficStats
from .transport_tree import ConversationKey, analyze_transport, register_transport_decoders
from .wifi_tree import register_wifi_decoders


class _SessionRegistry(FieldRegistry):
    def decode(self, key: DispatchKey, data: bytes) -> ProtocolNode | Opaque:
        root = super().decode(key, data)

        def attach(node: ProtocolNode | Opaque) -> ProtocolNode | Opaque:
            if isinstance(node, Opaque):
                return node
            children = tuple(attach(child) for child in node.children)
            if node.protocol == "udp":
                ports = {field.name: field.value for field in node.fields}
                if 53 in (ports.get("src_port"), ports.get("dst_port")):
                    children = tuple(dns(child) for child in children)
            return ProtocolNode(node.protocol, node.version, node.span, node.fields, children)

        def dns(child: ProtocolNode | Opaque) -> ProtocolNode | Opaque:
            if not isinstance(child, Opaque) or child.key != DispatchKey("udp", "data"):
                return child
            record = parse_dns(child.data, offset=child.span.offset)
            if not record.complete:
                return child
            return ProtocolNode("dns", 1, child.span, record.fields, ())

        return attach(root)


def _registry() -> FieldRegistry:
    registry = _SessionRegistry()
    register_link_decoders(registry)
    register_ip_decoders(registry)
    register_transport_decoders(registry)
    register_wifi_decoders(registry)
    return registry


@dataclass(frozen=True, slots=True)
class FrameDetail:
    row: IndexRow
    frame: FramePacket
    tree: ProtocolNode | Opaque

    @property
    def captured(self) -> bytes:
        return self.frame.captured


class PacketSession:
    """One source revision with a shared named selection and owned index cursor.

    The source path identifies the bytes covered by the index digest. Injected
    frames must come from that source or from a caller-owned synthetic fixture.
    """

    def __init__(self, index: PacketIndex, frames: tuple[FramePacket, ...],
                 registry: FieldRegistry, filters: Mapping[str, str],
                 *, source_id: str = "file") -> None:
        if index.count() != len(frames):
            raise ValueError("index and frames have different lengths")
        self.index = index
        self.frames = frames
        self.registry = registry
        self.filters = dict(filters)
        self.source_id = source_id
        self.stop_reason: str | None = None
        self.display: str | None = None
        self._streams: StreamView | None = None
        self._closed = False

    @classmethod
    def from_frames(cls, source: Path, index_path: Path, frames: Iterable[FramePacket],
                    *, filters: Mapping[str, str] | None = None,
                    colours: RuleBook | None = None,
                    source_id: str = "file") -> PacketSession:
        records = tuple(frames)
        registry = _registry()
        named = dict(filters or {})
        index = PacketIndex.build(index_path, source, records, registry,
                                  filters=named, colours=colours)
        try:
            return cls(index, records, registry, named, source_id=source_id)
        except BaseException:
            index.close()
            raise

    @classmethod
    def from_file(cls, source: Path, index_path: Path, *,
                  filters: Mapping[str, str] | None = None,
                  colours: RuleBook | None = None) -> PacketSession:
        source = Path(source)
        with source.open("rb") as stream:
            magic = stream.read(4)
            stream.seek(0)
            if magic == SECTION.to_bytes(4):
                read = block_frames
            elif ClassicFile.recognizes(magic):
                read = classic_frames
            else:
                kind = f"unknown magic {magic.hex()}" if magic else "empty file"
                raise ValueError(f"Cannot open capture: {kind}")
            result = read(stream)
            frames = tuple(result.frames)
        session = cls.from_frames(source, index_path, frames, filters=filters, colours=colours)
        if result.damage:
            session.stop_reason = result.damage[0]
        return session

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("session is closed")

    def select(self, name: str | None) -> None:
        self._ensure_open()
        if name is not None and name not in self.filters:
            raise KeyError(name)
        self.display = name

    def count(self) -> int:
        self._ensure_open()
        return self.index.count(self.display)

    def page(self, offset: int = 0, *, limit: int = 256,
             sort: str = "source", descending: bool = False) -> tuple[IndexRow, ...]:
        self._ensure_open()
        return self.index.page(offset, limit=limit, filter_name=self.display,
                               sort=sort, descending=descending)

    def jump(self, row_id: int) -> FrameDetail | None:
        self._ensure_open()
        row = self.index.jump(row_id)
        if row is None:
            return None
        frame = self.frames[row_id - 1]
        tree = self.registry.decode(DispatchKey("link", frame.link_type), frame.captured)
        return FrameDetail(row, frame, tree)

    def statistics(self) -> TrafficStats:
        self._ensure_open()
        return TrafficStats.compute(self.frames, self.registry, display=self._expression())

    def exporter(self) -> PacketExport:
        self._ensure_open()
        return PacketExport(self.frames, self.registry, display=self._expression())

    def export_file(self, format: str) -> ExportResult:
        return self.exporter().file(format)

    def export_fields(self, format: str, names: Iterable[str],
                      *, share: bool = False) -> ExportResult:
        return self.exporter().fields(format, names, share=share)

    def _expression(self) -> str | None:
        return self.filters[self.display] if self.display is not None else None

    def _stream_view(self) -> StreamView:
        self._ensure_open()
        if self._streams is None:
            view = StreamView()
            captured = (CapturedFrame(self.source_id, frame) for frame in self.frames)
            for transport in analyze_transport(captured, session_id=self.source_id):
                view.add(transport)
            self._streams = view
        return self._streams

    @property
    def conversations(self) -> tuple[ConversationKey, ...]:
        return self._stream_view().conversations

    def follow(self, conversation: ConversationKey, *, reverse: bool = False) -> DirectionView:
        return self._stream_view().follow(conversation, reverse=reverse)

    def close(self) -> None:
        if not self._closed:
            self.index.close()
            self._streams = None
            self._closed = True

    def __enter__(self) -> PacketSession:
        self._ensure_open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
