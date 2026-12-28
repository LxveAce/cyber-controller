"""A temporary directory and a fake vault isolate the encrypted saves."""

from __future__ import annotations

import json

import pytest

from src.config import settings
from src.core.macro_catalog import MacroCatalog, MacroLocked
from src.core.macro_recorder import MacroRecorder
from tests.test_macro_catalog import macro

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
def container(data_root, monkeypatch):
    vault = _FakeVault()  # one persistent instance so the container key is stable across save/load
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)
    monkeypatch.setattr(ss, "enabled", lambda: True)


def test_new_home_has_no_choice_and_no_container(data_root):
    assert ss.policy() == "off"
    assert ss.macro_files() == 0
    assert not data_root.exists()


@pytest.mark.parametrize("choice", [True, False])
def test_explicit_choice_precedes_evidence_of_recovery(data_root, choice):
    settings.patch_settings({"security": {"secure_container": choice}})
    (data_root / "settings.unreadable-old.json").touch()
    assert ss.policy() == ("on" if choice else "off")
    assert ss.enabled() is choice


@pytest.mark.parametrize("case", [
    "switch", "section", "refused", "damaged", "restarted", "existing", "uncountable",
])
def test_uncertain_choice_never_creates_a_plain_copy(data_root, case, monkeypatch):
    data_root.mkdir()
    path = data_root / "settings.json"
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)
    if case in ("switch", "section"):
        section = {"secure_container": 0} if case == "switch" else "bad section"
        path.write_text(json.dumps({"security": section}), encoding="utf-8")
    elif case == "refused":
        path.mkdir()
    elif case in ("damaged", "restarted"):
        path.write_text("{", encoding="utf-8")
        settings.read_settings()
        assert list(data_root.glob("settings.unreadable-*.json"))
        if case == "restarted":
            settings.patch_settings({"updates": {"enabled": False}})
            for name in ("_KEPT_AS", "_LAST_SETTINGS", "_SAVED_AFTER_RECOVERY", "_WRITTEN"):
                monkeypatch.setattr(settings, name, type(getattr(settings, name))())
            assert settings.recovery_outcome() is None
    elif case == "existing":
        folder = data_root / "secure" / "macros"
        folder.mkdir(parents=True)
        for name in ("one.enc", "two.enc", "unrelated.txt"):
            (folder / name).touch()
        assert ss.macro_files() == 2
    else:
        (data_root / "secure").mkdir()
        (data_root / "secure" / "macros").touch()

    marker = "private-macro-step-195"
    catalog = MacroCatalog(MacroRecorder(macros_dir=data_root / "macros"))
    with pytest.raises(MacroLocked):
        catalog.create(macro(commands=(marker,)))
    assert ss.policy() == "unsure" and ss.enabled() and not ss.available()
    for file in data_root.rglob("*"):
        if file.is_file():
            assert marker.encode() not in file.read_bytes()
    if case == "refused":
        settings.patch_settings({"security": {"secure_container": False}})
        assert not settings.last_change_written() and ss.policy() == "off"


def test_save_load_roundtrip(container):
    ss.save_text("logs", "session1", "TOP-SECRET-LOG-LINE")
    assert ss.load_text("logs", "session1") == "TOP-SECRET-LOG-LINE"


def test_no_plaintext_on_disk(container):
    marker = "UNIQUE-PLAINTEXT-MARKER-12345"
    p = ss.save_text("logs", "s", f"prefix {marker} suffix")
    raw = p.read_bytes()
    assert marker.encode() not in raw, "plaintext leaked into the container file"
    assert p.suffix == ".enc"


def test_sealed_when_locked(data_root, monkeypatch):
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
    assert ss.opened()
    assert ss.available() is False


def test_a_stale_vault_cannot_encrypt(container, monkeypatch):
    vault = access_gate.get_current_vault()
    monkeypatch.setattr(vault, "is_current", lambda: False)
    assert not ss.opened() and not ss.available()
    assert not vault._d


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
