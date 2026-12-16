from fractions import Fraction
from io import BytesIO
import struct

import pytest

from src.core.toolkit.block_file import BlockFile, Interface, Option, Packet, Section
from src.core.toolkit.capture_flow import (
    CaptureFlow, CaptureFlowError, CaptureSource, CaptureStore,
)
from src.core.toolkit.classic_file import ClassicFile, ClassicHeader, ClassicRecord
from src.core.toolkit.frame_model import FramePacket


def frame(ordinal, ticks, scale, data, *, link_type=1, offset=None, original=None):
    return FramePacket(0, 0, ordinal, offset, ticks, scale, link_type,
                       len(data) if original is None else original, data)


def test_three_sources_interleave_unequal_clocks_and_stop_at_byte_limit():
    classic = BytesIO()
    ClassicFile.write(classic, ClassicHeader("little", "us", 8, 1), [
        ClassicRecord(1_000_000_000, b"aa", 4, 1),
        ClassicRecord(4_000_000_000, b"dd", 2, 1),
    ])
    classic.seek(0)
    block = BytesIO(BlockFile([Section(blocks=[
        Interface(1, 8, (Option(9, b"\x03"),)),
        Packet(b"bb", 2, timestamp_ticks=1500,
               options=(Option(4, struct.pack("<Q", 2)),)),
        Packet(b"ee", 2, timestamp_ticks=5000),
    ])]).to_bytes())
    flow = CaptureFlow(max_bytes=6, max_frames=10)
    flow.add_classic("file", classic)
    flow.add_block("blocks", block)
    generated = flow.add_loopback("loop", [(2_000_000_000, b"cc"),
                                               (6_000_000_000, b"ff")])
    generated.report_loss(3)

    result = flow.run()

    assert [(item.source_id, item.frame.captured) for item in result] == [
        ("file", b"aa"), ("blocks", b"bb"), ("loop", b"cc")]
    assert [item.frame.timestamp_scale for item in result] == [
        Fraction(1, 1_000_000), Fraction(1, 1000), Fraction(1, 1_000_000_000)]
    assert result[0].frame.source_offset == 24
    assert result[0].frame.truncated
    assert result[1].frame.source_offset is not None
    assert result[2].frame.source_offset is None
    assert flow.captured_bytes == 6
    assert flow.stop_reason == "byte_limit"
    assert flow.loss_counts == {"file": (0, 1), "blocks": (2, 0), "loop": (3, 0)}


def test_both_formats_reopen_and_store_refuses_full_without_changing_files(tmp_path):
    flow = CaptureFlow(max_bytes=100, max_frames=10)
    flow.add_source(CaptureSource("injected", [
        frame(0, 1_000_000, Fraction(1, 1_000_000), b"a", original=3),
        frame(1, 2_000_000, Fraction(1, 1_000_000), b"b"),
    ]))
    flow.add_loopback("generated", [(1_500_000_000, b"c")])
    assert len(flow.run()) == 3

    classic = flow.encode_classic()
    blocks = flow.encode_block()
    assert [(record.data, record.original_length) for record in ClassicFile(BytesIO(classic))] == [
        (b"a", 3), (b"c", 1), (b"b", 1)]
    reopened = BlockFile.from_bytes(blocks)
    assert [packet.data for section in reopened.sections for packet in section.packets] == [
        b"a", b"c", b"b"]
    assert [packet.timestamp for section in reopened.sections for packet in section.packets] == [
        Fraction(1), Fraction(3, 2), Fraction(2)]

    store = CaptureStore(tmp_path, max_files=2, max_bytes=len(classic) + len(blocks))
    first = store.save("one.pcap", classic)
    second = store.save("two.pcapng", blocks)
    with pytest.raises(CaptureFlowError, match="full"):
        store.save("three.pcap", classic)
    assert first.read_bytes() == classic
    assert second.read_bytes() == blocks
    assert sorted(path.name for path in tmp_path.iterdir()) == ["one.pcap", "two.pcapng"]


def test_source_ids_and_limits_are_guarded():
    flow = CaptureFlow(max_bytes=1, max_frames=1)
    flow.add_source(CaptureSource("a", [frame(0, 0, Fraction(1), b"x")]))
    with pytest.raises(CaptureFlowError, match="duplicate"):
        flow.add_source(CaptureSource("a", []))
    assert len(flow.run()) == 1
    with pytest.raises(CaptureFlowError, match="already run"):
        flow.run()
    with pytest.raises(CaptureFlowError, match="already started"):
        flow.add_source(CaptureSource("b", []))


def test_untimed_and_mixed_links_need_block_format():
    flow = CaptureFlow(max_bytes=10, max_frames=10)
    flow.add_source(CaptureSource("a", [frame(0, None, None, b"a", link_type=127)]))
    flow.add_source(CaptureSource("b", [frame(0, 1, Fraction(1, 1000), b"b")]))
    flow.run()
    with pytest.raises(CaptureFlowError, match="one link type"):
        flow.encode_classic()
    assert [packet.data for section in BlockFile.from_bytes(flow.encode_block()).sections
            for packet in section.packets] == [b"b", b"a"]


def test_injected_stream_must_have_monotone_timestamps():
    flow = CaptureFlow(max_bytes=10, max_frames=10)
    flow.add_source(CaptureSource("injected", [
        frame(0, 2, Fraction(1), b"a"),
        frame(1, 1, Fraction(1), b"b"),
    ]))
    with pytest.raises(CaptureFlowError, match="out of order"):
        flow.run()
