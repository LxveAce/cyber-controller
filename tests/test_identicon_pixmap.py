"""The same key should paint the same face wherever Qt displays it. test_identicon.py covers the
underlying pattern and colour.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtGui")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.identicon_pixmap import identicon_pixmap  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_identicon_pixmap_renders_a_sized_nonnull_face(qapp):
    pm = identicon_pixmap("00:00:01:aa:bb:cc", px=28)
    assert pm is not None and not pm.isNull()
    assert pm.width() == 28 and pm.height() == 28


def test_identicon_pixmap_is_deterministic(qapp):
    a = identicon_pixmap("aa:bb:cc:dd:ee:ff")
    b = identicon_pixmap("aa:bb:cc:dd:ee:ff")
    assert a.toImage() == b.toImage()


def test_identicon_pixmap_differs_by_key(qapp):
    a = identicon_pixmap("00:00:01:aa:bb:cc")
    b = identicon_pixmap("de:ad:be:ef:00:11")
    assert a.toImage() != b.toImage()
