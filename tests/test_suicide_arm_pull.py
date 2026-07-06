"""The dialog hides arm_pull, so it must choose a pull that leaves the pin disarmed at rest. SPEC
4.1 pairs active high with pulldown (2) and active low with pullup (1).
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

_FAILSAFE = {(1, 2), (0, 1)}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _cfg_for_index(qapp, idx):
    from src.ui.qt.suicide_dialog import SuicideSetupDialog

    d = SuicideSetupDialog()
    d.arm_level.setCurrentIndex(idx)
    return d._collect_cfg()


def test_high_armed_pair_is_failsafe(qapp):
    cfg = _cfg_for_index(qapp, 0)
    assert (cfg.arm_level, cfg.arm_pull) == (1, 2)
    assert (cfg.arm_level, cfg.arm_pull) in _FAILSAFE


def test_low_armed_pair_is_failsafe(qapp):
    cfg = _cfg_for_index(qapp, 1)
    assert (cfg.arm_level, cfg.arm_pull) == (0, 1)
    assert (cfg.arm_level, cfg.arm_pull) in _FAILSAFE
