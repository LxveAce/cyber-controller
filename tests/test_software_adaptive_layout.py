"""The software tab stacks its columns on small screens. A whole-disk write erases the USB drive
and must wait for explicit confirmation at every size.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QBoxLayout, QMessageBox  # noqa: E402

from src.ui.qt import touch_mode as TM  # noqa: E402
from src.ui.qt.layout_profile import layout_profile  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _reset_touch():
    TM.set_touch_mode("off")
    yield
    TM.set_touch_mode("auto")


@pytest.fixture(autouse=True)
def _no_real_drive_scan(monkeypatch):
    """The PowerShell scan can outlive the tab. Destroying a running Qt thread aborts the
    interpreter.
    """
    import src.ui.qt.software_tab as ST
    monkeypatch.setattr(ST.sd, "detect_sd_cards", lambda *_a, **_k: [])


def _tab():
    from src.ui.qt.software_tab import SoftwareTab
    tab = SoftwareTab()
    if tab._drive_scan is not None:
        tab._drive_scan.wait()
    QApplication.processEvents()
    return tab


def test_top_row_stacks_on_compact(qapp):
    tab = _tab()
    tab.resize(480, 800)
    qapp.processEvents()
    tab._last_sw_size = None
    tab._relayout_software()
    assert tab._top_row.direction() == QBoxLayout.TopToBottom
    tab.resize(1200, 800)
    qapp.processEvents()
    tab._relayout_software()
    assert tab._top_row.direction() == QBoxLayout.LeftToRight


def _arm_flashable(tab):
    """Select a resolved image and drive so the flash request reaches confirmation."""
    tab._current_entry = lambda: SimpleNamespace(name="Kali", id="kali")   # type: ignore[assignment]
    tab._resolved = SimpleNamespace(version="2025.1")
    tab._drive_combo.addItem("USB (8 GB removable)", SimpleNamespace(device="/dev/fakeusb"))
    tab._drive_combo.setCurrentIndex(tab._drive_combo.count() - 1)


class _StubSignal:
    def connect(self, *_a, **_k):
        pass


class _StubWorker:
    started = []

    def __init__(self, *a, **k):
        self.progress = _StubSignal()
        self.finished = _StubSignal()

    def start(self):
        _StubWorker.started.append(True)


def test_destructive_write_does_not_start_when_confirm_declined(qapp, monkeypatch):
    import src.ui.qt.software_tab as ST
    tab = _tab()
    _arm_flashable(tab)
    _StubWorker.started = []
    monkeypatch.setattr(ST, "_OSFlashWorker", _StubWorker)
    monkeypatch.setattr(ST.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: QMessageBox.No))
    tab._on_flash()
    assert _StubWorker.started == []
    assert tab._worker is None


def test_destructive_write_starts_only_after_confirm_accepted(qapp, monkeypatch):
    import src.ui.qt.software_tab as ST
    tab = _tab()
    _arm_flashable(tab)
    _StubWorker.started = []
    monkeypatch.setattr(ST, "_OSFlashWorker", _StubWorker)
    monkeypatch.setattr(ST.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    tab._on_flash()
    assert _StubWorker.started == [True]


def test_relayout_matches_the_resolver_and_debounces(qapp):
    tab = _tab()
    for w in (400, 1400):
        tab.resize(w, 800)
        qapp.processEvents()
        tab._relayout_software()
        p = layout_profile(max(1, tab.width()), max(1, tab.height()), touch=False,
                           dpi=tab.logicalDpiX() or 96)
        expected = QBoxLayout.TopToBottom if p.is_compact else QBoxLayout.LeftToRight
        assert tab._top_row.direction() == expected
    first = tab._last_sw_size
    tab._relayout_software()
    assert tab._last_sw_size == first
