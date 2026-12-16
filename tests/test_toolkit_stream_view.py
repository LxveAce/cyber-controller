"""Synthetic transport records exercise reconstruction and provenance."""

import struct

from src.core.toolkit.capture_flow import CapturedFrame
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.stream_view import StreamView
from src.core.toolkit.transport_tree import analyze_transport


def wire(payload: bytes, *, seq: int = 100, protocol: str = "tcp", reverse: bool = False,
         captured: int | None = None, flags: int = 0x5010) -> tuple[bytes, int]:
    hosts = (0xC0000201, 0xC0000202)
    if protocol == "tcp":
        transport = struct.pack("!HHIIHHHH", 1234 if not reverse else 80,
                                80 if not reverse else 1234, seq, 0, flags, 4096, 0, 0) + payload
        number = 6
    else:
        transport = struct.pack("!HHHH", 1234 if not reverse else 80,
                                80 if not reverse else 1234, len(payload) + 8, 0) + payload
        number = 17
    ip = struct.pack("!BBHHHBBHII", 0x45, 0, len(transport) + 20, 1, 0, 64,
                     number, 0, *(hosts[::-1] if reverse else hosts)) + transport
    return ip[:captured], len(ip)


def records(*packets: tuple[bytes, int], session: str = "capture"):
    frames = (CapturedFrame("file", FramePacket(0, 0, index, index * 100,
                                                None, None, 101, original, data))
              for index, (data, original) in enumerate(packets))
    return list(analyze_transport(frames, session_id=session))


def test_reorder_retransmission_gap_and_conflict_remain_visible():
    transports = records(wire(b"lo", seq=103), wire(b"hel", seq=100),
                         wire(b"hel", seq=100), wire(b"X", seq=107),
                         wire(b"Y", seq=107))
    view = StreamView()
    for transport in transports:
        assert view.add(transport)
    result = view.follow(transports[0].conversation)
    assert result.known_prefix == b"hello"
    assert [(part.kind, part.start, part.end) for part in result.ranges] == [
        ("data", -3, 0), ("data", 0, 2), ("gap", 2, 4), ("conflict", 4, 5)]
    assert result.duplicates and result.duplicates[0].start == -3
    assert {ref.ordinal for part in result.ranges for ref in part.frames} == {0, 1, 2, 3, 4}


def test_udp_datagrams_keep_capture_order_and_direction():
    forward, backward, later = records(wire(b"one", protocol="udp"),
                                       wire(b"reply", protocol="udp", reverse=True),
                                       wire(b"two", protocol="udp"))
    view = StreamView()
    for record in (forward, backward, later):
        assert view.add(record)
    assert [entry.data for entry in view.follow(forward.conversation).datagrams] == [b"one", b"two"]
    assert [entry.frames[0].ordinal for entry in view.follow(forward.conversation).datagrams] == [0, 2]
    assert [entry.data for entry in view.follow(forward.conversation, reverse=True).datagrams] == [b"reply"]


def test_session_and_truncation_do_not_join_unrelated_bytes():
    first, = records(wire(b"hello"))
    later, = records(wire(b"world"), session="later")
    incomplete, = records(wire(b"hidden", captured=22))
    view = StreamView()
    assert view.add(first)
    assert view.add(later)
    assert not view.add(incomplete)
    assert len(view.conversations) == 2
    assert view.follow(first.conversation).known_prefix == b"hello"
    assert view.follow(later.conversation).known_prefix == b"world"


def test_limit_rejects_whole_payload_and_allows_retransmission():
    first, rejected, repeated = records(wire(b"abc"), wire(b"more", seq=103),
                                        wire(b"abc"))
    view = StreamView(max_buffered_bytes=3)
    assert view.add(first)
    assert not view.add(rejected)
    assert view.add(repeated)
    result = view.follow(first.conversation)
    assert result.known_prefix == b"abc"
    assert result.limited and result.duplicates


def test_far_apart_sequences_make_one_bounded_gap():
    first, far = records(wire(b"a"), wire(b"z", seq=10_000_000))
    view = StreamView(max_buffered_bytes=2)
    assert view.add(first) and view.add(far)
    result = view.follow(first.conversation)
    assert result.ranges[1].kind == "gap"
    assert result.ranges[1].end - result.ranges[1].start == 9_999_899


def test_syn_marks_missing_initial_bytes_and_empty_udp_is_a_datagram():
    syn, later = records(wire(b"", seq=100, flags=0x5002), wire(b"end", seq=104))
    view = StreamView()
    assert view.add(syn) and view.add(later)
    result = view.follow(syn.conversation)
    assert [(part.kind, part.start, part.end) for part in result.ranges] == [
        ("gap", 1, 4), ("data", 4, 7)]
    empty, = records(wire(b"", protocol="udp"))
    assert view.add(empty)
    assert view.follow(empty.conversation).datagrams[0].data == b""


def test_malformed_datagram_is_not_exposed_as_empty_payload():
    data, original = wire(b"opaque", protocol="udp")
    malformed, = records((data[:24] + b"\x00\x07" + data[26:], original))
    view = StreamView()
    assert not view.add(malformed)
    assert not view.follow(malformed.conversation).datagrams


def test_limit_covers_all_sessions():
    first, = records(wire(b"abc"))
    second, = records(wire(b"d"), session="later")
    view = StreamView(max_buffered_bytes=3)
    assert view.add(first)
    assert not view.add(second)
    assert view.follow(second.conversation).limited
