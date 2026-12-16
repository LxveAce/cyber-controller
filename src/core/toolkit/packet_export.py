"""Export selected local frames and bounded field projections."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from dataclasses import dataclass

from .capture_flow import CapturedFrame, CaptureFlow
from .display_query import DisplayQuery
from .field_registry import DispatchKey, FieldRegistry, Opaque, ProtocolNode
from .frame_model import FramePacket
from .traffic_stats import _facts


_METADATA = frozenset({"ordinal", "link_type", "captured_length", "original_length",
                       "timestamp_ticks", "timestamp_scale"})
_SHARE = _METADATA


@dataclass(frozen=True, slots=True)
class ExportResult:
    data: bytes
    selected: int
    omitted_frames: int
    omitted_fields: int


class PacketExport:
    """One selection for file and table exports over locally supplied frames."""

    def __init__(self, frames: Iterable[FramePacket | CapturedFrame], registry: FieldRegistry,
                 *, display: str | DisplayQuery | None = None) -> None:
        self.frames = tuple(item.frame if isinstance(item, CapturedFrame) else item
                            for item in frames)
        if any(not isinstance(frame, FramePacket) for frame in self.frames):
            raise TypeError("frames must contain frame records")
        self.registry = registry
        self.query = DisplayQuery(display) if isinstance(display, str) else display
        if self.query is not None and not isinstance(self.query, DisplayQuery):
            raise TypeError("display must be a query or expression")

    def _selected(self) -> tuple[tuple[FramePacket, ProtocolNode | Opaque], ...]:
        selected = []
        for frame in self.frames:
            tree = self.registry.decode(DispatchKey("link", frame.link_type), frame.captured)
            if self.query is None or self.query.matches(_facts(tree).fields):
                selected.append((frame, tree))
        return tuple(selected)

    def file(self, format: str, *, share: bool = False) -> ExportResult:
        if share:
            raise ValueError("share mode cannot export captured bytes")
        if format not in ("pcap", "pcapng"):
            raise ValueError("file format must be pcap or pcapng")
        selected = self._selected()
        flow = CaptureFlow(sum(frame.captured_length for frame, _ in selected), len(selected))
        flow.frames = [CapturedFrame("export", frame) for frame, _ in selected]
        data = flow.encode_classic() if format == "pcap" else flow.encode_block()
        return ExportResult(data, len(selected), len(self.frames) - len(selected), 0)

    def fields(self, format: str, names: Iterable[str], *, share: bool = False) -> ExportResult:
        if format not in ("csv", "jsonl", "text"):
            raise ValueError("field format must be csv, jsonl or text")
        columns = tuple(names)
        if not columns or len(columns) != len(set(columns)) or any(
                not isinstance(name, str) or not name for name in columns):
            raise ValueError("fields must be distinct nonempty names")
        if share and any(name not in _SHARE for name in columns):
            raise ValueError("share fields must be safe metadata")
        selected = self._selected()
        rows = []
        omitted = 0
        for frame, tree in selected:
            available = {
                "ordinal": frame.ordinal,
                "link_type": frame.link_type,
                "captured_length": frame.captured_length,
                "original_length": frame.original_length,
                "timestamp_ticks": frame.timestamp_ticks,
                "timestamp_scale": (None if frame.timestamp_scale is None else
                                    f"{frame.timestamp_scale.numerator}/{frame.timestamp_scale.denominator}"),
            }
            if not share:
                self._collect_fields(tree, available)
            row = {}
            for name in columns:
                if name not in available or available[name] is None:
                    omitted += 1
                else:
                    row[name] = available[name]
            rows.append(row)
        if format == "jsonl":
            output = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                             for row in rows)
        elif format == "csv":
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(columns)
            writer.writerows([self._csv_cell(row.get(name, "")) for name in columns]
                             for row in rows)
            output = stream.getvalue()
        else:
            output = "".join("\t".join(f"{name}={json.dumps(row[name], ensure_ascii=False)}"
                                         for name in columns if name in row) + "\n"
                             for row in rows)
        return ExportResult(output.encode("utf-8"), len(selected),
                            len(self.frames) - len(selected), omitted)

    @staticmethod
    def _csv_cell(value: object) -> object:
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
            return "'" + value
        return value

    @classmethod
    def _collect_fields(cls, tree: ProtocolNode | Opaque, output: dict[str, object]) -> None:
        if isinstance(tree, Opaque):
            return
        for field in tree.fields:
            key = f"{tree.protocol}.{field.name}"
            value = field.value.hex() if isinstance(field.value, bytes) else field.value
            if key in output:
                prior = output[key]
                output[key] = [*prior, value] if isinstance(prior, list) else [prior, value]
            else:
                output[key] = value
        for child in tree.children:
            cls._collect_fields(child, output)
