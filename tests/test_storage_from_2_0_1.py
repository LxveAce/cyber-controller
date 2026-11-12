"""Data written by release 2.0.1 still opens.

``tests/golden/storage_2_0_1`` holds what that release wrote for a gate with a password and a
USB key, a vault with one entry, a container key and one encrypted macro. The files were made
by running the 2.0.1 sources (``make_fixture.py`` beside them says how). Each test works on a
copy, so nothing here changes the stored files.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from src.core.macro_recorder import MacroRecorder  # noqa: E402
from src.security import access_gate, vault  # noqa: E402
from src.security import physical_key as pk  # noqa: E402
from src.security import secure_store as ss  # noqa: E402

GOLDEN = Path(__file__).parent / "golden" / "storage_2_0_1"
PASSWORD = "correct horse battery staple"
NODE_KEYS = {"node-1": "00112233445566778899aabbccddeeff"}


@pytest.fixture
def released(tmp_path, monkeypatch):
    """A copy of the 2.0.1 data folder and of the USB key, with the modules pointed at them."""
    data = tmp_path / "data"
    usb = tmp_path / "usb"
    shutil.copytree(GOLDEN / "data", data)
    shutil.copytree(GOLDEN / "usb", usb)
    monkeypatch.setenv("CC_GATE_CONFIG", str(data / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(data))
    monkeypatch.setattr(ss, "_DIR", data / "secure")
    monkeypatch.setattr(ss, "_MACRO_DIR", data / "secure" / "macros")
    monkeypatch.setattr(ss, "enabled", lambda: True)
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", None)
    monkeypatch.setattr(pk, "list_removable_drives", lambda: [])   # no key plugged in
    return SimpleNamespace(data=data, usb=usb)


def _unlock_at_the_console(monkeypatch, password):
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda prompt="": password)
    return access_gate.enforce("console")


def test_the_gate_config_reads_as_configured(released):
    assert pk.config_is_corrupt() is False
    assert pk.is_configured() is True
    assert pk.has_admin_password() is True and pk.has_physical_key() is True
    assert pk.get_policy() == "either"
    assert pk.load_config()["key"]["key_id"] == "CCK-GOLDEN01"


def test_the_password_passes_the_gate_and_a_wrong_one_does_not(released):
    assert pk.check_access(password="not the password")[0] is False
    assert pk.check_access(password=PASSWORD)[0] is True
    assert pk.lockout_status()["failed_attempts"] == 0


def test_the_usb_key_passes_the_gate_and_opens_the_vault(released):
    assert pk.key_present([released.usb]) is True
    assert pk.check_access(drives=[released.usb])[0] is True
    secret = pk.present_key_secret([released.usb])
    assert secret is not None
    assert vault.open_vault({"key": secret}).get("node_keys") == NODE_KEYS


def test_the_vault_opens_and_keeps_its_entries_through_a_new_save(released):
    assert vault.is_provisioned() is True
    assert sorted(vault.factors()) == ["key", "password"]
    assert vault.open_vault({"password": b"not the password"}) is None

    opened = vault.open_vault({"password": PASSWORD.encode("utf-8")})
    assert opened is not None and opened.is_current() is True
    assert opened.get("node_keys") == NODE_KEYS
    assert len(opened.get(ss._KEY_ENTRY)) == 64

    opened.set("added_by_this_build", True)
    again = vault.open_vault({"password": PASSWORD.encode("utf-8")})
    assert again.get("node_keys") == NODE_KEYS and again.get("added_by_this_build") is True


def test_unlocking_at_the_console_opens_the_vault_for_the_session(released, monkeypatch):
    assert _unlock_at_the_console(monkeypatch, PASSWORD) is True
    current = access_gate.get_current_vault()
    assert current is not None and current.get("node_keys") == NODE_KEYS


def test_the_saved_macro_is_listed_and_loads(released, monkeypatch):
    assert _unlock_at_the_console(monkeypatch, PASSWORD) is True

    assert ss.list_names("macros") == ["recon_sweep"]
    recorder = MacroRecorder(macros_dir=released.data / "macros")
    [listed] = [m for m in recorder.list_saved_macros() if m.get("secured")]
    assert listed["name"] == "Recon Sweep"

    macro = recorder.load_macro(listed["path"])
    assert macro.name == "Recon Sweep"
    assert [(step.command, step.delay_ms) for step in macro.steps] == [
        ("scanap", 0), ("stopscan", 5000)]


def test_the_macro_editor_store_reads_the_same_entry(released, monkeypatch):
    assert _unlock_at_the_console(monkeypatch, PASSWORD) is True
    with ss.macro_definition_store(lambda: None) as store:
        [(_entry_id, filename)] = store.entries()
        payload, _revision, _charged = store.read(filename, 64 * 1024)
    assert filename == "recon_sweep.enc"
    assert json.loads(payload)["name"] == "Recon Sweep"


def test_the_container_stays_sealed_until_the_gate_is_passed(released):
    assert access_gate.get_current_vault() is None
    assert ss.list_names("macros") == []
    assert ss.load("macros", "recon_sweep") is None


def test_changing_the_password_keeps_everything_readable(released, monkeypatch):
    """The path the gate command takes: re-key the vault slot, then store the new verifier."""
    new = "a different password"
    vault.set_factor("password", new.encode("utf-8"),
                     unlock_with={"password": PASSWORD.encode("utf-8")})
    pk.set_admin_password(new)

    assert pk.check_access(password=PASSWORD)[0] is False
    assert _unlock_at_the_console(monkeypatch, new) is True
    assert access_gate.get_current_vault().get("node_keys") == NODE_KEYS
    assert ss.load("macros", "recon_sweep")["name"] == "Recon Sweep"
