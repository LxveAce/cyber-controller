from __future__ import annotations

import pytest

from src.models.target import Target, TargetType


def test_network_tab_kind_for_alpr():
    pytest.importorskip("PyQt5")
    from src.ui.qt.network_tab import _KIND_COLORS, NetworkTab

    assert "alpr" in _KIND_COLORS
    t = Target(mac="AA:BB:CC:11:22:33", target_type=TargetType.ALPR)
    assert NetworkTab._target_kind(t) == "alpr"
