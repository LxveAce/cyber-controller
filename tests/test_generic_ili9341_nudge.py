"""When USB identification is ambiguous, the generic ILI9341 build can leave a CYD screen blank.
The confirmation should recommend Detect because it identifies the panel automatically.
"""
from __future__ import annotations

import pytest

flash_tab = pytest.importorskip("src.ui.qt.flash_tab")
_msg = flash_tab.FlashTab._generic_ili9341_message


def test_picker_visible_recommends_detect_first():
    title, body = _msg("marauder", 1, True)
    assert "per-chip default build" in title
    assert "Recommended:" in body
    assert "Detect board (CYD)" in body
    assert "identify the panel automatically" in body
    assert "blank" in body
    assert "per-chip default" in body


def test_undersell_phrasing_is_gone():
    _, body = _msg("marauder", 1, True)
    assert "if you know your panel" not in body.lower()


def test_simple_mode_points_at_pro_but_still_names_detect():
    _, body = _msg("marauder", 1, False)
    assert "Pro mode" in body
    assert "Detect board (CYD)" in body
    assert "blank" in body


def test_batch_count_phrasing():
    _, one = _msg("marauder", 1, True)
    assert "'marauder'" in one
    _, many = _msg("marauder", 4, True)
    assert "4 queued Marauder job(s)" in many
