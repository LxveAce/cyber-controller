"""A live writer keeps the file name it reserved."""

import os

from src.core import kept_files


def test_a_live_name_remains_reserved_after_a_day(tmp_path, monkeypatch):
    now = 200000.0
    monkeypatch.setattr(kept_files.Kept, "folder", lambda _self: str(tmp_path))
    monkeypatch.setattr(kept_files.time, "time", lambda: now)
    store = kept_files.Kept("unused")
    first = store.take_name("capture")
    os.utime(first + ".taken", (now - 25 * 3600, now - 25 * 3600))
    assert store.take_name("capture") != first
