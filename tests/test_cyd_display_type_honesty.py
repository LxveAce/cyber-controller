"""display_type describes the panel and does not select a build. The 3.5-inch CYD uses
ST7796, Guition uses ST7789 and the single-USB 2.8-inch CYD uses ILI9341. Keep profiles
consistent with tools/cyd_probe because a build for the wrong controller can blank the
display.
"""
from __future__ import annotations

import json
from pathlib import Path

_PROFILE_DIR = Path(__file__).resolve().parent.parent / "src" / "config" / "profiles"
_PROFILES = sorted(_PROFILE_DIR.glob("*.json"))


def _boards_with_display():
    for path in _PROFILES:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        for board in data.get("boards", []):
            if isinstance(board, dict) and "display_type" in board:
                yield path.name, str(board.get("name", "")), board["display_type"]


def test_profiles_exist():
    """An empty glob would let every profile check pass vacuously."""
    assert _PROFILES, "no profile JSONs found — path resolution is wrong"
    assert list(_boards_with_display()), "no boards declare display_type — check the schema key"


def test_three_five_inch_cyd_is_st7796_not_ili9341():
    offenders = [
        (prof, name, dt)
        for prof, name, dt in _boards_with_display()
        if "3.5" in name and dt != "st7796"
    ]
    assert not offenders, f"3.5\" CYD rows mislabelled (must be st7796): {offenders}"


def test_guition_cyd_is_st7789_not_ili9341():
    offenders = [
        (prof, name, dt)
        for prof, name, dt in _boards_with_display()
        if "guition" in name.lower() and dt != "st7789"
    ]
    assert not offenders, f"Guition CYD rows mislabelled (must be st7789): {offenders}"


def test_display_type_values_are_known_controllers():
    known = {"ili9341", "st7789", "st7796", "st7735", "ili9488", "gc9a01"}
    bad = [(prof, name, dt) for prof, name, dt in _boards_with_display() if dt not in known]
    assert not bad, f"unknown display_type token(s): {bad}"
