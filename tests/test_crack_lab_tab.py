"""Offscreen validation and consent checks must prevent a worker from starting on missing
input or declined consent. No external tool runs.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QMessageBox  # noqa: E402

import src.ui.qt.crack_lab_tab as clt  # noqa: E402
from src.ui.qt.crack_lab_tab import CrackLabTab  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_tab_constructs_and_populates(qapp):
    tab = CrackLabTab()
    assert tab._capture_edit is not None
    assert tab._wordlist_combo is not None
    assert tab._backend_combo is not None
    assert tab._run_btn is not None and tab._log is not None
    assert tab._tools_label.text()
    assert tab._wordlist_combo.count() >= 1
    assert tab._backend_combo.count() >= 1


def test_run_rejects_missing_capture(qapp, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(clt.cp, "available_backends", lambda _t: ["hashcat"])
    tab = CrackLabTab()
    tab._backend_combo.clear()
    tab._backend_combo.addItem("hashcat")
    tab._capture_edit.setText("")
    tab._on_run()
    assert warned, "missing capture should warn"
    assert tab._worker is None, "no crack worker should start"


def test_consent_declined_starts_no_worker(qapp, monkeypatch, tmp_path):
    cap = tmp_path / "cap.hc22000"
    cap.write_text("WPA*01*deadbeef*aabbccddeeff*112233445566*7373696400*00*00\n", encoding="utf-8")
    wl = tmp_path / "words.txt"
    wl.write_text("password\nletmein\n", encoding="utf-8")

    monkeypatch.setattr(clt.cp, "available_backends", lambda _t: ["hashcat"])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)

    tab = CrackLabTab()
    tab._backend_combo.clear()
    tab._backend_combo.addItem("hashcat")
    tab._capture_edit.setText(str(cap))
    tab._wordlist_combo.clear()
    tab._wordlist_combo.addItem("words.txt", str(wl))
    tab._on_run()
    assert tab._worker is None, "declining consent must start no crack worker"
    assert tab._run_btn.isEnabled(), "run button stays enabled after a declined run"
