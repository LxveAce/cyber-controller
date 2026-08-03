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
    # Touch density can change navigation even at the same width.
    nav_mode: str = "sidebar"
    rail_px: int = 200              # nav rail/sidebar width in reference points (0 when bottombar)
    terminal_docked: bool = True    # docked terminal (True) vs a pull-up/full-screen sheet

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

    if size == "compact":
        nav_mode, rail_px, terminal_docked = "bottombar", 0, False          # phone: bottom tab bar
    elif size == "regular" and touch:
        # An 800 by 480 touch display has regular width but still needs a narrow rail and an
        # undocked terminal.
        nav_mode, rail_px, terminal_docked = "rail", 64, False
    else:
        nav_mode, rail_px, terminal_docked = "sidebar", 200, True   # desktop / regular-pointer

    return LayoutProfile(
        size=size,
        density=density,
        depth_hint=depth_hint,
        columns=columns,
        min_target_pt=min_target_pt,
        dense_chrome=dense_chrome,
        ref_width=ref_width,
        ref_height=ref_height,
        nav_mode=nav_mode,
        rail_px=rail_px,
        terminal_docked=terminal_docked,
    )


def min_target_qss(min_target_pt: int) -> str:
    """Return QSS for a minimum hit height. A nonpositive target returns '' so the
    widget can clear touch styling for a pointer.
    """
    pt = int(min_target_pt)
    if pt <= 0:
        return ""
    return f"QPushButton, QToolButton, QComboBox, QLineEdit {{ min-height: {pt}px; }}"


# ── Per-screen layout decisions (pure; the widgets apply them) ──────────────────────────────────
# Wave-3 rebuild: keep each screen's "how do I arrange for this profile" decision here as pure data,
# so it's unit-testable without a live Qt widget. The widget only maps the decision to Qt calls.
@dataclass(frozen=True)
class FlashLayout:
    """How the Firmware view (RIG → Firmware) arranges its top row (port · profile · actions) for a profile."""

    stack_top_row: bool   # True = stack the three cards vertically (compact); else a horizontal row
    collapse_chrome: bool  # dense chrome (compact) — collapse toolbars / trim non-essential status


