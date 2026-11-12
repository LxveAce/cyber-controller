"""The secure container as the macro editor will use it, and the check on plain-file writes.

A real vault in a scratch folder stands behind the container, so the bounded vault read, the
key check and the compare-and-save path all run for real.
"""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("cryptography")

from src.security import access_gate, vault  # noqa: E402
from src.security import secure_store as ss  # noqa: E402
from src.security.encrypted_storage import StorageConflict  # noqa: E402
from src.security.macro_storage_owner import StorageUnavailable  # noqa: E402

LIMIT = 64 * 1024


def _allowed():
    """The editor may use the container."""


@pytest.fixture
def unlocked(tmp_path, monkeypatch):
    """An unlocked gate vault and an empty container, all under tmp_path."""
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    monkeypatch.setattr(ss, "_MACRO_DIR", tmp_path / "secure" / "macros")
    monkeypatch.setattr(ss, "enabled", lambda: True)
    vault.set_factor("password", b"pw")
    handle = vault.open_vault({"password": b"pw"})
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", handle)
    return handle


@pytest.fixture
def keyed(unlocked):
    """The same, after an ordinary save has made the container key."""
    ss.save_text("macros", "seed", "x")
    (ss._MACRO_DIR / "seed.enc").unlink()
    return unlocked


# ── the editor's store ───────────────────────────────────────────────

def test_a_locked_gate_refuses_the_editor_store(tmp_path, monkeypatch):
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", None)
    with pytest.raises(ss.ContainerLocked):
        with ss.macro_definition_store(_allowed):
            pass


def test_the_mode_check_runs_before_anything_is_read(unlocked):
    def refused():
        raise StorageUnavailable("the setting is off")

    with pytest.raises(StorageUnavailable, match="setting is off"):
        with ss.macro_definition_store(refused):
            pass


def test_with_no_container_key_the_store_lists_nothing_and_cannot_save(unlocked):
    """The editor's store never makes the key. Until an ordinary save has made it, a fresh
    install can list (nothing) and cannot save."""
    with ss.macro_definition_store(_allowed) as store:
        assert store.entries() == []
        with pytest.raises(ss.ContainerKeyUnavailable):
            store.save("one.enc", {"name": "one"}, None, lambda size: None)
    assert unlocked.get(ss._KEY_ENTRY) is None, "the editor's store created the container key"
    assert not ss._MACRO_DIR.exists()


def test_an_entry_is_saved_listed_read_and_updated(keyed):
    with ss.macro_definition_store(_allowed) as store:
        first = store.save("one.enc", {"name": "one", "steps": 1}, None, lambda size: None)
        [(entry_id, filename)] = store.entries()
        assert filename == "one.enc" and entry_id == store.entry_id("one.enc")
        payload, revision, charged = store.read("one.enc", LIMIT)
        assert json.loads(payload) == {"name": "one", "steps": 1}
        assert revision == first and charged == (ss._MACRO_DIR / "one.enc").stat().st_size

        second = store.save("one.enc", {"name": "one", "steps": 2}, first, lambda size: None)
        assert second != first
        assert json.loads(store.read("one.enc", LIMIT)[0])["steps"] == 2

        with pytest.raises(StorageConflict):
            store.save("one.enc", {"name": "one", "steps": 3}, first, lambda size: None)


def test_an_entry_saved_by_the_editor_is_one_the_recorder_can_load(keyed):
    """Both paths use the same key and the same file format."""
    with ss.macro_definition_store(_allowed) as store:
        store.save("shared.enc", {"name": "shared"}, None, lambda size: None)
    assert ss.load("macros", "shared") == {"name": "shared"}
    assert ss.list_names("macros") == ["shared"]


def test_a_macro_saved_by_the_recorder_is_listed_and_read_by_the_editor(keyed):
    ss.save("macros", "recorded", {"name": "recorded", "steps": []})
    with ss.macro_definition_store(_allowed) as store:
        assert [name for _id, name in store.entries()] == ["recorded.enc"]
        assert json.loads(store.read("recorded.enc", LIMIT)[0])["name"] == "recorded"


