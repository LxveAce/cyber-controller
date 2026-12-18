"""Synthetic file framing and shared preview boundaries."""

import json
import struct
from unittest.mock import patch

import pytest

from src.core.toolkit.block_file import BlockFile, Interface, Option, Packet, Section, UnknownBlock
from src.ui.web.offline_metadata_api import MAX_INSPECTION_BYTES, inspect_capture

PRIVATE = b"private-sample"
PCAP = (struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 256, 1)
        + struct.pack("<IIII", 123456789, 0, len(PRIVATE), 100) + PRIVATE)
PCAPNG = BlockFile([Section(byte_order=">", options=(Option(1, PRIVATE),), blocks=[
    Interface(1, 64), Packet(PRIVATE, len(PRIVATE), timestamp_ticks=123456789),
    Packet(b"abc", 3, simple=True), UnknownBlock(99, b"note"),
])]).to_bytes()
SIGMF = json.dumps({
    "global": {"core:version": "1.2.6", "core:datatype": "ci16_le", "core:sample_rate": 48000,
               "core:dataset": "https://invalid.example/private-sample", "core:author": "private-sample"},
    "captures": [{"core:sample_start": 0, "core:geolocation": [51.123, 23.456]}],
    "annotations": [{"core:sample_start": 1, "core:label": "private-sample"}],
}).encode()


@pytest.mark.parametrize("data, expected", [
    (PCAP, {"Format": "PCAP 2.4", "Packets": 1, "Captured bytes": len(PRIVATE),
            "Shortened packets": 1, "Link type": 1, "Snapshot length (bytes)": 256}),
    (PCAPNG, {"Format": "PCAPNG 1.0", "Packets": 2, "Captured bytes": len(PRIVATE) + 3,
              "Shortened packets": 0, "Interfaces": 1, "Sections": 1, "Uninterpreted blocks": 1}),
    (SIGMF, {"Format": "SigMF 1.2.6", "Data type": "ci16_le", "Channels": None,
             "Sample rate (Hz)": 48000, "Captures": 1, "Annotations": 1}),
])
def test_shared_metadata_only(data, expected):
    with (patch("builtins.open", side_effect=AssertionError),
          patch("socket.socket.connect", side_effect=AssertionError),
          patch("subprocess.Popen", side_effect=AssertionError)):
        result = inspect_capture(data)
    assert result["status"] == "summarized" and result["size"] == len(data)
    assert expected.items() <= result["summary"].items()
    for value in ("private-sample", "123456789", "51.123", "23.456", "https://", "note"):
        assert value not in json.dumps(result)


@pytest.mark.parametrize("data, status, reason", [
    (b"", "invalid", "nonempty"),
    (PCAP[:-1], "invalid", "truncated"),
    (PCAP + b"\0", "invalid", "truncated"),
    (PCAPNG[:-1], "invalid", "truncated"),
    (PCAPNG[:-4] + bytes(4), "invalid", "block"),
    (BlockFile([Section(blocks=[Interface(1, 2), Packet(b"abc", 3, timestamp_ticks=0)])]).to_bytes(),
     "invalid", "interface"),
    (SIGMF[:-1], "invalid", "truncated"),
    (SIGMF.replace(b"1.2.6", b"2.0.0"), "unsupported", "1.2.6"),
    (b'{"private-sample":1,"private-sample":2}', "invalid", "SigMF"),
    (b"https://invalid.example/private-sample", "unsupported", "Choose"),
    pytest.param(b"x" * (MAX_INSPECTION_BYTES + 1), "invalid", "45 KiB", id="oversized"),
])
def test_rejection_has_no_partial_fields_or_local_details(data, status, reason):
    result = inspect_capture(data)
    assert set(result) == {"status", "message"}
    assert result["status"] == status and reason in result["message"]
    assert "private-sample" not in result["message"]


def test_exact_limit_and_large_channel_count_are_preserved():
    data = SIGMF.replace(b'48000', b'48000, "core:num_channels": 9007199254740993')
    result = inspect_capture(data.ljust(MAX_INSPECTION_BYTES))
    assert result["size"] == MAX_INSPECTION_BYTES
    assert result["summary"]["Channels"] == "9007199254740993"
