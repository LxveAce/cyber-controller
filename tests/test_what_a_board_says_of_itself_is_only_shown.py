"""What a board says of itself over serial is shown, and nothing the app writes is chosen by it.

A board's status line and info block say its firmware version, board, chip, display, radios,
operations and heap, and whether its build can transmit attacks. A name another device chose can
write such a line (lxveos_cli.c:473-474). So the app reads those fields only to show them: the
selected device's card and detail line, and the arm view's ``can_transmit``. A flash, a backup
and a restore read the chip with esptool, and the commands come from the firmware's own table.

The test reads the app's source for every reader of the fields the Device keeps, so that a new
one is looked at here, and is told whether a forged value could make the app offer or do
something.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Every file of the app that reads what a board said of itself, and what it does by it.
READERS = {
    # Keeps them (apply_device_info) and gives them to the page (to_dict).
    "src/models/device.py",
    # can_transmit in the arm view, from telemetry["tx"]: shown, and asked of nothing.
    "src/core/arm_gate.py",
    # The selected device's capability chips and detail line.
    "src/ui/web/app.py",
    # Hands reported text to the redactor to take it out of a report.
    # It makes no decision about the board.
    "src/ui/web/diagnostics_api.py",
    "src/ui/web/static/reform.js",
    # The Qt windows' chips, detail line and lamp, which are being retired.
    "src/ui/qt/device_dashboard.py",
    "src/ui/qt/device_tab.py",
    "src/ui/qt/operate_tab.py",
}

FIELDS = {"telemetry", "runtime_capabilities"}
_PAGE_READS = re.compile(r"\.(?:telemetry|runtime_capabilities)\b")


def _reads(path: Path) -> bool:
    """Whether *path* reads one of ``FIELDS``: by name or by a string that names it in Python,
    as a property in the page's script. Words in a comment or a docstring read nothing."""
    text = path.read_text(encoding="utf-8")
    if path.suffix != ".py":
        return _PAGE_READS.search(text) is not None
    return any(
        (isinstance(node, ast.Attribute) and node.attr in FIELDS)
        or (isinstance(node, ast.Constant) and node.value in FIELDS)
        for node in ast.walk(ast.parse(text)))


def _readers() -> set[str]:
    return {path.relative_to(ROOT).as_posix() for path in sorted((ROOT / "src").rglob("*"))
            if path.suffix in (".py", ".js", ".html") and path.is_file() and _reads(path)}


def test_only_the_card_and_the_arm_view_read_what_a_board_says_of_itself():
    assert _readers() == READERS


def test_no_flash_backup_restore_or_send_path_reads_it():
    writers = {"flash_core.py", "flash_engine.py", "backup.py", "batch.py", "broadcast.py",
               "cross_comm.py", "cross_comm_hub.py", "device_manager.py", "handshake.py"}
    assert writers <= {path.name for path in (ROOT / "src" / "core").glob("*.py")}
    assert not {name for name in _readers() if name.rsplit("/", 1)[-1] in writers}
