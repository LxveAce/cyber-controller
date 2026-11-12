"""The container encrypts recordings at rest. Plaintext JSON is allowed only when the container is
disabled.
"""

from __future__ import annotations

import pytest

ss = pytest.importorskip("src.security.secure_store")
from src.security import access_gate  # noqa: E402
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep  # noqa: E402


class _FakeVault:
    def __init__(self):
        self._d = {}

    def get(self, k, default=None):
        return self._d.get(k, default)

    def set(self, k, v):
        self._d[k] = v

    def is_current(self):
        return True


def test_macro_saved_into_container(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    vault = _FakeVault()
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)
    monkeypatch.setattr(ss, "enabled", lambda: True)

    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    m = Macro(name="Recon Sweep", steps=[MacroStep(command="scanap")])
    p = rec.save_macro(m)

    assert p.suffix == ".enc"
    assert ss.is_container_path(p)
    assert b"scanap" not in p.read_bytes()

    listed = rec.list_saved_macros()
    assert any(x["secured"] and x["name"] == "Recon Sweep" for x in listed)

    loaded = rec.load_macro(p)
    assert loaded.name == "Recon Sweep"
    assert loaded.steps[0].command == "scanap"

    assert rec.delete_macro(p) is True
    assert not p.exists()


def test_macro_tamper_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    vault = _FakeVault()
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: vault)
    monkeypatch.setattr(ss, "enabled", lambda: True)

    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    p = rec.save_macro(Macro(name="T", steps=[MacroStep(command="x")]))
    b = bytearray(p.read_bytes())
    b[-1] ^= 0xFF
    p.write_bytes(bytes(b))
    with pytest.raises(Exception):
        rec.load_macro(p)


def test_macro_plaintext_when_container_off(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    monkeypatch.setattr(ss, "enabled", lambda: False)
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)

    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    p = rec.save_macro(Macro(name="Plain", steps=[MacroStep(command="hop")]))
    assert p.suffix == ".json"
    assert rec.load_macro(p).steps[0].command == "hop"
    assert all(not x.get("secured") for x in rec.list_saved_macros())


def test_macro_refuses_plaintext_when_enabled_but_locked(tmp_path, monkeypatch):
    """A locked container must never cause a plaintext fallback."""
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    monkeypatch.setattr(ss, "enabled", lambda: True)
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)

    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    with pytest.raises(RuntimeError):
        rec.save_macro(Macro(name="Secret Sweep", steps=[MacroStep(command="scanap")]))
    md = tmp_path / "macros"
    assert not md.exists() or not any(md.glob("*.json"))


def test_list_skips_malformed_plaintext_macros(tmp_path, monkeypatch):
    """One unreadable macro must leave the rest of the catalog available."""
    monkeypatch.setattr(ss, "_DIR", tmp_path / "secure")
    monkeypatch.setattr(ss, "enabled", lambda: False)
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: None)

    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    good = rec.save_macro(Macro(name="Good", steps=[MacroStep(command="scanap")]))
    assert good.suffix == ".json"

    md = tmp_path / "macros"
    (md / "bad_array.json").write_text("[]", encoding="utf-8")
    (md / "bad_steps.json").write_text('{"name":"x","steps":5}', encoding="utf-8")
    (md / "not_json.json").write_text("{not json", encoding="utf-8")

    listed = rec.list_saved_macros()

    by_name = {x["name"]: x for x in listed}
    assert "Good" in by_name
    assert by_name["Good"]["step_count"] == 1
    assert not any(x["path"].endswith("bad_array.json") for x in listed)
    # An object with invalid steps still has a catalog entry with zero steps.
    assert all(isinstance(x["step_count"], int) for x in listed)
    salvaged = [x for x in listed if x["path"].endswith("bad_steps.json")]
    assert all(x["step_count"] == 0 for x in salvaged)


def test_enabled_fails_closed_on_settings_error(monkeypatch):
    """Treating a settings error as disabled would allow a plaintext write."""
    import src.config.settings as settings_mod

    def boom():
        raise RuntimeError("settings backend exploded")

    monkeypatch.setattr(settings_mod, "load_settings", boom)
    with pytest.raises(Exception):
        ss.enabled()
