import struct

from src.core.toolkit.app_fields import AppFields, parse_dhcp, parse_dns, parse_tls
from src.core.toolkit.field_registry import ByteSpan, Field


def test_dns_compressed_answer_keeps_wire_offsets_and_cycles_stop():
    question = b"\x03www\x07example\x03org\0" + struct.pack("!HH", 1, 1)
    answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\xc0\x00\x02\x09"
    data = struct.pack("!6H", 7, 0x8180, 1, 1, 0, 0) + question + answer
    record = parse_dns(data, offset=100)
    assert record.complete
    start = 12 + len(question)
    assert Field("answer.name", "www.example.org", ByteSpan(100 + start, 2)) in record.fields
    assert Field("answer.address", "192.0.2.9", ByteSpan(100 + start + 12, 4)) in record.fields
    answer_tree = next(child for child in record.tree.children if child.name == "answer")
    assert Field("address", "192.0.2.9", ByteSpan(100 + start + 12, 4)) in answer_tree.fields
    cycle = struct.pack("!6H", 1, 0, 1, 0, 0, 0) + b"\xc0\x0c"
    assert parse_dns(cycle).diagnostics == ("DNS compression cycle",)


def test_http_split_headers_keep_offsets_and_hide_sensitive_values():
    parser = AppFields()
    first = b"POST /private?password=secret HTTP/1.1\r\nCookie: sid=secret\r\nAuthoriz"
    second = b"ation: Basic secret\r\nContent-Length: 6\r\n\r\nsecret"
    assert not parser.feed_http(first, offset=100).complete
    record = parser.feed_http(second, offset=100 + len(first))
    assert record.complete
    assert Field("method", "POST", ByteSpan(100, 4)) in record.fields
    value_start = 100 + len(first) + second.find(b"6\r\n\r\n")
    assert Field("content_length", 6, ByteSpan(value_start, 1)) in record.fields
    assert record.opaque[0].span == ByteSpan(100 + len(first) + len(second) - 6, 6)
    assert "secret" not in repr(record)
    assert "password" not in repr(record)
    incomplete = parser.feed_http(b"GET / HTTP/1.1\r\n", final=True)
    assert incomplete.diagnostics == ("incomplete HTTP headers",)
    assert incomplete.opaque[0].span == ByteSpan(0, len(b"GET / HTTP/1.1\r\n"))
    parser.feed_http(b"GET / HTTP/1.1\r\n", offset=0)
    assert parser.feed_http(b"Host: example\r\n\r\n", offset=40).diagnostics == (
        "HTTP stream gap",)


def test_dhcp_options_and_truncated_option():
    data = bytearray(240)
    data[0] = 2
    data[4:8] = b"\x12\x34\x56\x78"
    data[236:240] = b"\x63\x82\x53\x63"
    data.extend(b"\x35\x01\x05\x33\x04\x00\x00\x0e\x10\x36\x04\xc0\x00\x02\x01\xff")
    record = parse_dhcp(bytes(data), offset=40)
    assert record.complete
    assert Field("message_type", 5, ByteSpan(282, 1)) in record.fields
    assert Field("lease_seconds", 3600, ByteSpan(285, 4)) in record.fields
    assert Field("server", "192.0.2.1", ByteSpan(291, 4)) in record.fields
    assert parse_dhcp(bytes(data[:-3])).diagnostics == ("truncated DHCP option",)


def test_tls_partial_frames_and_opaque_encrypted_payload():
    data = b"\x17\x03\x03\x00\x04abcd\x17\x03\x03\x00\x05xy"
    record = parse_tls(data, offset=500)
    assert record.diagnostics == ("partial TLS record",)
    assert record.opaque[0].kind == "encrypted"
    assert record.opaque[0].span == ByteSpan(505, 4)
    assert record.opaque[1].span == ByteSpan(514, 2)
    assert b"abcd" not in repr(record).encode()
    assert parse_tls(b"\x17\x03").diagnostics == ("partial TLS header",)
