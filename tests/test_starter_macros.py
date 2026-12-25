from __future__ import annotations

import os
from contextlib import nullcontext

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core.macro_recorder import (
    Macro,
    MacroRecorder,
    MacroStep,
)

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
