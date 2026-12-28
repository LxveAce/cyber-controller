"""Who may reach a board, checked over the imports of every module under src. A port opened with
the port library itself is a write path the device manager never admits, and opening one uses
no private name, so only a test can say no.
"""
from __future__ import annotations

import ast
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

#: All that the lister of USB radios may take from the library, and all that it may call. A name
#: that can open a port is in neither.
USB_LISTER = SRC / "core/lora/windows_usb.py"
USB_DECLARATIONS = {
    "DIGCF_PRESENT", "GUID", "HDEVINFO", "PSP_DEVINFO_DATA", "SP_DEVINFO_DATA",
    "SPDRP_LOCATION_PATHS", "SetupDiDestroyDeviceInfoList", "SetupDiEnumDeviceInfo",
    "SetupDiGetClassDevs", "SetupDiGetDeviceInstanceId", "SetupDiGetDeviceRegistryProperty",
    "setupapi"}
USB_CALLS = {
    "SetupDiDestroyDeviceInfoList", "SetupDiEnumDeviceInfo", "SetupDiGetClassDevs",
    "SetupDiGetDeviceInstanceId", "SetupDiGetDeviceRegistryProperty", "get_property",
    "GUID", "SP_DEVINFO_DATA", "PropertyKey", "OSError", "WinError", "POINTER", "BYTE * 8",
    "ULONG", "byref", "c_void_p", "create_unicode_buffer", "sizeof",
    "_chain", "_present", "_serial", "append", "findall", "fullmatch", "len", "map",
    "partition", "range", "rpartition", "startswith", "tuple", "upper"}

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
    """What this source takes from the port library, or calls, that listing USB devices does not."""
    beyond = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "serial.tools.list_ports_windows":
            beyond |= {f"import {alias.name} as {alias.asname}" for alias in node.names
                       if alias.name not in USB_DECLARATIONS or alias.asname}
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and _names_the_port_library(node):
            beyond.add(ast.unparse(node))
        elif isinstance(node, ast.Call):
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else ast.unparse(func).rpartition(".")[2])
            if name not in USB_CALLS:
                beyond.add(f"{name}()")
        elif (isinstance(node, ast.Attribute) and ast.unparse(node.value) == "setupapi"
              and node.attr != "SetupDiGetDevicePropertyW"):
            beyond.add(f"setupapi.{node.attr}")
        # A call listed by name holds only while that name is bound to nothing else.
        elif isinstance(node, ast.Assign) and any(
                ast.unparse(target) in USB_CALLS for target in node.targets) and (
                ast.unparse(node) != "get_property = setupapi.SetupDiGetDevicePropertyW"):
            beyond.add(ast.unparse(node))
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
