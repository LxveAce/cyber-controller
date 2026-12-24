from io import BytesIO

import pytest

from src.core.toolkit.block_file import BlockFile, Interface, Packet, Section
from src.core.toolkit.capture_flow import CaptureFlow, CaptureSource, block_frames
from src.core.toolkit.classic_file import ClassicFile, ClassicHeader, ClassicRecord
from src.core.toolkit.packet_session import PacketSession


def blocks(count):
    packets = [Packet(i.to_bytes(2), 2, 1 - i % 2, i) for i in range(count)]
    return BlockFile([Section(blocks=[Interface(1, 512), Interface(101, 2048), *packets])])


def test_offline_save_preserves_interface_numbers_and_clocks(tmp_path):
    frames = tuple(block_frames(BytesIO(blocks(4096).to_bytes())))
    flow = CaptureFlow(8192, 4096)
    flow.add_source(CaptureSource("file", frames))
    flow.run()
    path = tmp_path / "saved.pcapng"
    path.write_bytes(flow.encode_block())
    with path.open("rb") as stream:
        section, = BlockFile.read(stream).sections
    assert [(i.link_type, i.snap_length) for i in section.interfaces] == [(1, 512), (101, 2048)]
    assert [(p.interface_id, p.timestamp_ticks, p.data) for p in section.packets] == [
        (f.interface, f.timestamp_ticks, f.captured) for f in frames
    ]


@pytest.mark.parametrize("kind", ["pcap", "pcapng"])
@pytest.mark.parametrize("cut", [1, 2])
def test_cut_record_reports_offset_and_keeps_previous_frame(tmp_path, kind, cut):
    source = tmp_path / kind
    if kind == "pcap":
        stream = BytesIO()
        ClassicFile.write(stream, ClassicHeader("little", "us", 512, 1),
                          [ClassicRecord(0, b"aa", 2, 1), ClassicRecord(1000, b"bb", 2, 1)])
        data = stream.getvalue()
        offset = tuple(ClassicFile(BytesIO(data)))[1].offset
    else:
        data = blocks(2).to_bytes()
        offset = BlockFile.from_bytes(data).sections[0].packets[1].offset
    source.write_bytes(data[:offset + 1] if cut == 1 else data[:-1])
    with PacketSession.from_file(source, tmp_path / "index") as session:
        assert session.count() == 1
        assert session.stop_reason == f"truncated record at offset {offset}"


def test_non_capture_is_identified_before_indexing(tmp_path):
    source = tmp_path / "invalid"
    source.write_bytes(b"plain text")
    with pytest.raises(ValueError, match="unknown.*706c6169"):
        with PacketSession.from_file(source, tmp_path / "index"):
            pytest.fail("opened an unknown file")


@pytest.mark.parametrize("kind", ["pcap", "pcapng"])
def test_flow_reports_damage_instead_of_exhaustion(kind):
    flow = CaptureFlow(4096, 10)
    if kind == "pcap":
        stream = BytesIO()
        ClassicFile.write(stream, ClassicHeader("little", "us", 512, 1),
                          [ClassicRecord(0, b"aa", 2, 1), ClassicRecord(1000, b"bb", 2, 1)])
        flow.add_classic("source", BytesIO(stream.getvalue()[:-1]))
    else:
        flow.add_block("source", BytesIO(blocks(2).to_bytes()[:-1]))
    assert len(flow.run()) == 1
    assert "truncated record at offset" in flow.stop_reason
