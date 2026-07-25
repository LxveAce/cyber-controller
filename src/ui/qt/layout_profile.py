"""Pure, Qt-free layout resolver for the adaptive GUI rebuild (Wave 3).

Only use depth_hint to seed an unset preference on first run. Never override the user's
Simple or Pro choice in interface.mode or hide Pro controls based on screen size.
"""
from __future__ import annotations

from dataclasses import dataclass

# Breakpoints in reference points (device-independent; 96 dpi == 1 px per point).
COMPACT_MAX = 600.0
REGULAR_MAX = 1024.0

REFERENCE_DPI = 96.0

# Minimum interactive hit-target edge, in reference points (callers scale back up by dpi/96).
TOUCH_TARGET_PT = 44    # Apple/Material touch minimum
POINTER_TARGET_PT = 28  # comfortable for a mouse/trackpad


@dataclass(frozen=True)
class LayoutProfile:
    """Immutable description of how the UI should arrange itself for one geometry + input pair."""

    size: str            # "compact" | "regular" | "expanded"
    density: str         # "touch" | "pointer"
    depth_hint: str      # The user's Ctrl+M choice takes precedence.
    columns: int         # suggested column count for grid surfaces
    min_target_pt: int   # minimum hit-target edge in reference points
    dense_chrome: bool   # collapse toolbars / prefer overflow menus when True
    ref_width: float     # dpi-normalized width the classification was made on
    ref_height: float    # dpi-normalized height

    @property
    def is_compact(self) -> bool:
        return self.size == "compact"

    @property
    def is_expanded(self) -> bool:
        return self.size == "expanded"

    @property
    def is_touch(self) -> bool:
        return self.density == "touch"


def _size_class(ref_width: float) -> str:
    if ref_width < COMPACT_MAX:
        return "compact"
    if ref_width < REGULAR_MAX:
        return "regular"
    return "expanded"


def layout_profile(
    width: float,
    height: float,
    touch: bool = False,
    dpi: float = REFERENCE_DPI,
) -> LayoutProfile:
    """Use raw pixel dimensions and logical DPI. At the default 96 DPI, pixels equal
    reference points. Clamp nonpositive dimensions to zero and fall back to 96 for
    invalid DPI to avoid division by zero.
    """
    safe_dpi = dpi if dpi and dpi > 0 else REFERENCE_DPI
    scale = REFERENCE_DPI / safe_dpi
    ref_width = max(0.0, width) * scale
    ref_height = max(0.0, height) * scale

    size = _size_class(ref_width)
    density = "touch" if touch else "pointer"

    # Use the layout only to suggest an initial mode. Keep the user's choice.
    depth_hint = "simple" if (size == "compact" or touch) else "pro"

    columns = 1 if size == "compact" else 2 if size == "regular" else 3
    min_target_pt = TOUCH_TARGET_PT if touch else POINTER_TARGET_PT
    dense_chrome = size == "compact"

    return LayoutProfile(
        size=size,
        density=density,
        depth_hint=depth_hint,
        columns=columns,
        min_target_pt=min_target_pt,
        dense_chrome=dense_chrome,
        ref_width=ref_width,
        ref_height=ref_height,
    )


# ── Per-screen layout decisions (pure; the widgets apply them) ──────────────────────────────────
# Wave-3 rebuild: keep each screen's "how do I arrange for this profile" decision here as pure data,
# so it's unit-testable without a live Qt widget. The widget only maps the decision to Qt calls.
@dataclass(frozen=True)
class FlashLayout:
    """How the Flash tab arranges its top row (port · profile · actions) for a given profile."""

    stack_top_row: bool   # True = stack the three cards vertically (compact); else a horizontal row
    collapse_chrome: bool  # dense chrome (compact) — collapse toolbars / trim non-essential status


def flash_layout(profile: LayoutProfile) -> FlashLayout:
    """Decide the Flash tab's top-row arrangement from a :class:`LayoutProfile`. Depends only on the
    SIZE axis (a cramped canvas stacks; anything roomier keeps the row). Depth (Simple/Pro) is the
    user's separate choice and is NOT touched here."""
    return FlashLayout(stack_top_row=profile.is_compact, collapse_chrome=profile.dense_chrome)


@dataclass(frozen=True)
class DeviceLayout:
    """How the Devices tab arranges its device-list / detail split for a given profile."""

    stack_panels: bool     # True = stack the list above the detail (compact); else side-by-side
    collapse_chrome: bool  # dense chrome (compact) — collapse toolbars / trim non-essential status


def device_layout(profile: LayoutProfile) -> DeviceLayout:
    """Decide the Devices tab's split orientation from a :class:`LayoutProfile`. Size-driven only: a
    cramped canvas stacks the device list above the detail panel (the horizontal splitter turns
    vertical); anything roomier keeps them side by side. Depth (Simple/Pro) is the user's separate
    choice and is NOT touched here."""
    return DeviceLayout(stack_panels=profile.is_compact, collapse_chrome=profile.dense_chrome)
