"""The User Guide lists settings and health readings as static text. Check the source of
_on_user_guide against the controls and columns the app offers without opening a window.
"""

from __future__ import annotations

from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src" / "ui" / "qt" / "main_window.py"


def _user_guide_region() -> str:
    src = _SRC.read_text(encoding="utf-8")
    start = src.index("def _on_user_guide")
    end = src.index("def _on_keyboard_shortcuts", start)
    return src[start:end]


def test_user_guide_does_not_advertise_absent_settings():
    guide = _user_guide_region()
    for phantom in ("Auto-reconnect", "Theme", "Macro directory", "Health polling interval",
                    "Cross-comm auto-routing"):
        assert phantom not in guide, f"User Guide still advertises the non-existent setting {phantom!r}"


def test_user_guide_does_not_claim_a_temperature_readout():
    assert "temperature" not in _user_guide_region().lower()


def test_user_guide_lists_settings_that_actually_exist():
    guide = _user_guide_region()
    for real in ("Flash baud", "Secure Container", "Access Gate", "Firmware vault"):
        assert real in guide, f"User Guide no longer documents the real setting {real!r}"
