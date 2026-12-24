from __future__ import annotations

import csv
import io
import json
from fractions import Fraction

import pytest

from src.core.toolkit.block_file import BlockFile
from src.core.toolkit.capture_flow import block_frames
from src.core.toolkit.classic_file import ClassicFile
from src.core.toolkit.field_registry import ByteSpan, DispatchKey, Field, FieldRegistry, Layer
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.packet_export import PacketExport


def _registry() -> FieldRegistry:
    registry = FieldRegistry()
    registry.register("sample", 1, (DispatchKey("link", 1),), {"label": str},
                      lambda data: Layer((Field("label", data.decode("ascii"),
                                                ByteSpan(0, len(data))),)))
    return registry


def _frames() -> list[FramePacket]:
    return [
        FramePacket(0, 0, 0, 12, 17, Fraction(1, 1_000_000), 1, 4, b"=SUM"),
        FramePacket(0, 1, 1, 34, 19, Fraction(1, 1024), 147, 3, b"abc"),
        FramePacket(1, 0, 2, 56, 23, Fraction(1, 1_000_000_000), 1, 3, b"bob"),
    ]


def test_filtered_block_file_reopens_with_order_and_clock_scales():
    frames = _frames()
    result = PacketExport(frames, _registry(), display="sample.label").file("pcapng")
    reopened = list(block_frames(io.BytesIO(result.data)))
    assert [frame.captured for frame in reopened] == [b"=SUM", b"bob"]
    assert [(frame.timestamp_ticks, frame.timestamp_scale) for frame in reopened] == [
        (17, Fraction(1, 1_000_000)), (23, Fraction(1, 1_000_000_000))]
    assert (result.selected, result.omitted_frames) == (2, 1)
    section, = BlockFile.from_bytes(result.data).sections
    assert len(section.interfaces) == 2
    assert [packet.interface_id for packet in section.packets] == [0, 1]


def test_mixed_links_refuse_classic_file():
    with pytest.raises(ValueError, match="one link type"):
        PacketExport(_frames(), _registry()).file("pcap")


def test_classic_file_contains_selected_frames():
    result = PacketExport(_frames(), _registry(), display="sample.label").file("pcap")
    records = list(ClassicFile(io.BytesIO(result.data)))
    assert [record.data for record in records] == [b"=SUM", b"bob"]
    assert [record.timestamp_ns for record in records] == [17_000, 23]


def test_share_fields_exclude_raw_private_and_formulas():
    exporter = PacketExport(_frames(), _registry())
    for name in ("sample.label", "captured", "comment", "source_offset"):
        with pytest.raises(ValueError, match="safe metadata"):
            exporter.fields("csv", [name], share=True)
    with pytest.raises(ValueError, match="captured bytes"):
        exporter.file("pcapng", share=True)
    result = exporter.fields("csv", ["ordinal", "timestamp_scale"], share=True)
    assert list(csv.DictReader(io.StringIO(result.data.decode()))) == [
        {"ordinal": "0", "timestamp_scale": "1/1000000"},
        {"ordinal": "1", "timestamp_scale": "1/1024"},
        {"ordinal": "2", "timestamp_scale": "1/1000000000"},
    ]
    assert b"SUM" not in result.data and b"bob" not in result.data


def test_raw_projection_counts_omissions_and_escapes_csv_formula():
    exporter = PacketExport(_frames(), _registry())
    names = ["ordinal", "sample.label", "missing"]
    csv_result = exporter.fields("csv", names)
    assert csv_result.omitted_fields == 4
    assert list(csv.reader(io.StringIO(csv_result.data.decode())))[1][1] == "'=SUM"
    json_result = exporter.fields("jsonl", names)
    assert [row.get("sample.label") for row in map(json.loads, json_result.data.splitlines())] == [
        "=SUM", None, "bob"]
    text_result = exporter.fields("text", names)
    assert b"ordinal=0" in text_result.data
