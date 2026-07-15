"""With Marauder already selected, no profile reload applies the detected CYD variant. Match
the key to the asset filename so the picker cannot silently fall back to a generic panel.
Qt runs offscreen.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

import src.ui.qt.flash_tab as flash_tab  # noqa: E402
from src.core.cyd_detect import CydResult  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def flash_tab_widget(qapp, tmp_path, monkeypatch):
    import src.config.settings as S
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json")
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])
    # Keep the picker on Auto with the detected key absent. Never start the network loader.
    monkeypatch.setattr(flash_tab._VariantLoader, "start", lambda self: None)

    from PyQt5.QtCore import QTimer

    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow

    bus = EventBus()
    win = CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for t in win.findChildren(QTimer):
        t.stop()
    yield win._flash_tab
    try:
        win.close()
    except Exception:  # noqa: BLE001
        pass
    win.deleteLater()
    qapp.processEvents()


def _marauder_name(ft) -> str:
    for name, path in ft._profiles.items():
        if ft._is_marauder(ft._fe.load_profile(path)):
            return name
    raise AssertionError("no Marauder profile found on disk")


def _detect(variant: str, *, ambiguous: bool = False, confidence: str = "high") -> CydResult:
    return CydResult(
        is_cyd=True, confidence=confidence, ambiguous=ambiguous, controller="ST7789",
        touch="resistive", variant=variant, label=variant, responded=True, raw="probe",
    )


def test_detect_applies_variant_when_marauder_already_selected(flash_tab_widget):
    ft = flash_tab_widget
    ft._profile_combo.setCurrentText(_marauder_name(ft))  # Marauder is ALREADY the current profile
    ft._variant_combo.setCurrentIndex(0)                  # Auto (data "")
    assert ft._variant_combo.currentData() == ""

    ft._on_detect_done(_detect("cyd_2432S028_2usb"))

    assert ft._variant_combo.currentData() == "cyd_2432S028_2usb", (
        "a CYD detect with Marauder already selected must pre-select the detected variant, not "
        "silently leave the picker on Auto (which flashes the generic ILI9341 over the panel)"
    )
    assert ft._pending_variant is None


def test_detect_3_5_inch_applied_when_marauder_already_selected(flash_tab_widget):
    # The larger panel also needs its own variant.
    ft = flash_tab_widget
    ft._profile_combo.setCurrentText(_marauder_name(ft))
    ft._variant_combo.setCurrentIndex(0)
    ft._on_detect_done(_detect("cyd_3_5_inch"))
    assert ft._variant_combo.currentData() == "cyd_3_5_inch"
    assert ft._pending_variant is None


def test_non_cyd_result_leaves_picker_on_auto(flash_tab_widget):
    ft = flash_tab_widget
    ft._profile_combo.setCurrentText(_marauder_name(ft))
    ft._variant_combo.setCurrentIndex(0)
    ft._on_detect_done(CydResult(is_cyd=False, responded=True, variant=""))
    assert ft._variant_combo.currentData() == ""
    assert ft._pending_variant is None
