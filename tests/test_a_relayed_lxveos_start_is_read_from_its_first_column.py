"""A start of an LxveOS attack behind an LxveNode is read only from the first column of its line,
as it is from that board connected directly. LxveOS prints a network's name two blanks into its
scan row (lxveos_cli.c:470-478 of 3b1c401) and its own start lines from the first column. The
base writes the far board's bytes as they came and a line end after them (lxvenode_main.c:84-85
of 5e38ac0), and the app's reader hands each line over with its blanks, so a name first in a
relayed scan row starts nothing and the board's own start line does, bare or in an rx frame."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from tests.test_bytes_are_heard import _read
from tests.test_lxvenode_lines_a_name_writes import rx
from tests.test_lxveos_a_start_from_its_line_start import STARTS, _scan
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401


def relayed(monkeypatch, printed: bytes, framing: str) -> list[str]:
    """The lines the app's reader makes of what the base writes for the far board's *printed*,
    passed on as it came or in one rx frame."""
    if framing == "rx":
        printed = rx(printed.decode()).encode() + b"\n"
    _conn, lines = _read(monkeypatch, [printed + b"\n"])
    return lines


@pytest.mark.parametrize("framing", ["bare", "rx"])
@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_behind_a_node_a_name_first_in_a_scan_row_starts_nothing_and_a_start_line_does(
        monkeypatch, ws, line, opening, thing, framing):  # noqa: F811
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    for read in relayed(monkeypatch, _scan(opening + "x", line), framing):
        conn.emit(read)
    assert node.seen_running == ()
    for read in relayed(monkeypatch, (line + "\r\n").encode(), framing):
        conn.emit(read)
    assert node.seen_running == (thing,)
