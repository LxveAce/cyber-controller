"""Tint the LxveLabs/CC SVG icons from assets/icons at load time. PyQt5's QIcon(path)
ignores currentColor, so substitute the accent in the SVG before rendering with
QSvgRenderer. One icon set serves all themes.

Wiring kit + tab→icon map: ``command-center/projects/cc-app/CC-ICON-WIRING-2026-07-08.md`` (prepared by mmrla).
"""
from __future__ import annotations

from PyQt5.QtCore import QByteArray, Qt
from PyQt5.QtGui import QIcon, QPainter, QPixmap
from PyQt5.QtSvg import QSvgRenderer

from src.core.resources import resource_path
from src.ui.qt.theme.colors import ACCENT

# The icons are monochrome + currentColor-driven, so re-tinting for a different theme is a one-arg change
# at the call site; the default tint is the brand ACCENT from colors.py above.

# Tab / surface label -> icon basename (from the wiring kit's 1:1 map). Used both for direct wiring and for the
# detached-tab restore path, so a tab keeps its icon after being popped out and back in.
TAB_ICONS = {
    "RIG": "connect",
    "HUNT": "analyze",
    "OPERATE": "operate",
    "CRACK": "crack-lab",
    "MAP": "survey",
    "Home": "operate",             # the OPERATE launcher sub-view
    "Mesh": "cross-comm",
    "Wi-Fi": "network",            # HUNT Wi-Fi analyzer sub-view
    "BLE": "ble",                  # HUNT BLE analyzer sub-view
    "Connect": "connect",
    "Operate": "operate",
    "Network": "network",
    # WS-6 renamed the "Network" surface to "Analyze" and added a "Survey" surface + a "Console" sub-tab; the
    # BLE Analyzer sub-tab has always had a "ble" asset. These four labels were unmapped, so those tabs rendered
    # without an icon (owner-reported "some tabs dont have symbols"). Survey/Analyze/Console are their own glyphs.
    "Analyze": "analyze",
    "Survey": "survey",
    "Console": "console",
    "Control": "console",          # QA-1 Option B renamed "Console" -> "Control" (same glyph)
    "BLE Analyzer": "ble",
    "Settings": "settings",
    "Devices": "devices",
    "Device View": "device-view",
    "Firmware": "firmware",
    "Flash": "flash",
    "Software OS": "software-os",
    "Nodes": "nodes",
    "Cross-Comm": "cross-comm",
    "Broadcast": "broadcast",
    "All Devices": "broadcast",    # QA-1 Option B renamed "Broadcast" -> "All Devices" (same glyph)
    "Health": "health",
    "Macros": "macros",
    "Targets": "targets",
    "Wardrive": "wardrive",
    "Multi-Wardrive": "multi-wardrive",
    "Flock Map": "flock-map",
    "Crack Lab": "crack-lab",
    "Graph": "graph",
    "Remote": "remote",
}


def tab_icon(name: str, color: str = ACCENT, px: int = 20) -> QIcon:
    """Tint assets/icons/<name>.svg with color. Return an empty QIcon for missing or
    unreadable files so the tab can fall back to text.
    """
    try:
        path = resource_path("assets", "icons", f"{name}.svg")
        svg = path.read_text(encoding="utf-8").replace("currentColor", color)
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        if not renderer.isValid():
            return QIcon()
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        renderer.render(painter)
        painter.end()
        return QIcon(pm)
    except Exception:  # noqa: BLE001 — a bad/missing icon must never break tab construction
        return QIcon()


def label_icon(label: str, color: str = ACCENT, px: int = 20) -> QIcon:
    """Icon for a tab *label* via :data:`TAB_ICONS` (empty QIcon for an unmapped label). Lets the dynamic
    detached-tab restore path re-attach the right icon by label."""
    name = TAB_ICONS.get(label)
    return tab_icon(name, color, px) if name else QIcon()
