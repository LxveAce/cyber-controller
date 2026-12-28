"""Who may reach a board, checked over the imports of every module under src. A port opened with
the port library itself is a write path the device manager never admits, and opening one uses
no private name, so only a test can say no.
"""
from __future__ import annotations

import ast
import builtins
from functools import cache
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"

#: The modules that may import the port library: the serial layer, which opens a board's port;
#: the device manager and device detection, which list ports; and the boot report of a CYD,
#: read on a port the flash path reserved. The lister of USB radios on Windows takes the
#: library's declarations of the system's device calls, to list USB devices, and opens no port.
PORT_LIBRARY = {"core/serial_handler.py", "core/device_manager.py", "core/device_detect.py",
                "core/cyd_detect.py", "core/lora/windows_usb.py"}

#: All that the lister of USB radios may import, read from an object, and use of the built-in
#: names. A call can go through any value, so the names are held and not the calls.
USB_LISTER = SRC / "core/lora/windows_usb.py"
USB_IMPORTS = {"ctypes as ct", "re", "uuid", "collections.abc.Iterator", "ctypes.wintypes"} | {
    "serial.tools.list_ports_windows." + name for name in (
        "DIGCF_PRESENT", "SP_DEVINFO_DATA", "SPDRP_LOCATION_PATHS",
        "SetupDiDestroyDeviceInfoList", "SetupDiEnumDeviceInfo", "SetupDiGetClassDevs",
        "SetupDiGetDeviceInstanceId", "SetupDiGetDeviceRegistryProperty", "setupapi")}
USB_ATTRIBUTES = {
    "SetupDiGetDevicePropertyW", "argtypes", "restype", "cbSize", "value",
    "Structure", "POINTER", "WinError", "byref", "sizeof", "create_unicode_buffer",
    "c_ubyte", "c_void_p", "BOOL", "DWORD", "ULONG", "UUID", "bytes_le",
    "append", "findall", "fullmatch", "partition", "rpartition", "startswith", "upper"}
USB_BUILTINS = {"AttributeError", "ImportError", "OSError", "dict", "int", "len", "list", "map",
                "range", "str", "tuple"}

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
    outside = _importers() - PORT_LIBRARY

    assert not outside, (
        f"{sorted(outside)} import the port library. A port opened there is written to without "
        "DeviceManager.send admitting it. Go through the device manager instead.")


def _beyond_listing_usb(source: str) -> set[str]:
    """What this source imports, reads or names that listing USB devices does not need."""
    nodes = list(ast.walk(ast.parse(source)))
    used, bound = set(), set()
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            module = "." * node.level + f"{node.module or ''}." if isinstance(
                node, ast.ImportFrom) else ""
            for alias in node.names:
                bound.add(alias.asname or alias.name)
                used.add(module + alias.name + (f" as {alias.asname}" if alias.asname else ""))
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler):
            bound.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
    beyond = used - USB_IMPORTS
    beyond |= {node.attr for node in nodes if isinstance(node, ast.Attribute)} - USB_ATTRIBUTES
    # A built-in name that is bound again still reads the built-in one first.
    own = bound - set(dir(builtins))
    beyond |= {node.id for node in nodes if isinstance(node, ast.Name)} - own - USB_BUILTINS
    # The whole library may be used for its one function and not be handed on.
    read = {id(node.value) for node in nodes if isinstance(node, ast.Attribute)}
    beyond |= {node.id for node in nodes if isinstance(node, ast.Name)
               and node.id == "setupapi" and id(node) not in read}
    return beyond


def test_the_usb_lister_can_open_no_port():
    assert not _beyond_listing_usb(USB_LISTER.read_text(encoding="utf-8"))


@pytest.mark.parametrize("added", [
    "from serial import Serial",
    "import serial",
    "from serial.tools.list_ports_windows import serial",
    "from serial.tools.list_ports_windows import comports as SetupDiEnumDeviceInfo",
    "Serial('COM1')",
    "ct.windll.kernel32.CreateFileW('COM1')",
    "get_property = ct.windll.kernel32.CreateFileW",
    "get_property = setupapi.SetupDiOpenDevRegKey",
    "open('COM1', 'wb')",
    "importlib.import_module('serial')",
    "serial_handler.SerialHandler().connect()",
    "tuple(map(open, paths))",
    "for open in (open,): pass",
    "len = open",
    "import os as ct",
    "from os import open as upper",
    "getattr(ct, 'windll')",
    "setupapi['CreateFileW']",
    "other = setupapi",
    "described.__globals__['__builtins__']",
])
def test_the_usb_lister_check_finds_a_way_to_a_port(added):
    assert _beyond_listing_usb(USB_LISTER.read_text(encoding="utf-8") + added + "\n")


def test_the_check_finds_each_way_to_import_it():
    for source in ("import serial", "import serial.tools.list_ports as ports",
                   "from serial import Serial", "from serial.tools import list_ports",
                   "def open_it():\n    import serial\n"):
        assert _names_the_port_library(ast.parse(source)), source
    for source in ("import serialize", "from src.core import serial_handler",
                   "from .serial import Serial", "from serial_tools import x"):
        assert not _names_the_port_library(ast.parse(source)), source
