"""The omnibar opens the command palette with the typed text as a fuzzy query."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _no_blocking_sd_probe(monkeypatch):
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def _quiesce(win) -> None:
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for timer in win.findChildren(QTimer):
        timer.stop()


@pytest.fixture
def win(qapp):
    w = _make_window()
    _quiesce(w)
    yield w
    try:
        w.close()
    except Exception:  # noqa: BLE001
        pass
    w.deleteLater()
    qapp.processEvents()


def test_omnibar_submit_opens_the_palette_with_the_typed_text(win):
    # Stub the dialog so the test doesn't block on user input.
    seen = []
    win._palette.open_palette_with = lambda q: seen.append(q)
    win._app_shell.omnibar_submitted.emit("crack lab")
    assert seen == ["crack lab"]


def test_prime_query_fuzzy_filters_to_the_top_match(win):
    count = win._palette.prime_query("connect")
    assert count >= 1
    top = win._palette._list.item(0)
    assert top is not None and top.text() == "Connect to Device"


def test_prime_query_empty_shows_every_command(win):
    total = len(win._palette._commands)
    assert win._palette.prime_query("") == total


def test_prime_query_no_match_selects_nothing_runnable(win):
    # Enter must have nothing to run when the query has no matches.
    assert win._palette.prime_query("zzzznomatchzzzz") == 0
    assert win._palette._list.currentItem() is None
