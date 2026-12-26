"""A nearby device can put a status line in its name (lxveos_cli.c:473-474). Treat reported
capabilities as display text only. The app reads the chip through esptool and gets commands
from the firmware table. Review every new reader of these fields for decisions a forged value
could affect. List new readers in tests/rows/what_a_board_says_of_itself_is_only_shown/*.json
with table READERS, file and why."""
from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path

from tests.rows_loader import Rows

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
    "src/ui/web/static/views/device-dash.js",
    # The workspace shows reported capabilities and telemetry as text in device details.
    "src/ui/web/workspace/pages/devices/inventory.js",
    # Qt device details and lamp.
    "src/ui/qt/device_dashboard.py",
    "src/ui/qt/device_tab.py",
    "src/ui/qt/operate_tab.py",
}

READERS.update(Rows(__file__, READERS="file why").additions("READERS", READERS, "file"))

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


@cache
def _readers() -> frozenset[str]:
    return frozenset(path.relative_to(ROOT).as_posix()
                     for path in sorted((ROOT / "src").rglob("*"))
                     if path.suffix in (".py", ".js", ".html") and path.is_file() and _reads(path))


def test_only_listed_readers_use_what_a_board_says_of_itself():
    assert _readers() == READERS


def test_no_flash_backup_restore_or_send_path_reads_it():
    writers = {"flash_core.py", "flash_engine.py", "backup.py", "batch.py", "broadcast.py",
               "cross_comm.py", "cross_comm_hub.py", "device_manager.py", "handshake.py"}
    assert writers <= {path.name for path in (ROOT / "src" / "core").glob("*.py")}
    assert not {name for name in _readers() if name.rsplit("/", 1)[-1] in writers}
