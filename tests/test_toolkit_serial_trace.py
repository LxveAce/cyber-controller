"""Synthetic console capture checks. No port, process, or host capture is opened."""

import pytest

from src.core.redaction import Known
from src.core.toolkit.serial_trace import Block, Receipt, decode, search


def test_split_utf8_escape_private_field_gap_and_receipt():
    records = [
        Block(10, "serial", "in", "first", 0, b"status \xc3"),
        Block(11, "serial", "in", "first", 1, b"\xa9 \x1b[31"),
        Block(12, "serial", "in", "first", 2, b"m token=planted-secret\n"),
        Block(13, "host", "in", "host", 0, b"build complete\n"),
        Block(14, "tool", "in", "tool", 0, b"tool ready\n"),
        Block(15, "serial", "in", "first", 4, b"partial \xc3"),
        Block(16, "serial", "in", "second", 0, b"reconnected\n"),
        Receipt(17, "second", "delivery_uncertain", 7, 3),
    ]
    spans = decode(records, known=Known(secrets=("planted-secret",)))
    assert [s.kind for s in spans] == ["text", "text", "text", "gap", "text", "gap", "text", "receipt"]
    assert spans[0].text.startswith("status é \\u001b[31m")
    assert "<secret>" in spans[0].text
    assert spans[0].hex is None
    assert spans[1].channel == "host" and spans[2].channel == "tool"
    assert spans[3].missing_blocks == 1
    assert "\ufffd" in spans[4].text
    assert spans[4].hex is None
    assert spans[5].missing_blocks is None
    assert spans[-1].disposition == "delivery_uncertain"
    assert spans[-1].bytes_reported == 3
    assert search(spans, "planted-secret") == ()
    assert all("planted-secret" not in str(span) for span in spans)
    assert all("\x1b" not in span.text for span in spans)


def test_unredacted_hex_and_unknown_delivery_remain_distinct():
    spans = decode([Block(0, "serial", "out", "s", 0, b"AT\r\n"),
                    Receipt(1, "s", "host_write_complete", 4, 4)])
    assert spans[0].hex == "41 54 0d 0a"
    assert spans[0].text == "AT\\u000d\\u000a"
    assert spans[1].disposition == "host_write_complete"
    assert "device" not in spans[1].text.lower()


def test_rejects_ambiguous_or_unbounded_capture():
    with pytest.raises(ValueError, match="backwards"):
        decode([Block(0, "serial", "in", "s", 2, b"a"),
                Block(1, "serial", "in", "s", 1, b"b")])
    with pytest.raises(ValueError, match="limit"):
        decode([Block(0, "serial", "in", "s", 0, b"x" * 65536),
                Block(1, "serial", "in", "s", 1, b"y")])
    with pytest.raises(ValueError, match="receipt"):
        decode([Receipt(0, "s", "host_write_complete", 2, 3)])
    with pytest.raises(ValueError, match="session"):
        decode([Block(0, "serial", "in", "token=private", 0, b"x")])
