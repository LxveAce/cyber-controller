"""Who may reach a board, checked over the imports of every module under src. A port opened with
the port library itself is a write path the device manager never admits, and opening one uses
no private name, so only a test can say no.
"""
from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

from tests import test_serial_writer_inventory as inventory

SRC = Path(__file__).resolve().parents[1] / "src"

#: The modules that may import the port library: the serial layer, which opens a board's port;
#: the device manager and device detection, which list ports; and the boot report of a CYD,
#: read on a port the flash path reserved.
PORT_LIBRARY = {"core/serial_handler.py", "core/device_manager.py", "core/device_detect.py",
                "core/cyd_detect.py"}

#: Modules of the Qt tab window that read a port with the library themselves. No launch path
#: imports that window, so they stay allowed only while nothing can run them.
UNREACHED_QT = {"ui/qt/flock_heatmap_tab.py", "ui/qt/wardrive_tab.py"}


def _names_the_port_library(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module or ""]
        else:
            continue
        if any(name == "serial" or name.startswith("serial.") for name in names):
            return True
    return False


@cache
def _importers() -> frozenset[str]:
    return frozenset(path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py")
                     if _names_the_port_library(ast.parse(path.read_text(encoding="utf-8"))))


def test_only_the_named_modules_import_the_port_library():
    outside = _importers() - PORT_LIBRARY - UNREACHED_QT

    assert not outside, (
        f"{sorted(outside)} import the port library. A port opened there is written to without "
        "DeviceManager.send admitting it. Go through the device manager instead.")


def test_no_launch_path_reaches_a_qt_module_that_imports_it():
    modules, graph = inventory._imports()
    roots = [name for name in modules if not name.startswith("src.ui.qt")]
    reached = {modules[name].relative_to(SRC).as_posix()
               for name in inventory._reached_from(graph, roots)}

    assert not reached & UNREACHED_QT & _importers()


def test_the_check_finds_each_way_to_import_it():
    for source in ("import serial", "import serial.tools.list_ports as ports",
                   "from serial import Serial", "from serial.tools import list_ports",
                   "def open_it():\n    import serial\n"):
        assert _names_the_port_library(ast.parse(source)), source
    for source in ("import serialize", "from src.core import serial_handler",
                   "from .serial import Serial", "from serial_tools import x"):
        assert not _names_the_port_library(ast.parse(source)), source
