"""The interface chooser, drawn by Windows itself.

It asks what the Qt chooser asks, under the same title: which of the interfaces to start.
"""

from __future__ import annotations

from typing import Sequence

from src.ui.native import win32_dialog
from src.ui.native.win32_dialog import Button, Radio, Row, Text

TITLE = "Cyber Controller — Select Interface"


def rows(options: Sequence[tuple[str, str, str]]) -> list[Row]:
    """The chooser for *options*, each a key, a name and what it is. The first one is on."""
    choices: list[Row] = [Radio(key, name, on=position == 0, about=about)
                          for position, (key, name, about) in enumerate(options)]
    return [Text("Select your interface", heading=True), *choices,
            Button("launch", "Launch", default=True)]


def select_native(options: Sequence[tuple[str, str, str]]) -> str:
    """Show the chooser and wait for it. Returns the key of the interface that was chosen, or
    ``quit`` when it was closed without Launch."""
    chosen: list[str] = []

    def on_press(dialog, _pressed: str) -> None:
        chosen.append(next(key for key, _name, _about in options if dialog.on(key)))
        dialog.close("launch")

    pressed = win32_dialog.run(TITLE, rows(options), on_press, width=270)
    return chosen[0] if pressed == "launch" and chosen else "quit"
