"""Vendor names are optional. An unreadable table must leave an empty cache so a lookup cannot
interrupt ingestion or expose a partial table.
"""
from __future__ import annotations

import gzip

import pytest

from src.core import oui


@pytest.fixture(autouse=True)
def _reset_cache():
    saved_path, saved_table = oui._TABLE_PATH, oui._table
    oui._table = None
    yield
    oui._TABLE_PATH, oui._table = saved_path, saved_table


def test_missing_table_degrades_to_empty(tmp_path):
    oui._TABLE_PATH = tmp_path / "does-not-exist.tsv.gz"
    assert oui.lookup_vendor("28:05:A5:26:44:40") == ""
    assert oui._table == {}  # Cache the failure to avoid retrying on every lookup.


def test_corrupt_gzip_degrades_not_raises(tmp_path):
    bad = tmp_path / "corrupt.tsv.gz"
    bad.write_bytes(b"this is plainly not a gzip stream")
    oui._TABLE_PATH = bad
    assert oui.lookup_vendor("28:05:A5:26:44:40") == ""
    assert oui._table == {}


def test_good_table_still_resolves(tmp_path):
    good = tmp_path / "ok.tsv.gz"
    with gzip.open(good, "wt", encoding="utf-8") as f:
        f.write("2805A5\tEspressif Inc.\n")
    oui._TABLE_PATH = good
    assert oui.lookup_vendor("28:05:A5:26:44:40") == "Espressif Inc."
    assert oui.lookup_vendor("02:05:A5:26:44:40") == ""
