"""A temporary directory and a fake vault isolate the encrypted saves."""

from __future__ import annotations

import pytest

ss = pytest.importorskip("src.security.secure_store")
from src.security import access_gate  # noqa: E402


class _FakeVault:
    def __init__(self):
        self._d = {}

    def get(self, k, default=None):
        return self._d.get(k, default)

    def set(self, k, v):
        self._d[k] = v

    def is_current(self):
        return True


@pytest.fixture
def container(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    vault = _FakeVault()  # one persistent instance so the container key is stable across save/load
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)
    monkeypatch.setattr(ss, "enabled", lambda: True)


def test_save_load_roundtrip(container):
    ss.save_text("logs", "session1", "TOP-SECRET-LOG-LINE")
    assert ss.load_text("logs", "session1") == "TOP-SECRET-LOG-LINE"


def test_no_plaintext_on_disk(container):
    marker = "UNIQUE-PLAINTEXT-MARKER-12345"
    p = ss.save_text("logs", "s", f"prefix {marker} suffix")
    raw = p.read_bytes()
    assert marker.encode() not in raw, "plaintext leaked into the container file"
    assert p.suffix == ".enc"


def test_sealed_when_locked(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)  # locked / no gate
    monkeypatch.setattr(ss, "enabled", lambda: True)
    assert ss.available() is False
    assert ss.load_text("logs", "s") is None
    with pytest.raises(RuntimeError):
        ss.save_text("logs", "s", "data")


def test_tamper_fails_closed(container):
    p = ss.save_text("logs", "s", "data")
    b = bytearray(p.read_bytes())
    b[-1] ^= 0xFF  # corrupt the GCM tag
    p.write_bytes(bytes(b))
    with pytest.raises(Exception):
        ss.load_text("logs", "s")


def test_disabled_is_not_available(container, monkeypatch):
    monkeypatch.setattr(ss, "enabled", lambda: False)
    assert ss.available() is False


def test_available_and_reads_do_not_mint_a_key(container):
    """Only the first save may create a key."""
    vault = access_gate.get_current_vault()
    assert vault.get(ss._KEY_ENTRY) is None

    assert ss.available() is True
    assert vault.get(ss._KEY_ENTRY) is None
    assert ss.load_text("logs", "absent") is None
    assert ss.list_names("logs") == []
    assert vault.get(ss._KEY_ENTRY) is None

    ss.save_text("logs", "s", "data")
    assert vault.get(ss._KEY_ENTRY) is not None


def test_concurrent_first_saves_converge_on_one_key(container):
    """Concurrent saves need the same key or one writer's ciphertext becomes unreadable."""
    import threading

    vault = access_gate.get_current_vault()
    n = 20
    keys = []
    guard = threading.Lock()
    start = threading.Barrier(n)

    def worker():
        start.wait()  # Make the callers race to create the first key.
        k = ss._container_key(create=True)
        with guard:
            keys.append(k)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert keys and keys[0] is not None
    assert len(set(keys)) == 1
    assert vault.get(ss._KEY_ENTRY) == keys[0]
