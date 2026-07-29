"""The two panels need 1024 pixels side by side, so regular windows still stack them. Check
that the offscreen widget applies the layout decision.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.layout_profile import crack_layout, layout_profile  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _tab():
    from src.ui.qt.crack_lab_tab import CrackLabTab
    return CrackLabTab(hub=None)


@pytest.mark.parametrize("w,stack", [
    (480, True),
    (800, True),
    (1440, False),
])
def test_apply_crack_layout_split(qapp, w, stack):
    tab = _tab()
    cl = crack_layout(layout_profile(w, 800, touch=False, dpi=96))
    assert cl.stack == stack
    tab._apply_crack_layout(cl)
    expected = Qt.Vertical if stack else Qt.Horizontal
    assert tab._split.orientation() == expected
    assert tab._run_btn.minimumHeight() == cl.hit_edge_pt


def test_split_flips_exactly_at_the_1024_edge(qapp):
    tab = _tab()
    tab._apply_crack_layout(crack_layout(layout_profile(1023, 800, touch=False, dpi=96)))
    assert tab._split.orientation() == Qt.Vertical
    tab._apply_crack_layout(crack_layout(layout_profile(1024, 800, touch=False, dpi=96)))
    assert tab._split.orientation() == Qt.Horizontal


def test_dense_chrome_caps_the_captures_table(qapp):
    tab = _tab()
    tab._apply_crack_layout(crack_layout(layout_profile(480, 800, touch=False, dpi=96)))
    capped = tab._captures_table.maximumHeight()
    tab._apply_crack_layout(crack_layout(layout_profile(1440, 900, touch=False, dpi=96)))
    assert capped < tab._captures_table.maximumHeight()


def test_relayout_matches_the_resolver_and_debounces(qapp):
    tab = _tab()
    for w in (400, 1600):
        tab.resize(w, 800)
        qapp.processEvents()
        tab._relayout_crack()
        p = layout_profile(max(1, tab.width()), max(1, tab.height()), touch=False,
                           dpi=tab.logicalDpiX() or 96)
        expected = Qt.Vertical if crack_layout(p).stack else Qt.Horizontal
        assert tab._split.orientation() == expected
    first = tab._last_crack_size
    tab._relayout_crack()
    assert tab._last_crack_size == first
