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
from .classic_file import ClassicFile, ClassicHeader, ClassicRecord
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


def classic_frames(stream: BinaryIO) -> Iterator[FramePacket]:
    reader = ClassicFile(stream)
    scale = Fraction(1, 1_000_000 if reader.header.precision == "us" else 1_000_000_000)
    unit = 1000 if reader.header.precision == "us" else 1
    for ordinal, record in enumerate(reader):
        yield FramePacket(0, 0, ordinal, record.offset, record.timestamp_ns // unit,
                          scale, record.link_type, record.original_length, record.data)


def block_frames(stream: BinaryIO, *, on_loss: Callable[[int], None] | None = None
                 ) -> Iterator[FramePacket]:
    ordinal = 0
    for section_id, section in enumerate(BlockFile.read(stream).sections):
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
                              record.data)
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
        source = CaptureSource(source_id, classic_frames(stream))
        self.add_source(source)
        return source

    def add_block(self, source_id: str, stream: BinaryIO) -> CaptureSource:
        source = CaptureSource(source_id, ())
        source.frames = block_frames(stream, on_loss=source.report_loss)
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
            self.stop_reason = "exhausted"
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
        sections: list[Section] = []
        for item in self.frames:
            frame = item.frame
            scale = frame.timestamp_scale
            if scale is None:
                options = ()
            else:
                options = None
                for base, flag in ((10, 0), (2, 128)):
                    for exponent in range(128):
                        if scale == Fraction(1, base ** exponent):
                            options = (Option(9, bytes([flag | exponent])),)
                            break
                    if options is not None:
                        break
                if options is None:
                    raise CaptureFlowError("clock resolution cannot be encoded in block format")
            interface = Interface(frame.link_type, max(1, frame.captured_length), options)
            packet = Packet(frame.captured, frame.original_length,
                            timestamp_ticks=frame.timestamp_ticks,
                            simple=frame.timestamp_ticks is None)
            sections.append(Section(blocks=[interface, packet]))
        return BlockFile(sections).to_bytes()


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
