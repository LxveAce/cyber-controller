"""Bounded, offline capture sessions over packet files and supplied frames."""

from __future__ import annotations

import heapq
import io
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator

from .block_file import BlockFile, Interface, Option, Packet, Section
from .classic_file import ClassicFile, ClassicHeader, ClassicRecord, IncompleteRecord
from .frame_model import FramePacket


class CaptureFlowError(ValueError):
    """A source, limit, or output cannot be represented safely."""


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    source_id: str
    frame: FramePacket


@dataclass(slots=True)
class CaptureSource:
    source_id: str
    frames: Iterable[FramePacket]
    reported_loss: int = 0
    limit_loss: int = 0
    damage: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.source_id or not isinstance(self.source_id, str):
            raise CaptureFlowError("source ID must be a nonempty string")
        if any(type(value) is not int or value < 0
               for value in (self.reported_loss, self.limit_loss)):
            raise CaptureFlowError("loss counts must be nonnegative integers")

    def report_loss(self, count: int = 1) -> None:
        if type(count) is not int or count < 0:
            raise CaptureFlowError("loss count must be nonnegative")
        self.reported_loss += count


@dataclass(slots=True)
class FrameRead(Iterator[FramePacket]):
    """Iterate strictly, or consume frames and inspect damage at the end."""

    frames: Iterator[FramePacket]
    damage: list[str]

    def __next__(self) -> FramePacket:
        try:
            return next(self.frames)
        except StopIteration:
            if self.damage:
                raise IncompleteRecord(self.damage[0]) from None
            raise


def classic_frames(stream: BinaryIO) -> FrameRead:
    damage = []
    return FrameRead(_classic_records(stream, damage), damage)


def _classic_records(stream: BinaryIO, damage: list[str]) -> Iterator[FramePacket]:
    reader = ClassicFile(stream)
    scale = Fraction(1, 1_000_000 if reader.header.precision == "us" else 1_000_000_000)
    unit = 1000 if reader.header.precision == "us" else 1
    interfaces = (Interface(reader.header.link_type, reader.header.snaplen,
                            (Option(9, bytes([6 if unit == 1000 else 9])),)),)
    try:
        for ordinal, record in enumerate(reader):
            yield FramePacket(0, 0, ordinal, record.offset, record.timestamp_ns // unit,
                              scale, record.link_type, record.original_length, record.data,
                              interfaces)
    except IncompleteRecord:
        damage.append(f"truncated record at offset {reader.record_offset}")


def block_frames(stream: BinaryIO, *, on_loss: Callable[[int], None] | None = None) -> FrameRead:
    damage = []
    return FrameRead(_block_records(stream, damage, on_loss), damage)


def _block_records(stream: BinaryIO, damage: list[str],
                   on_loss: Callable[[int], None] | None) -> Iterator[FramePacket]:
    ordinal = 0
    capture = BlockFile.read(stream, recover=True)
    if capture.damage:
        damage.append(capture.damage)
    for section_id, section in enumerate(capture.sections):
        interfaces = tuple(section.interfaces)
        for record in section.packets:
            if record.drop_count is not None and on_loss is not None:
                on_loss(record.drop_count)
            interface = record.interface
            if interface is None:
                raise CaptureFlowError("packet has no interface")
            scale = interface.timestamp_resolution if record.timestamp_ticks is not None else None
            ticks = record.timestamp_ticks
            if ticks is not None:
                ticks += interface.timestamp_offset / scale
                if ticks.denominator != 1:
                    raise CaptureFlowError("interface clock offset is not representable")
                ticks = int(ticks)
            yield FramePacket(section_id, record.interface_id, ordinal, record.offset,
                              ticks, scale, interface.link_type, record.original_length,
                              record.data, interfaces)
            ordinal += 1


def loopback_frames(records: Iterable[tuple[int, bytes]], *, link_type: int = 1,
                    scale: Fraction = Fraction(1, 1_000_000_000)) -> Iterator[FramePacket]:
    for ordinal, (ticks, data) in enumerate(records):
        yield FramePacket(0, 0, ordinal, None, ticks, scale, link_type, len(data), data)


