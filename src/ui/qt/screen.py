"""Scale Qt windows for touch panels and desktops. Enable fractional scaling before
QApplication starts. Shrink the 900x600 minimum to fit smaller screens. Recommend Simple
for small or touch displays only if the user hasn't chosen a mode. Size and mode
calculations need no Qt.
"""

from __future__ import annotations


def enable_high_dpi() -> bool:
    """Set high-DPI attributes before QApplication reads them at construction. Return
    True if applied, or False without changes if an instance already exists.
    """
    try:
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QApplication
    except Exception:  # noqa: BLE001 — PyQt5 not installed (headless/CLI); nothing to do
        return False

    if QApplication.instance() is not None:
        return False

    try:
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
        # QtWebEngine requires shared GL contexts before QApplication exists, even if it is only
        # used as a fallback.
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    except Exception:  # noqa: BLE001 — very old Qt; best-effort
        pass
    # Keep fractional scaling on high-density screens.
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:  # noqa: BLE001 — attribute absent on older PyQt5
        pass
    return True


def adaptive_minimum_size(
    avail_w: int,
    avail_h: int,
    *,
    want_w: int = 900,
    want_h: int = 600,
    floor_w: int = 480,
    floor_h: int = 320,
    margin_w: int = 40,
    margin_h: int = 80,
) -> tuple[int, int]:
    """Return a window minimum size that actually fits the available screen.

    The desktop ideal is ``want_w x want_h`` (900x600), but a 800x480 / 1024x600 cyberdeck panel can't
    hold a 900-wide window — so clamp the minimum down to ``avail - margin``, never below ``floor`` (480x320,
    small enough for the tiniest common deck screens). Pure; no Qt needed.
    """
    w = max(floor_w, min(want_w, avail_w - margin_w))
    h = max(floor_h, min(want_h, avail_h - margin_h))
    return (w, h)


def adaptive_launch_size(
    avail_w: int,
    avail_h: int,
    *,
    want_w: int = 1280,
    want_h: int = 800,
    margin_w: int = 20,
    margin_h: int = 40,
) -> tuple[int, int]:
    """Return an initial window size clamped to the screen (so it doesn't open larger than a small deck)."""
    return (min(want_w, avail_w - margin_w), min(want_h, avail_h - margin_h))


def recommended_ui_mode(
    avail_h: int,
    explicit: str | None = None,
    *,
    touch: bool = False,
    small_h: int = 600,
) -> str:
    """Honor an explicit Simple or Pro choice. Otherwise prefer Simple on touch or small
    screens for larger targets and Pro on roomy desktops.
    """
    e = (explicit or "").lower()
    if e in ("simple", "pro"):
        return e
    if touch or avail_h <= small_h:
        return "simple"
    return "pro"
