import builtins
import io
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.core.installed_change import InstalledChange


@pytest.mark.parametrize("kind", ["onefile", "onedir"])
def test_same_version_replacement_must_settle_and_can_revert(tmp_path, monkeypatch, kind):
    program = tmp_path / "program"
    old = tmp_path / "original"
    replacement = tmp_path / "replacement"
    program.write_bytes(b"old")
    replacement.write_bytes(b"new")
    stamp = program.stat().st_mtime_ns
    os.utime(replacement, ns=(stamp, stamp))
    now = 0
    calls = []

    def stat(path):
        calls.append(path)
        return path.stat()

    def forbidden(*args, **kwargs):
        pytest.fail("opened a packaged program")

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "open", forbidden)
        guard.setattr(io, "open", forbidden)
        watch = InstalledChange.capture(kind=kind, path=program, monotonic=lambda: now, stat=stat)
        assert watch.sample().state == "same"
        program.rename(old)
        assert watch.sample().state == "missing"
        replacement.rename(program)
        assert program.stat().st_mtime_ns == stamp
        assert watch.sample().state == "settling"
        now = 1.99
        assert watch.sample().state == "settling"
        now = 2
        assert watch.sample().state == "changed"
        old.replace(program)
        assert watch.sample().state == "same"
        assert calls == [program] * 7


def test_rewrite_growth_and_refusal_restart_the_wait(tmp_path):
    path = tmp_path / "app"
    path.write_bytes(b"app")
    now = 0
    denied = False

    def stat(file):
        if denied:
            raise PermissionError(str(file))
        return file.stat()

    watch = InstalledChange.capture(kind="onefile", path=path, stat=stat, monotonic=lambda: now)
    path.write_bytes(b"edited")
    assert watch.sample().state == "settling"
    now += 3
    path.write_bytes(b"edited again")
    assert watch.sample().state == "settling"
    denied = True
    failed = watch.sample()
    assert failed.state == "unreadable" and str(path) not in repr(failed)
    blind = InstalledChange.capture(kind="onefile", path=path, stat=stat)
    denied = False
    assert blind.sample().state == "unreadable"
    now += 3
    assert watch.sample().state == "settling"
    now += 2
    assert watch.sample().state == "changed"


def test_source_compares_bounded_bytes_even_if_metadata_is_restored(tmp_path, monkeypatch):
    path = tmp_path / "version.py"
    path.write_bytes(b"old")
    now = 0
    stamp = path.stat().st_mtime_ns
    watch = InstalledChange.capture(kind="source", path=path, monotonic=lambda: now)
    os.utime(path, ns=(stamp, stamp + 10000000))
    assert watch.sample().state == "same"
    path.write_bytes(b"new")
    os.utime(path, ns=(stamp, stamp))
    assert watch.sample().state == "settling"
    now = 3
    assert watch.sample().state == "changed"
    path.write_bytes(b"old")
    assert watch.sample().state == "same"
    path.write_bytes(b"x" * 65537)
    assert watch.sample().state == "unreadable"
    path.write_bytes(b"old")

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(Path, "open", denied)
    assert watch.sample().state == "unreadable"


def test_unknown_layout_never_samples():
    local = datetime(2026, 1, 5, 8, tzinfo=timezone(timedelta(hours=-5)))
    watch = InstalledChange.capture(kind="unknown", stat=lambda _: pytest.fail("unexpected stat"),
                                    wall_clock=lambda: local)
    sample = watch.sample()
    assert sample.state == "unsupported"
    assert sample.observed == "2026-01-05T13:00:00+00:00"
    assert "not watched" in sample.reason
