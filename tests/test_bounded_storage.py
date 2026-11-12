"""The bounded readers and the compare-and-publish store that the macro editor will use.

Everything here is real files in a scratch folder. On Windows the publish path sets a real ACL
and checks the volume, so these are also the first run of that code on a real machine.
"""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("cryptography")

from src.security.encrypted_storage import (  # noqa: E402
    SecureStorage,
    StorageConflict,
    parse_bounded_json,
    read_bounded_file,
)
from src.security.macro_storage_owner import StorageUnavailable, storage_fence  # noqa: E402

LIMIT = 4096
SCOPE = b"macro-one"


# ── read_bounded_file ────────────────────────────────────────────────

def test_a_plain_file_within_the_limit_is_read(tmp_path):
    entry = tmp_path / "entry.enc"
    entry.write_bytes(b"x" * 100)
    assert read_bounded_file(entry, 100) == b"x" * 100
    assert read_bounded_file(entry, 100, initial=entry.lstat()) == b"x" * 100


def test_an_empty_file_is_read_as_no_bytes(tmp_path):
    entry = tmp_path / "entry.enc"
    entry.write_bytes(b"")
    assert read_bounded_file(entry, 100) == b""


def test_a_file_over_the_limit_is_refused_before_it_is_read(tmp_path):
    entry = tmp_path / "entry.enc"
    entry.write_bytes(b"x" * 101)
    with pytest.raises(StorageUnavailable):
        read_bounded_file(entry, 100)


def test_a_missing_file_is_reported_as_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_bounded_file(tmp_path / "absent.enc", 100)


def test_a_folder_is_refused(tmp_path):
    with pytest.raises(StorageUnavailable):
        read_bounded_file(tmp_path, 100)


def test_a_file_with_a_second_name_is_refused(tmp_path):
    entry = tmp_path / "entry.enc"
    entry.write_bytes(b"x" * 10)
    os.link(entry, tmp_path / "second-name.enc")
    with pytest.raises(StorageUnavailable):
        read_bounded_file(entry, 100)


def test_a_symbolic_link_is_refused(tmp_path):
    target = tmp_path / "real.enc"
    target.write_bytes(b"x" * 10)
    link = tmp_path / "entry.enc"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("this account may not create symbolic links")
    with pytest.raises(StorageUnavailable):
        read_bounded_file(link, 100)


def test_a_file_that_changed_since_it_was_looked_at_is_refused(tmp_path):
    entry = tmp_path / "entry.enc"
    entry.write_bytes(b"a" * 10)
    looked = entry.lstat()
    entry.write_bytes(b"b" * 20)
    with pytest.raises(StorageUnavailable):
        read_bounded_file(entry, 100, initial=looked)


def test_a_file_replaced_by_another_since_it_was_looked_at_is_refused(tmp_path):
    entry = tmp_path / "entry.enc"
    entry.write_bytes(b"a" * 10)
    looked = entry.lstat()
    other = tmp_path / "other.enc"
    other.write_bytes(b"b" * 10)
    os.replace(other, entry)
    with pytest.raises(StorageUnavailable):
        read_bounded_file(entry, 100, initial=looked)


# ── parse_bounded_json ───────────────────────────────────────────────

def test_ordinary_json_is_parsed():
    assert parse_bounded_json(b'{"name": "one", "steps": [1, 2.5, true, null]}') == {
        "name": "one", "steps": [1, 2.5, True, None]}


@pytest.mark.parametrize("blob", [
    b'{"a": 1, "a": 2}',                      # the same field twice
    b'{"outer": {"a": 1, "a": 2}}',
    b'{"n": 9007199254740992}',               # one past what a browser number holds exactly
    b'{"n": -9007199254740992}',
    b'{"n": 123456789012345678}',
    b'{"n": NaN}',
    b'{"n": Infinity}',
    b'{"n": -Infinity}',
    b'{"n": 1e999}',                          # reads as infinity
    b'{"name": "\xff\xfe"}',                  # not text
    b'{"name": ',                             # cut off
])
def test_ambiguous_or_out_of_range_json_is_refused(blob):
    with pytest.raises(ValueError):
        parse_bounded_json(blob)


def test_the_largest_exact_integers_are_accepted():
    assert parse_bounded_json(b'[9007199254740991, -9007199254740991]') == [
        9007199254740991, -9007199254740991]


# ── compare and publish ──────────────────────────────────────────────

def _publish(store, path, data, expected=None, limit=LIMIT):
    with storage_fence():
        return store._publish_bounded(data, path, limit, SCOPE, expected,
                                      lambda: None, lambda size: None)


@pytest.fixture
def store():
    return SecureStorage("k" * 64)


def test_an_entry_is_created_read_back_and_updated(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"

    first = _publish(store, path, {"name": "one", "steps": 1})
    payload, revision, charged = store.load_bounded(path, LIMIT, SCOPE)
    assert json.loads(payload) == {"name": "one", "steps": 1}
    assert revision == first and charged == path.stat().st_size
    assert b"one" not in path.read_bytes()

    second = _publish(store, path, {"name": "one", "steps": 2}, expected=first)
    assert second != first
    payload, revision, _ = store.load_bounded(path, LIMIT, SCOPE)
    assert json.loads(payload)["steps"] == 2 and revision == second


def test_publishing_leaves_only_the_entry_in_the_folder(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    first = _publish(store, path, {"n": 1})
    _publish(store, path, {"n": 2}, expected=first)
    assert [p.name for p in path.parent.iterdir()] == ["one.enc"]


def test_creating_over_an_existing_entry_is_a_conflict(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    _publish(store, path, {"n": 1})
    with pytest.raises(StorageConflict):
        _publish(store, path, {"n": 2})
    assert json.loads(store.load_bounded(path, LIMIT, SCOPE)[0]) == {"n": 1}


def test_an_update_from_a_stale_revision_is_a_conflict_and_changes_nothing(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    first = _publish(store, path, {"n": 1})
    second = _publish(store, path, {"n": 2}, expected=first)

    with pytest.raises(StorageConflict):
        _publish(store, path, {"n": 3}, expected=first)

    payload, revision, _ = store.load_bounded(path, LIMIT, SCOPE)
    assert json.loads(payload) == {"n": 2} and revision == second


def test_an_update_of_an_entry_that_is_gone_is_a_conflict(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    first = _publish(store, path, {"n": 1})
    path.unlink()
    with pytest.raises(StorageConflict):
        _publish(store, path, {"n": 2}, expected=first)
    assert not path.exists()


def test_an_entry_over_the_limit_is_refused_and_nothing_is_written(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    with pytest.raises(StorageUnavailable):
        _publish(store, path, {"text": "x" * 200}, limit=128)
    assert not path.exists()


def test_publishing_needs_the_lock(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    with pytest.raises(StorageUnavailable):
        store._publish_bounded({"n": 1}, path, LIMIT, SCOPE, None, lambda: None, lambda size: None)
    assert not path.exists()


def test_the_revision_belongs_to_one_entry_scope(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"
    first = _publish(store, path, {"n": 1})
    assert store.load_bounded(path, LIMIT, b"another-entry")[1] != first


def test_a_refusal_from_the_mode_check_publishes_nothing(tmp_path, store):
    path = tmp_path / "macros" / "one.enc"

    def refuse():
        raise StorageUnavailable("the setting was switched off")

    with storage_fence():
        with pytest.raises(StorageUnavailable, match="switched off"):
            store._publish_bounded({"n": 1}, path, LIMIT, SCOPE, None, refuse, lambda size: None)
    assert not path.exists()
    assert list(path.parent.iterdir()) == []
