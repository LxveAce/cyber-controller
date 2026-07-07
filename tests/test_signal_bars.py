"""Numeric RSSI cells bypass the default painter, so the delegate must draw the row selection
itself.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QRect  # noqa: E402
from PyQt5.QtGui import (  # noqa: E402
    QColor,
    QImage,
    QPainter,
    QStandardItem,
    QStandardItemModel,
)
from PyQt5.QtWidgets import QApplication, QStyle, QStyleOptionViewItem  # noqa: E402

from src.ui.qt.widgets.signal_bars import SignalBarsDelegate  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


_SELECTION_FILL = QColor("#1c2128").rgb()


def _paint_cell(delegate: SignalBarsDelegate, *, selected: bool) -> QImage:
    model = QStandardItemModel(1, 1)
    model.setItem(0, 0, QStandardItem("-57"))
    index = model.index(0, 0)

    img = QImage(120, 40, QImage.Format_ARGB32)
    img.fill(QColor("#000000"))                            # distinct from the #1c2128 selection fill
    painter = QPainter(img)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, 120, 40)
    if selected:
        opt.state |= QStyle.State_Selected
    delegate.paint(painter, opt, index)
    painter.end()
    return img


def test_selected_rssi_cell_draws_selection_background(qapp):
    delegate = SignalBarsDelegate()
    # The corner at (2, 2) is clear of bars and text, leaving only the background or selection
    # fill.
    selected = _paint_cell(delegate, selected=True)
    unselected = _paint_cell(delegate, selected=False)

    assert selected.pixel(2, 2) == _SELECTION_FILL
    assert unselected.pixel(2, 2) != _SELECTION_FILL
