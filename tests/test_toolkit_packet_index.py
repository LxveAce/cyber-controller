"""Persistent index behavior over synthetic offline frames."""

from fractions import Fraction

import pytest

from src.core.toolkit.field_registry import FieldRegistry
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.link_tree import register_link_decoders
from src.core.toolkit.packet_index import IndexCancelled, IndexError, PacketIndex
from src.core.toolkit.rule_book import ColourRule, RuleBook


def _frame(section: int, ordinal: int, tick: int, kind: int) -> FramePacket:
    data = bytes.fromhex("00112233445566778899aabb") + kind.to_bytes(2, "big")
    return FramePacket(section, 0, ordinal, 24 + ordinal * 30, tick,
                       Fraction(1, 1_000_000), 1, len(data), data)


def _registry() -> FieldRegistry:
    registry = FieldRegistry()
    register_link_decoders(registry)
    return registry


def test_pages_filters_colours_sort_and_jump_survive_reopen(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"synthetic source revision")
    index_path = tmp_path / "index.db"
    frames = [_frame(0, 0, 5, 0x0806), _frame(0, 1, 6, 0x0800),
              _frame(1, 2, 5, 0x0806), _frame(1, 3, 7, 0x0800)]
    colours = RuleBook(("eth.type",), (ColourRule("Address", "eth.type == 2054", "blue"),))
    index = PacketIndex.build(index_path, source, iter(frames), _registry(),
                              filters={"address": "eth.type == 2054"},
                              colours=colours, page_size=2)
    assert index.count() == 4
    assert index.count("address") == 2
    assert [row.row_id for row in index.page(0, limit=2, sort="time")] == [1, 3]
    assert [row.row_id for row in index.page(2, limit=2, sort="time")] == [2, 4]
    assert [row.row_id for row in index.page(filter_name="address")] == [1, 3]
    assert index.jump(3).section == 1
    assert index.jump(3).source_offset == frames[2].source_offset
    index.close()

    reopened = PacketIndex.open(index_path, source)
    assert reopened.filters == {"address": "eth.type == 2054"}
    assert [row.row_id for row in reopened.page(filter_name="address")] == [1, 3]
    assert [(row.colour_label, row.colour) for row in reopened.page(filter_name="address")] == [
        ("Address", "blue"), ("Address", "blue")]
    assert [row.row_id for row in reopened.page(sort="time", descending=True)] == [4, 2, 1, 3]
    assert reopened.jump(99) is None
    reopened.close()


def test_changed_digest_is_rejected(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"before")
    index_path = tmp_path / "index.db"
    PacketIndex.build(index_path, source, [_frame(0, 0, 1, 0x0806)], _registry()).close()
    source.write_bytes(b"after")
    with pytest.raises(IndexError, match="digest"):
        PacketIndex.open(index_path, source)


def test_cancelled_rebuild_keeps_prior_complete_revision(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"stable")
    index_path = tmp_path / "index.db"
    PacketIndex.build(index_path, source, [_frame(0, 0, 1, 0x0806)], _registry()).close()
    seen = 0

    def cancelled():
        nonlocal seen
        seen += 1
        return seen > 2

    with pytest.raises(IndexCancelled):
        PacketIndex.build(index_path, source,
                          (_frame(0, n, n, 0x0806) for n in range(5)),
                          _registry(), page_size=1, cancelled=cancelled)
    reopened = PacketIndex.open(index_path, source)
    assert reopened.count() == 1
    assert reopened.jump(2) is None
    reopened.close()


def test_cancelled_first_build_is_not_complete(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"stable")
    index_path = tmp_path / "index.db"
    with pytest.raises(IndexCancelled):
        PacketIndex.build(index_path, source, [_frame(0, 0, 1, 0x0806)],
                          _registry(), cancelled=lambda: True)
    with pytest.raises(IndexError, match="incomplete"):
        PacketIndex.open(index_path, source)


def test_source_edit_during_build_cannot_publish(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"first")
    index_path = tmp_path / "index.db"

    def frames():
        yield _frame(0, 0, 1, 0x0806)
        source.write_bytes(b"second")
        yield _frame(0, 1, 2, 0x0806)

    with pytest.raises(IndexError, match="changed during"):
        PacketIndex.build(index_path, source, frames(), _registry(), page_size=1)
    with pytest.raises(IndexError, match="incomplete"):
        PacketIndex.open(index_path, source)
