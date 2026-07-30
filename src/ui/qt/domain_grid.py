"""Operate Home uses ResponsiveTileGrid to lay out a fixed set of Biscuit domain cards
by width. Each selection emits domain_selected(key). The host opens the corresponding
detail screen.
"""
from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from src.ui.qt.biscuit import OperationCard
from src.ui.qt.widgets.responsive_grid import ResponsiveTileGrid

_DOMAINS: tuple[tuple[str, str, str, str], ...] = (
    ("wifi", "\U0001F4F6", "Wi-Fi", "Scan, capture, and analyze 802.11 networks"),
    ("ble", "\U0001F4F1", "BLE", "Bluetooth LE scan, GATT, and tracker detection"),
    ("subghz", "\U0001F4E1", "RF / Sub-GHz", "Sub-GHz capture and OOK/FSK decode"),
    ("gps", "\U0001F6F0", "GPS Wardrive", "GPS-tagged wardriving to WiGLE CSV"),
    ("tools", "\U0001F9F0", "Tools", "Crack Lab, OSINT, and utilities"),
    ("settings", "⚙", "Settings", "Device, interface, and accessibility"),
)

# These domains have no screen yet. Leave their tiles disabled.
_ROADMAP: dict[str, str] = {"gps": "P4 · opens in MAP", "subghz": "P4 · opens in MAP"}


class DomainGrid(QWidget):
    """The OPERATE HOME domain tile grid. ``domain_selected(key)`` fires when a tile is chosen."""

    domain_selected = pyqtSignal(str)

    def __init__(self, parent: "Optional[QWidget]" = None) -> None:
        super().__init__(parent)
        self._cards: dict[str, OperationCard] = {}
        tiles: list[QWidget] = []
        for key, icon, title, desc in _DOMAINS:
            roadmap = _ROADMAP.get(key)
            card = OperationCard(icon, title, roadmap or desc)
            if roadmap:
                # Disabled tiles cannot emit domain_selected.
                card.setEnabled(False)
            else:
                # Bind the key per-iteration; activating the card announces which domain was chosen.
                card.activated.connect(lambda _=False, k=key: self.domain_selected.emit(k))
            self._cards[key] = card
            tiles.append(card)
        self._grid = ResponsiveTileGrid(tiles)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._grid)

    def domain_keys(self) -> list[str]:
        """The domain keys, in display order."""
        return [d[0] for d in _DOMAINS]

    def roadmap_keys(self) -> list[str]:
        """Disabled domains shown in grey."""
        return list(_ROADMAP)

    @property
    def grid(self) -> ResponsiveTileGrid:
        return self._grid
