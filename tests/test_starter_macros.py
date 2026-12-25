"""Seeding writes files without transmitting. Preserve user macros and respect deletions recorded
in .seeded.json. Playback of offensive macros requires confirmation.
"""

from __future__ import annotations

import json
import os
from contextlib import nullcontext
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core.macro_recorder import (
    _SEEDED_LEDGER,
    Macro,
    MacroRecorder,
    MacroStep,
    is_offensive_macro,
)

_BUILTIN_DIR = Path(__file__).resolve().parent.parent / "src" / "core" / "default_macros"


def test_ships_thirteen_builtins():
    files = sorted(_BUILTIN_DIR.glob("cc_*.json"))
    assert len(files) == 13


def test_builtins_match_real_macro_shape():
    for f in sorted(_BUILTIN_DIR.glob("cc_*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        expected = {"name", "description", "steps", "created_at", "device_protocol"}
        assert set(data) == expected, f.name
        macro = Macro.from_dict(data)
        assert macro.to_dict()["steps"] == data["steps"]


def test_builtins_use_real_protocol_commands():
    """A verb the firmware ignores can leave later steps with an empty list. Raw passthrough
    protocols have no catalog to check.
    """
    from src.protocols import get_protocol

    def skeleton(cmd: str) -> tuple[str, ...]:
        # Compare verbs and flags because templates and catalogs spell placeholders differently.
        toks = cmd.split()
        return (toks[0], *[t for t in toks[1:] if t.startswith("-")]) if toks else ()

    for f in sorted(_BUILTIN_DIR.glob("cc_*.json")):
        macro = Macro.from_dict(json.loads(f.read_text(encoding="utf-8")))
        base = macro.device_protocol.removesuffix("-attack")
        catalog = get_protocol(base).get_commands()
        if not catalog:
            continue  # Generic passthrough: nothing to validate against
        known = {skeleton(c.name) for c in catalog}
        for step in macro.steps:
            skel = skeleton(step.command)
            assert skel in known, f"{f.name}: step '{step.command}' -> {skel} is not a real {base} command"


def test_exactly_one_offensive_template():
    """Only one starter is marked as an attack template. Other starters may still require
    confirmation if the terminal classifier flags a step.
    """
    from src.core import safety
    templates = []
    for f in sorted(_BUILTIN_DIR.glob("cc_*.json")):
        macro = Macro.from_dict(json.loads(f.read_text(encoding="utf-8")))
        if macro.device_protocol.endswith("-attack"):
            templates.append(macro.name)
            assert is_offensive_macro(macro), f"{macro.name}: attack template must be arm-gated"
        elif is_offensive_macro(macro):
            assert any(safety.classify(s.command.strip()) for s in macro.steps), (
                f"{macro.name}: arm-gated but no step safety.classify flags — gate over-gates"
            )
    assert len(templates) == 1
    assert templates[0].startswith("[TEMPLATE")


def test_excluded_firmwares_not_shipped():
    protos = set()
    for f in sorted(_BUILTIN_DIR.glob("cc_*.json")):
        protos.add(Macro.from_dict(json.loads(f.read_text(encoding="utf-8"))).device_protocol)
    assert "meshtastic" not in protos  # Uses serial protobuf.
    assert "esp32-div" not in protos  # Uses buttons and menus.


def test_first_run_seeds_all_builtins(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    written = rec.seed_default_macros()
    assert len(written) == 13
    listed = {m["name"] for m in rec.list_saved_macros()}
    assert "Marauder — AP scan + list" in listed
    # ledger is present but never surfaces as a macro
    assert (rec.macros_dir / _SEEDED_LEDGER).is_file()
    assert not any(m["name"].startswith(".seeded") for m in rec.list_saved_macros())


def test_seeding_is_idempotent(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    assert len(rec.seed_default_macros()) == 13
    assert rec.seed_default_macros() == []


def test_seeding_never_clobbers_user_macro(tmp_path):
    macros_dir = tmp_path / "macros"
    macros_dir.mkdir(parents=True)
    clash = macros_dir / "cc_marauder_ap_scan.json"
    user_macro = Macro(name="MY OWN SCAN", steps=[MacroStep(command="mine")])
    clash.write_text(json.dumps(user_macro.to_dict()), encoding="utf-8")

    rec = MacroRecorder(macros_dir=macros_dir)
    written = rec.seed_default_macros()

    assert clash not in written
    assert json.loads(clash.read_text(encoding="utf-8"))["name"] == "MY OWN SCAN"


def test_deleted_builtin_is_not_reseeded(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    rec.seed_default_macros()

    victim = rec.macros_dir / "cc_ghostesp_ble_scan.json"
    assert victim.exists()
    victim.unlink()

    reseeded = rec.seed_default_macros()
    assert reseeded == []
    assert not victim.exists()


def test_seeding_writes_plaintext_files_only(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    rec.seed_default_macros()
    for f in rec.macros_dir.glob("cc_*.json"):
        json.loads(f.read_text(encoding="utf-8"))  # readable plaintext JSON, not encrypted


def test_is_offensive_flags_attack_protocol():
    m = Macro(name="x", device_protocol="marauder-attack", steps=[MacroStep(command="scanap")])
    assert is_offensive_macro(m) is True


def test_is_offensive_flags_template_name():
    m = Macro(name="[TEMPLATE — REVIEW] whatever", steps=[MacroStep(command="scanap")])
    assert is_offensive_macro(m) is True


def test_is_offensive_flags_attack_verb_step():
    m = Macro(name="plain", steps=[MacroStep(command="attack -t deauth")])
    assert is_offensive_macro(m) is True


def test_is_offensive_flags_real_attack_commands_that_bypassed_exact_match():
    # A transmitting verb may have a longer first token than the catalog keyword.
    for cmd in ("beaconspam -r", "karma -s HomeNet", "AT+DEAUTHIDX=ALL", "probe",
                "blespam apple", "startportal", "subghz tx_from_file /x.sub"):
        m = Macro(name="plain", steps=[MacroStep(command=cmd)])
        assert is_offensive_macro(m) is True, cmd


def test_is_offensive_flags_embedded_verb_attack_commands():
    # Recorded macros may lack template markers. The per-step check must recognize HaleHound
    # verbs even after another token or a different separator.
    for cmd in ("wifi_deauth", "ble_cinder", "subghz_replay", "mousejack"):
        m = Macro(name="my recording", device_protocol="", steps=[MacroStep(command=cmd)])
        assert is_offensive_macro(m) is True, cmd


def test_macro_arm_gate_agrees_with_danger_classifier():
    from src.core import safety

    for cmd in ("wifi_deauth", "ble_cinder", "subghz_replay", "mousejack", "attack -t deauth"):
        assert safety.classify(cmd) != ""
        m = Macro(name="my recording", device_protocol="", steps=[MacroStep(command=cmd)])
        assert is_offensive_macro(m) is True, cmd


def test_benign_recon_commands_are_not_flagged():
    for cmd in ("scanap", "stopscan", "list -a", "select -a 3", "channel 6", "clearlist"):
        m = Macro(name="plain", steps=[MacroStep(command=cmd)])
        assert is_offensive_macro(m) is False, cmd


def test_safe_recon_macro_is_not_offensive():
    m = Macro(
        name="Marauder — AP scan + list",
        device_protocol="marauder",
        steps=[
            MacroStep(command="scanall"),
            MacroStep(command="stopscan"),
            MacroStep(command="list -a"),
        ],
    )
    assert is_offensive_macro(m) is False


pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QMessageBox  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _FakeConn:
    is_connected = True

    def write(self, _cmd):  # pragma: no cover - never reached (playback is monkeypatched)
        pass


class _FakeDM:
    def scan_ports(self):
        return []

    def get_connection(self, _port):
        return _FakeConn()

    def get_device(self, _port):
        return None

    def bind(self, _port):
        return _FakeConn()

    def hold(self, _port, _bound):
        return nullcontext()

    def send_text(self, _port, _text, **_kwargs):
        return None


def _counter(calls, key):
    def _inc(*_a, **_k):
        calls[key] += 1
    return _inc


def _make_tab(tmp_path, macro):
    from src.ui.qt.macro_tab import MacroTab

    rec = MacroRecorder(macros_dir=tmp_path / "macros")
    tab = MacroTab(rec, _FakeDM())
    tab._port_combo.addItem("COM_FAKE -- fake", "COM_FAKE")
    tab._port_combo.setCurrentIndex(tab._port_combo.count() - 1)
    tab._current_macro = macro
    return tab, rec


def test_offensive_macro_triggers_confirm_gate(qapp, tmp_path, monkeypatch):
    macro = Macro(
        name="[TEMPLATE — REVIEW] Marauder — targeted deauth",
        device_protocol="marauder-attack",
        steps=[MacroStep(command="attack -t deauth")],
    )
    tab, rec = _make_tab(tmp_path, macro)

    calls = {"warned": 0, "played": 0}
    monkeypatch.setattr(rec, "play", _counter(calls, "played"))

    def fake_warning(*_a, **_k):
        calls["warned"] += 1
        return QMessageBox.No

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(fake_warning))

    tab._on_play()
    assert calls["warned"] == 1
    assert calls["played"] == 0

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Yes))
    tab._on_play()
    assert calls["played"] == 1


def test_safe_macro_plays_without_gate(qapp, tmp_path, monkeypatch):
    macro = Macro(
        name="Marauder — AP scan + list",
        device_protocol="marauder",
        steps=[MacroStep(command="scanall"), MacroStep(command="stopscan")],
    )
    tab, rec = _make_tab(tmp_path, macro)

    calls = {"warned": 0, "played": 0}
    monkeypatch.setattr(rec, "play", _counter(calls, "played"))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(_counter(calls, "warned")))

    tab._on_play()
    assert calls["warned"] == 0
    assert calls["played"] == 1
