"""Session selection keeps packet navigation, counts and export aligned."""

import io
import sqlite3
import struct

import pytest

from src.core.toolkit.block_file import BlockFile, Interface, Packet, Section
from src.core.toolkit.capture_flow import block_frames
from src.core.toolkit.capture_flow import loopback_frames
from src.core.toolkit.packet_session import PacketSession
from src.core.toolkit.rule_book import ColourRule, RuleBook


def _dns_frame() -> bytes:
    dns = (struct.pack("!6H", 42, 0x0100, 1, 0, 0, 0)
           + b"\x07example\x03org\x00" + struct.pack("!HH", 1, 1))
    udp = struct.pack("!HHHH", 49152, 53, 8 + len(dns), 0) + dns
    ip = (b"\x45\x00" + struct.pack("!H", 20 + len(udp)) + b"\x00\x00\x00\x00"
          + b"\x40\x11\x00\x00" + bytes([192, 0, 2, 1, 198, 51, 100, 1]))
    return bytes.fromhex("00112233445566778899aabb0800") + ip + udp


def test_multilink_selection_jump_export_and_close(tmp_path):
    dns = _dns_frame()
    bluetooth = b"\x04\x0e\x00"
    source = tmp_path / "trace.pcapng"
    source.write_bytes(BlockFile([Section(blocks=[
        Interface(1, 65535), Interface(201, 65535),
        Packet(bluetooth, len(bluetooth), interface_id=1, timestamp_ticks=1),
        Packet(dns, len(dns), interface_id=0, timestamp_ticks=2),
    ])]).to_bytes())
    index_path = tmp_path / "trace.sqlite"
    session = PacketSession.from_file(
        source, index_path,
        filters={"dns": "dns.question.name == \"example.org\""},
        colours=RuleBook(("dns.question.name",),
                         (ColourRule("Domain", "dns.question.name", "blue"),)),
    )
    try:
        assert session.count() == 2
        first = session.jump(1)
        assert first.row.interface == 1
        assert first.row.link_type == 201
        assert first.tree.reason == "unknown"
        session.select("dns")
        assert session.count() == 1
        assert [row.row_id for row in session.page(limit=1)] == [2]
        selected = session.jump(2)
        assert selected.row.colour_label == "Domain"
        assert selected.row.interface == 0
        assert selected.captured == dns
        assert selected.row.source_offset is not None
        assert session.statistics().all.packets == 2
        assert session.statistics().displayed.packets == 1
        exported = session.export_file("pcapng")
        assert exported.selected == 1
        assert exported.omitted_frames == 1
        decoded = tuple(block_frames(io.BytesIO(exported.data)))
        assert len(decoded) == 1 and decoded[0].captured == dns
        assert session.export_fields("jsonl", ["dns.question.name"]).selected == 1
        assert session.conversations
        view = session.follow(session.conversations[0])
        assert any(item.frames for item in view.datagrams)
    finally:
        cursor = session.index._db
        session.close()
    with pytest.raises(sqlite3.ProgrammingError):
        cursor.execute("SELECT 1")
    with pytest.raises(RuntimeError, match="closed"):
        session.page()


def test_unknown_file_remains_metadata_only(tmp_path):
    source = tmp_path / "unknown.bin"
    source.write_bytes(b"unsupported capture")
    with PacketSession.from_file(source, tmp_path / "unknown.sqlite") as session:
        assert session.count() == 0
        assert session.jump(1) is None


def test_injected_loopback_records_use_the_same_selection(tmp_path):
    source = tmp_path / "injected.bin"
    source.write_bytes(b"generated fixture revision")
    frames = loopback_frames([(1, _dns_frame())])
    with PacketSession.from_frames(source, tmp_path / "injected.sqlite", frames,
                                   filters={"dns": "dns.id == 42"},
                                   source_id="generated") as session:
        session.select("dns")
        assert session.count() == 1
        assert session.export_file("pcapng").selected == 1