def flash_layout(profile: LayoutProfile) -> FlashLayout:
    """Decide the Firmware view's top-row arrangement from a :class:`LayoutProfile`. Depends only on the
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


# ── Batch C deciders — the 7 operator/config screens ──────
# Per CC-GUI-DECIDER-CONTRACT-2026-07-28: per-screen frozen dataclasses (NOT one god-type), fields
# drawn from ONE vocabulary — `columns` (primary-grid columns), `stack` (flip the primary axis to
# vertical on a cramped canvas), `collapse_chrome` (dense chrome, == profile.dense_chrome), and
# `hit_edge_pt` (min hit-target, == profile.min_target_pt, surfaced only where a screen uses it).
# All pure + depth-invariant; the widgets apply them (Step 2). Two deliberate divergences: Crack
# stacks at 1024 (not 600), and Nodes' columns are density-driven.


@dataclass(frozen=True)
class OperateLayout:
    """Operate console grid + header."""

    columns: int
    stack: bool
    collapse_chrome: bool
    hit_edge_pt: int


def operate_layout(profile: LayoutProfile) -> OperateLayout:
    """Use profile.columns for the grid. Stack the device and firmware header on compact
    screens and shorten the log in dense mode. Keep grid and arm buttons at the minimum
    hit height.
    """
    return OperateLayout(columns=profile.columns, stack=profile.is_compact,
                         collapse_chrome=profile.dense_chrome, hit_edge_pt=profile.min_target_pt)


@dataclass(frozen=True)
class OperateHomeLayout:
    """Operate Home (WS3): how the 3-zone execution surface sheds chrome on a cramped canvas."""

    stack: bool               # compact -> single-column zones (the tile grids self-reflow too)
    collapse_chrome: bool     # dense chrome
    hit_edge_pt: int          # min hit-target for the strip tiles + STOP
    show_metric_chips: bool   # Zone A: show the devices/targets/captures chips (hidden on compact)
    show_go_deeper_label: bool  # Zone C: show the "Go deeper" header (hidden on compact)


def operate_home_layout(profile: LayoutProfile) -> OperateHomeLayout:
    """On compact screens hide metric chips and the Go deeper label. Keep the state
    line, connection pill and STOP visible. Tiles and STOP retain minimum hit sizes.
    ResponsiveTileGrid handles columns, and size never changes Simple or Pro mode.
    """
    return OperateHomeLayout(
        stack=profile.is_compact,
        collapse_chrome=profile.dense_chrome,
        hit_edge_pt=profile.min_target_pt,
        show_metric_chips=not profile.is_compact,
        show_go_deeper_label=not profile.is_compact,
    )


@dataclass(frozen=True)
class PageScreenLayout:
    """The shared master/detail/actions scaffold every WS4 screen mounts into (F1)."""

    stack: bool           # compact -> stack master/detail/actions vertically (else side-by-side)
    show_actions: bool    # the actions region shows inline; folded on the 'regular' mid width
    collapse_chrome: bool
    hit_edge_pt: int


def page_screen_layout(profile: LayoutProfile) -> PageScreenLayout:
    """Stack master, detail and actions on compact screens. Expanded screens show
    actions inline. Only regular widths hide the actions region and use the frame's
    docked primary action. Leave the user's depth choice alone.
    """
    return PageScreenLayout(
        stack=profile.is_compact,
        show_actions=not (profile.size == "regular"),
        collapse_chrome=profile.dense_chrome,
        hit_edge_pt=profile.min_target_pt,
    )


@dataclass(frozen=True)
class CrackLayout:
    """Crack Lab panel split."""

    stack: bool
    collapse_chrome: bool
    hit_edge_pt: int


def crack_layout(profile: LayoutProfile) -> CrackLayout:
    """Split controls from captures and log only at expanded width (1024 reference
    points). Stack at all smaller sizes, including regular widths above the compact
    breakpoint.
    """
    return CrackLayout(stack=not profile.is_expanded, collapse_chrome=profile.dense_chrome,
                       hit_edge_pt=profile.min_target_pt)


@dataclass(frozen=True)
class SettingsLayout:
    """Settings card grid."""

    columns: int
    collapse_chrome: bool


def settings_layout(profile: LayoutProfile) -> SettingsLayout:
    """Settings: the nine cards flow into a 1/2/3-column grid keyed off `profile.columns`
    (`columns == 1` IS the stack). Dense chrome tightens the card margins + demotes helper text."""
    return SettingsLayout(columns=profile.columns, collapse_chrome=profile.dense_chrome)


@dataclass(frozen=True)
class MacroLayout:
    """Macro editor splitter."""

    stack: bool
    collapse_chrome: bool


def macro_layout(profile: LayoutProfile) -> MacroLayout:
    """Stack the splitter on compact screens. collapse_chrome also wraps the toolbar."""
    return MacroLayout(stack=profile.is_compact, collapse_chrome=profile.dense_chrome)


# Network graph node geometry + truncation caps, per size class. The 'regular' row reproduces the
# frozen `_NODE_W=150 / _NODE_H=46 / label[:22] / sub[:26]` the rebuild replaces.
# (node_w, node_h_base, title_chars, sub_chars); sub_chars always exceeds title_chars.
_NETWORK_GEOM = {
    "compact":  (132, 44, 18, 22),
    "regular":  (150, 46, 22, 26),
    "expanded": (176, 52, 26, 30),
}


@dataclass(frozen=True)
class NetworkLayout:
    """Network graph node geometry (the only decider with screen-specific fields)."""

    columns: int
    stack: bool
    collapse_chrome: bool
    node_w: int
    node_h: int
    title_chars: int
    sub_chars: int


def network_layout(profile: LayoutProfile) -> NetworkLayout:
    """Network graph: node size + truncation scale by size; `node_h` floors the hit-target
    (`max(base, min_target_pt)`); `columns` caps the target fan; the target field drops below the
    device column on compact. The only decider carrying screen-specific fields."""
    node_w, node_h_base, title_chars, sub_chars = _NETWORK_GEOM[profile.size]
    return NetworkLayout(columns=profile.columns, stack=profile.is_compact,
                         collapse_chrome=profile.dense_chrome, node_w=node_w,
                         node_h=max(node_h_base, profile.min_target_pt),
                         title_chars=title_chars, sub_chars=sub_chars)


@dataclass(frozen=True)
class NodesLayout:
    """Nodes action-button row."""

    columns: int
    collapse_chrome: bool
    hit_edge_pt: int


def nodes_layout(profile: LayoutProfile) -> NodesLayout:
    """Fit six buttons across when roomy. Compact layouts use one column for touch or
    two for a pointer.
    """
    columns = 6 if not profile.is_compact else (1 if profile.is_touch else 2)
    return NodesLayout(columns=columns, collapse_chrome=profile.dense_chrome,
                       hit_edge_pt=profile.min_target_pt)


@dataclass(frozen=True)
class WardriveMultiLayout:
    """Multi-Wardrive control rows."""

    stack: bool
    collapse_chrome: bool


def wardrive_multi_layout(profile: LayoutProfile) -> WardriveMultiLayout:
    """Stack Boards and GPS on compact screens to leave space for baud fields. Trim the
    banner and hints in dense mode. Status columns have fixed meanings.
    """
    return WardriveMultiLayout(stack=profile.is_compact, collapse_chrome=profile.dense_chrome)
