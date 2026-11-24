"""GhostESP is claimed only by a line that begins with its own words.

The board's answer to `help` holds the line `Ghost ESP Command Categories:` (GhostESP v2.2.2,
main/core/commands/cmd_help.c:893). A board that scans while it is asked prints the names of
networks and devices nearby (ap_scan.c:147-151, callbacks.c:4268), and a name can be any word.
"""

from __future__ import annotations

import pytest

from src.core.handshake import detect_firmware
from src.protocols.ghost_esp import GhostESPProtocol


@pytest.mark.parametrize("line", [
    "Ghost ESP Command Categories:",
    "GhostESP v1.0.0",
    "[Ghost] ready",
    "Ghost ESP",
    "   Ghost ESP Command Categories:",
])
def test_a_line_that_begins_with_its_words_claims_ghostesp(line: str) -> None:
    assert GhostESPProtocol().identify(line)


@pytest.mark.parametrize("line", [
    "  [3] SSID: GhostESP,",
    "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for [Ghost]",
    "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for Ghost ESP",
    "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for ghost_esp",
    "ghost_esp",
    "Associated AP: GhostESP,",
])
def test_a_name_in_a_row_claims_nothing(line: str) -> None:
    assert not GhostESPProtocol().identify(line)


def test_names_in_a_scan_do_not_make_the_board_a_ghostesp() -> None:
    lines = ["[0] SSID: GhostESP,", "     BSSID: AA:BB:CC:DD:EE:FF,",
             "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for [Ghost]"]
    assert detect_firmware(lines) != "ghost-esp"
