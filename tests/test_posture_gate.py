"""Recon and Offense are display states. Authorized-use consent and per-command confirmation still
apply in either posture. Reset the process-wide state between tests.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core import posture as P  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _reset_posture():
    P.set_posture(P.POSTURE_RECON)
    yield
    P.set_posture(P.POSTURE_RECON)


def test_default_is_recon_and_set_get_round_trips():
    assert P.get_posture() == P.POSTURE_RECON
    P.set_posture(P.POSTURE_OFFENSE)
    assert P.get_posture() == P.POSTURE_OFFENSE


def test_bogus_posture_is_ignored():
    P.set_posture(P.POSTURE_OFFENSE)
    P.set_posture("nonsense")
    assert P.get_posture() == P.POSTURE_OFFENSE


def test_posture_exposes_no_usage_gate():
    assert not hasattr(P, "offensive_blocked")
    assert not hasattr(P, "block_reason")


def test_page_layout_constants_do_not_drift_from_core():
    from src.ui.qt.page_layout import POSTURE_OFFENSE, POSTURE_RECON
    assert (POSTURE_RECON, POSTURE_OFFENSE) == (P.POSTURE_RECON, P.POSTURE_OFFENSE)


def test_binder_mirrors_the_visible_posture_into_the_state(qapp):
    from src.ui.qt.page_layout import PageLayout
    from src.ui.qt.page_layout_binder import PageLayoutBinder
    layout = PageLayout()
    PageLayoutBinder(layout, hub=None, authorize_offense=lambda: True)
    assert P.get_posture() == P.POSTURE_RECON
    layout.set_posture(P.POSTURE_OFFENSE)
    assert P.get_posture() == P.POSTURE_OFFENSE
    layout.set_posture(P.POSTURE_RECON)
    assert P.get_posture() == P.POSTURE_RECON
