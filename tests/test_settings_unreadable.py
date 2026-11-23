"""Settings that cannot be read are kept, and are never written over (``src/config/settings.py``).

Every test names a settings file of its own under the test's directory, so the machine's real
settings are never read or written.
"""
from __future__ import annotations

import logging
import re
import threading

import pytest

from src.config import settings as S

KEPT = re.compile(r"settings\.unreadable-\d{8}_\d{6}(?:_\d+)?\.json")
GARBAGE = b'{"serial": {"default_baud": 9600}, "uploads": {"wigle_token": "secret"}, \xff\x00 <<'


@pytest.fixture
def path(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", settings_file)
    return settings_file


def kept_beside(path):
    return sorted(f for f in path.parent.iterdir() if KEPT.fullmatch(f.name))


@pytest.mark.parametrize("unreadable", [GARBAGE, b"", b"[1, 2, 3]", b'"text"', b"null", b"12"])
def test_a_file_that_is_no_json_object_is_set_aside_and_the_defaults_are_used(path, unreadable):
    path.write_bytes(unreadable)

    loaded = S.load_settings()

    assert loaded == S._defaults_copy()
    assert not path.exists()
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == unreadable


def test_what_was_set_aside_is_still_there_byte_for_byte_after_a_save(path):
    path.write_bytes(GARBAGE)

    S.save_settings(S.load_settings())
    S.patch_settings({"serial": {"default_baud": 9600}})

    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE
    assert S.load_settings()["serial"]["default_baud"] == 9600


def test_the_file_is_kept_under_the_time_it_was_set_aside_and_to_the_account(path, monkeypatch):
    path.write_bytes(GARBAGE)
    monkeypatch.setattr(S.time, "strftime", lambda fmt, *_t: "20261123_101500")
    calls = []
    monkeypatch.setattr(S, "restrict_to_current_user", calls.append)

    S.load_settings()

    assert [f.name for f in kept_beside(path)] == ["settings.unreadable-20261123_101500.json"]
    assert calls == [path.parent / "settings.unreadable-20261123_101500.json"]


def test_a_name_that_a_file_has_is_not_taken_again(path, monkeypatch):
    monkeypatch.setattr(S.time, "strftime", lambda fmt, *_t: "20261123_101500")
    (path.parent / "settings.unreadable-20261123_101500.json").write_bytes(b"older")
    path.write_bytes(GARBAGE)

    S.load_settings()

    older, newer = kept_beside(path)
    assert older.read_bytes() == b"older" and newer.read_bytes() == GARBAGE
    assert older.name != newer.name


def test_a_second_unreadable_file_is_kept_beside_the_first(path):
    path.write_bytes(GARBAGE)
    S.load_settings()
    path.write_bytes(b"[]")

    S.load_settings()

    assert sorted(f.read_bytes() for f in kept_beside(path)) == [b"[]", GARBAGE]


def test_the_log_says_what_was_kept_and_that_the_defaults_are_in_use(path, caplog):
    path.write_bytes(GARBAGE)

    with caplog.at_level(logging.WARNING, logger=S.log.name):
        S.load_settings()

    (kept,) = kept_beside(path)
    assert [r.getMessage() for r in caplog.records] == [
        f"settings.json could not be read. It was kept as {kept.name}, "
        "and the defaults are in use."]


def test_a_file_that_reads_and_a_file_that_is_not_there_set_nothing_aside(path):
    assert S.load_settings() == S._defaults_copy()
    path.write_text('{"serial": {"default_baud": 9600}}', encoding="utf-8")

    assert S.load_settings()["serial"]["default_baud"] == 9600

    assert kept_beside(path) == []


def test_a_second_caller_at_the_same_moment_finds_no_file_and_takes_the_defaults(
        path, monkeypatch):
    path.write_bytes(GARBAGE)
    both_have_read = threading.Barrier(2)
    reads = []
    real_load = S.json.load

    def load(fh):
        try:
            return real_load(fh)
        except ValueError:
            reads.append(1)
            if len(reads) <= 2:
                both_have_read.wait(5)
            raise

    monkeypatch.setattr(S.json, "load", load)
    loaded = []

    def call():
        loaded.append(S.load_settings())

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert loaded == [S._defaults_copy()] * 2
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE


def test_a_good_file_written_after_another_caller_read_the_garbage_is_not_set_aside(
        path, monkeypatch):
    path.write_bytes(GARBAGE)
    real_load = S.json.load
    reads = []

    def load(fh):
        try:
            return real_load(fh)
        except ValueError:
            if not reads:
                reads.append(1)
                fh.close()
                path.write_text('{"serial": {"default_baud": 9600}}', encoding="utf-8")
            raise

    monkeypatch.setattr(S.json, "load", load)

    loaded = S.load_settings()

    assert loaded["serial"]["default_baud"] == 9600
    assert kept_beside(path) == []
    assert path.read_text("utf-8") == '{"serial": {"default_baud": 9600}}'