@pytest.mark.parametrize("filename", [
    "", ".hidden.enc", "../escape.enc", "sub/one.enc", "one.txt", "one.enc.tmp",
])
def test_an_entry_name_that_is_not_a_plain_enc_file_name_is_refused(keyed, filename):
    with ss.macro_definition_store(_allowed) as store:
        with pytest.raises(StorageUnavailable):
            store.save(filename, {"name": "x"}, None, lambda size: None)
        with pytest.raises(StorageUnavailable):
            store.read(filename, LIMIT)


@pytest.mark.skipif(os.name != "nt", reason="Windows names")
@pytest.mark.parametrize("filename", ["CON.enc", "one.enc:stream", "nul.enc"])
def test_a_windows_device_or_stream_name_is_refused(keyed, filename):
    with ss.macro_definition_store(_allowed) as store:
        with pytest.raises(StorageUnavailable):
            store.save(filename, {"name": "x"}, None, lambda size: None)


def test_the_store_cannot_be_used_after_its_block(keyed):
    with ss.macro_definition_store(_allowed) as store:
        pass
    with pytest.raises(StorageUnavailable):
        store.entries()
    with pytest.raises(StorageUnavailable):
        store.read("one.enc", LIMIT)


def test_more_entries_than_the_catalogue_holds_is_refused(keyed, monkeypatch):
    monkeypatch.setattr(ss, "_MAX_MACRO_ENTRIES", 2)
    with ss.macro_definition_store(_allowed) as store:
        store.save("a.enc", {"n": 1}, None, lambda size: None)
        assert [name for _id, name in store.entries(creating=True)] == ["a.enc"]
        store.save("b.enc", {"n": 2}, None, lambda size: None)
        assert len(store.entries()) == 2
        with pytest.raises(StorageUnavailable):
            store.entries(creating=True)        # no room for a third


def test_a_container_key_that_is_not_a_key_is_refused(unlocked):
    unlocked.set(ss._KEY_ENTRY, "not-a-64-hex-key")
    with pytest.raises(ss.ContainerKeyUnavailable):
        with ss.macro_definition_store(_allowed):
            pass


def test_a_stale_vault_handle_seals_the_container(keyed):
    """The vault was replaced under the open handle. The old key must not be used or remade."""
    vault._hdr_path().unlink()
    vault._data_path().unlink()
    vault.set_factor("password", b"other")

    assert ss.load("macros", "anything") is None
    assert ss.list_names("macros") == []
    with pytest.raises(RuntimeError, match="locked"):
        ss.save_text("macros", "new", "x")


# ── plain-file writes checked against the container ──────────────────

def test_a_plain_file_outside_the_container_is_not_the_containers_business(unlocked, tmp_path):
    target = tmp_path / "macros" / "plain.json"
    target.parent.mkdir()
    with ss.legacy_file_mutation(target) as (entry, secured):
        assert entry == target.resolve() and secured is False
    with ss.legacy_file_mutation(target, plaintext_export=True) as (entry, secured):
        assert secured is False


def test_an_entry_inside_the_container_is_recognised(keyed):
    path = ss.save("macros", "kept", {"name": "kept"})
    with ss.legacy_file_mutation(path) as (entry, secured):
        assert entry == path.resolve() and secured is True


def test_a_plaintext_export_into_the_container_is_refused(keyed):
    with pytest.raises(StorageUnavailable):
        with ss.legacy_file_mutation(ss._MACRO_DIR / "export.json", plaintext_export=True):
            pass


def test_a_target_with_a_second_name_is_refused(unlocked, tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    alias = tmp_path / "alias.json"
    os.link(real, alias)
    with pytest.raises(StorageUnavailable):
        with ss.legacy_file_mutation(alias):
            pass


@pytest.mark.skipif(os.name != "nt", reason="Windows names")
@pytest.mark.parametrize("name", ["trailing-dot.", "trailing-space ", "CON", "a:b.json"])
def test_an_ambiguous_windows_name_is_refused(unlocked, tmp_path, name):
    with pytest.raises(StorageUnavailable):
        with ss.legacy_file_mutation(tmp_path / name):
            pass