@dataclass(slots=True)
class CaptureFlow:
    max_bytes: int
    max_frames: int
    sources: dict[str, CaptureSource] = field(default_factory=dict)
    frames: list[CapturedFrame] = field(default_factory=list)
    captured_bytes: int = 0
    stop_reason: str | None = None

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in (self.max_bytes, self.max_frames)):
            raise CaptureFlowError("limits must be nonnegative integers")

    def add_source(self, source: CaptureSource) -> None:
        if source.source_id in self.sources:
            raise CaptureFlowError("duplicate source ID")
        if self.frames or self.stop_reason is not None:
            raise CaptureFlowError("session already started")
        self.sources[source.source_id] = source

    def add_classic(self, source_id: str, stream: BinaryIO) -> CaptureSource:
        result = classic_frames(stream)
        source = CaptureSource(source_id, result.frames, damage=result.damage)
        self.add_source(source)
        return source

    def add_block(self, source_id: str, stream: BinaryIO) -> CaptureSource:
        source = CaptureSource(source_id, ())
        result = block_frames(stream, on_loss=source.report_loss)
        source.frames, source.damage = result.frames, result.damage
        self.add_source(source)
        return source

    def add_loopback(self, source_id: str, records: Iterable[tuple[int, bytes]],
                     *, link_type: int = 1,
                     scale: Fraction = Fraction(1, 1_000_000_000)) -> CaptureSource:
        source = CaptureSource(source_id, loopback_frames(records, link_type=link_type,
                                                          scale=scale))
        self.add_source(source)
        return source

    def run(self) -> tuple[CapturedFrame, ...]:
        if self.frames or self.stop_reason is not None:
            raise CaptureFlowError("session already run")
        streams = {name: iter(source.frames) for name, source in self.sources.items()}
        queue: list[tuple[tuple[bool, Fraction], int, int, str, FramePacket]] = []
        order = {name: index for index, name in enumerate(streams)}
        last_clock: dict[str, tuple[bool, Fraction]] = {}

        def advance(name: str, sequence: int) -> None:
            try:
                frame = next(streams[name])
            except StopIteration:
                return
            if not isinstance(frame, FramePacket):
                raise CaptureFlowError("source yielded a non-frame")
            clock = (frame.timestamp_ticks is None,
                     Fraction(0) if frame.timestamp_ticks is None else
                     frame.timestamp_ticks * frame.timestamp_scale)
            if name in last_clock and clock < last_clock[name]:
                raise CaptureFlowError("source timestamps are out of order")
            last_clock[name] = clock
            heapq.heappush(queue, (clock, order[name], sequence, name, frame))

        for name in streams:
            advance(name, 0)
        while queue:
            if len(self.frames) >= self.max_frames:
                self.stop_reason = "frame_limit"
                break
            _, _, sequence, name, frame = heapq.heappop(queue)
            if self.captured_bytes + frame.captured_length > self.max_bytes:
                self.sources[name].limit_loss += 1
                self.stop_reason = "byte_limit"
                break
            self.frames.append(CapturedFrame(name, frame))
            self.captured_bytes += frame.captured_length
            advance(name, sequence + 1)
        if self.stop_reason is None:
            reasons = [f"{source.source_id}: {reason}" for source in self.sources.values()
                       for reason in source.damage]
            self.stop_reason = ", ".join(reasons) or "exhausted"
        return tuple(self.frames)

    @property
    def loss_counts(self) -> dict[str, tuple[int, int]]:
        return {name: (source.reported_loss, source.limit_loss)
                for name, source in self.sources.items()}

    def encode_classic(self, *, precision: str = "ns") -> bytes:
        if not self.frames:
            raise CaptureFlowError("capture is empty")
        link_types = {item.frame.link_type for item in self.frames}
        if len(link_types) != 1:
            raise CaptureFlowError("classic format requires one link type")
        records = []
        for item in self.frames:
            frame = item.frame
            if frame.timestamp_ticks is None:
                raise CaptureFlowError("classic format requires timestamps")
            nanoseconds = frame.timestamp_ticks * frame.timestamp_scale * 1_000_000_000
            if nanoseconds.denominator != 1 or nanoseconds < 0:
                raise CaptureFlowError("timestamp cannot be encoded in classic format")
            records.append(ClassicRecord(int(nanoseconds), frame.captured,
                                         frame.original_length, frame.link_type))
        output = io.BytesIO()
        ClassicFile.write(output, ClassicHeader("little", precision,
                                               max(len(item.frame.captured) for item in self.frames),
                                               next(iter(link_types))), records)
        return output.getvalue()

    def encode_block(self) -> bytes:
        # Each simple packet implicitly uses interface zero in its section.
        sections = []
        start = 0
        first = None
        for index, item in enumerate(self.frames):
            if item.frame.timestamp_ticks is not None:
                continue
            key = item.source_id, item.frame.section, item.frame.interface
            if first is not None and first != key:
                sections.append(self._section(self.frames[start:index], first))
                start = index
            first = key
        sections.append(self._section(self.frames[start:], first))
        return BlockFile(sections).to_bytes()

    @staticmethod
    def _section(frames: list[CapturedFrame], first: tuple[str, int, int] | None) -> Section:
        interfaces: dict[tuple[str, int, int], Interface] = {}
        for item in frames:
            frame = item.frame
            key = item.source_id, frame.section, frame.interface
            if key in interfaces:
                continue
            if frame.source_interfaces:
                # Preserve unused slots too. Interface numbers are positions within a section.
                for number, source in enumerate(frame.source_interfaces):
                    options = tuple(o for o in source.options if o.code == 9)
                    interfaces[item.source_id, frame.section, number] = Interface(
                        source.link_type, source.snap_length, options)
            else:
                interfaces[key] = Interface(frame.link_type, 0, _resolution(frame.timestamp_scale))

        ordered = list(interfaces)
        if first is not None:
            ordered.remove(first)
            ordered.insert(0, first)
        ids = {key: i for i, key in enumerate(ordered)}
        section = Section(blocks=[interfaces[key] for key in ordered])
        for item in frames:
            frame = item.frame
            key = item.source_id, frame.section, frame.interface
            interface = interfaces[key]
            if interface.link_type != frame.link_type:
                raise CaptureFlowError("inconsistent link type on interface")
            ticks = frame.timestamp_ticks
            if ticks is not None:
                exact = ticks * frame.timestamp_scale / interface.timestamp_resolution
                if exact.denominator != 1:
                    raise CaptureFlowError("timestamp cannot be represented on interface")
                ticks = int(exact)
            section.blocks.append(Packet(frame.captured, frame.original_length, ids[key],
                                         ticks, simple=ticks is None))
        return section


def _resolution(scale: Fraction | None) -> tuple[Option, ...]:
    if scale is None:
        return ()
    for base, flag in ((10, 0), (2, 128)):
        for exponent in range(128):
            if scale == Fraction(1, base ** exponent):
                return (Option(9, bytes([flag | exponent])),)
    raise CaptureFlowError("clock resolution cannot be encoded in block format")


@dataclass(slots=True)
class CaptureStore:
    directory: Path
    max_files: int
    max_bytes: int

    def save(self, name: str, data: bytes) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:pcap|pcapng)", name):
            raise CaptureFlowError("invalid capture file name")
        if type(data) is not bytes:
            raise CaptureFlowError("capture data must be bytes")
        if any(type(value) is not int or value < 0 for value in (self.max_files, self.max_bytes)):
            raise CaptureFlowError("store limits must be nonnegative integers")
        existing = [path for path in self.directory.iterdir() if path.is_file()
                    and path.suffix in (".pcap", ".pcapng")]
        if len(existing) >= self.max_files or sum(path.stat().st_size for path in existing) + len(data) > self.max_bytes:
            raise CaptureFlowError("capture store is full")
        destination = self.directory / name
        with destination.open("xb") as stream:
            stream.write(data)
        return destination
