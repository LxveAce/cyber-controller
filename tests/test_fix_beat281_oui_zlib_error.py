"""Corrupt compressed data can raise zlib.error independently of gzip header and checksum
failures.
"""
from __future__ import annotations

import gzip

import pytest

from src.core import oui

# The reserved block type fails during decompression, before the trailer or CRC is read.
_CORRUPT_DEFLATE = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03" + b"\xff\xff\xff\xff" + b"\x00" * 8


@pytest.fixture
def oui_table(tmp_path, monkeypatch):
    path = tmp_path / "oui_table.tsv.gz"
    monkeypatch.setattr(oui, "_TABLE_PATH", path)
    monkeypatch.setattr(oui, "_table", None)
    return path


def test_corrupt_deflate_body_degrades_to_empty(oui_table):
    oui_table.write_bytes(_CORRUPT_DEFLATE)
    assert oui._load_table() == {}
    assert oui._table == {}                 # empty fallback CACHED so lookups stop re-decompressing
    assert oui.lookup_vendor("00:11:22:33:44:55") == ""


def test_valid_table_still_loads(oui_table):
    oui_table.write_bytes(gzip.compress(b"001122\tGlobex\nAABBCC\tAcme\n"))
    assert oui._load_table().get("001122") == "Globex"
    assert oui.lookup_vendor("00:11:22:33:44:55") == "Globex"


def test_missing_table_degrades_to_empty(oui_table):
    assert oui._load_table() == {}


def test_bad_header_degrades_to_empty(oui_table):
    oui_table.write_bytes(b"not a gzip file at all, no magic bytes here")
    assert oui._load_table() == {}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
