"""The palette and menu must use the same single GPS command as the bundled macro. A space makes
GhostESP interpret the first word as an unknown command.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.core.device_menus import ghostesp_menu
from src.protocols.ghost_esp import GhostESPProtocol

_MACRO = Path(__file__).resolve().parents[1] / "src" / "core" / "default_macros" / "cc_ghostesp_wardrive_gps.json"


def _macro_gps_token() -> str:
    steps = json.loads(_MACRO.read_text(encoding="utf-8"))["steps"]
    gps = [s["command"] for s in steps if "gps" in s["command"].lower()]
    assert gps, f"macro {_MACRO.name} no longer has a gps step: {steps}"
    return gps[0]


def test_ghostesp_palette_gps_command_is_single_token():
    names = {c.name for c in GhostESPProtocol().get_commands()}
    assert "gpsinfo" in names, f"palette missing 'gpsinfo': {sorted(names)}"
    assert "gps info" not in names, "palette still sends the broken two-token 'gps info'"


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.children)


def test_ghostesp_menu_gps_info_is_single_token():
    gps = [n for n in _walk(ghostesp_menu()) if n.label == "GPS Info"]
    assert gps, "GhostESP menu has no 'GPS Info' node"
    assert gps[0].command == "gpsinfo", f"menu 'GPS Info' still sends {gps[0].command!r}"


def test_both_surfaces_match_the_shipped_macro_token():
    token = _macro_gps_token()
    assert token == "gpsinfo"
    palette = {c.name for c in GhostESPProtocol().get_commands()}
    menu = {n.command for n in _walk(ghostesp_menu()) if n.label == "GPS Info"}
    assert token in palette
    assert menu == {token}
