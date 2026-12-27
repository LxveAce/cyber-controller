"""Keep the host answers used by update selection, including emulated processes."""

import ast
import ctypes
import platform
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import host_platform, self_update


def _windows(monkeypatch, kernel):
    monkeypatch.setattr(host_platform, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: kernel, raising=False)
    monkeypatch.setattr(platform, "uname", lambda: pytest.fail("Windows asked for uname"))


# Native and process codes are IMAGE_FILE_MACHINE values. A native process reports zero.
@pytest.mark.parametrize("native, process, old_machine, update", [
    (0x8664, 0, "AMD64", "windows-x64"),
    (0x8664, 0x014C, "AMD64", "windows-x64"),
    (0xAA64, 0, "ARM64", None),
    (0xAA64, 0x014C, "ARM64", None),
    (0xAA64, 0x8664, "ARM64", None),
    (0x014C, 0, "x86", None),
    (0x01C4, 0, "ARM", None),
    (0xFFFF, 0x8664, "unknown", None),
])
def test_windows_uses_the_native_machine(monkeypatch, native, process, old_machine, update):
    def query(handle, emulated, host):
        assert handle == -1
        ctypes.cast(emulated, ctypes.POINTER(ctypes.c_ushort))[0] = process
        ctypes.cast(host, ctypes.POINTER(ctypes.c_ushort))[0] = native
        return 1

    _windows(monkeypatch, SimpleNamespace(IsWow64Process2=Mock(side_effect=query)))
    assert (host_platform.system(), host_platform.machine()) == ("Windows", old_machine)
    if update:
        assert self_update.platform_key() == update
    else:
        with pytest.raises(self_update.SelfUpdateError):
            self_update.platform_key()


@pytest.mark.parametrize("architecture, expected", [(0, "x86"), (9, "AMD64"), (12, "ARM64"),
                                                     (65535, "unknown")])
def test_older_windows_uses_native_system_info(monkeypatch, architecture, expected):
    def fill(info):
        ctypes.cast(info, ctypes.POINTER(ctypes.c_ushort))[0] = architecture

    _windows(monkeypatch, SimpleNamespace(GetNativeSystemInfo=Mock(side_effect=fill)))
    assert host_platform.machine() == expected


def test_unavailable_architecture_refuses_the_update(monkeypatch):
    _windows(monkeypatch, SimpleNamespace(IsWow64Process2=Mock(return_value=0)))
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", OSError, raising=False)
    with pytest.raises(self_update.SelfUpdateError, match="Windows/unknown"):
        self_update.platform_key()


@pytest.mark.parametrize("name, system, machine", [
    ("linux", "Linux", "x86_64"), ("linux", "Linux", "aarch64"),
    ("linux", "Linux", "armv7l"), ("darwin", "Darwin", "arm64"),
    ("darwin", "Darwin", "x86_64"), ("freebsd14", "FreeBSD", "amd64"),
])
def test_other_systems_keep_the_python_answers(monkeypatch, name, system, machine):
    monkeypatch.setattr(host_platform, "sys", SimpleNamespace(platform=name))
    monkeypatch.setattr(host_platform, "platform", SimpleNamespace(
        system=lambda: system, machine=lambda: machine, platform=lambda: "original"))
    assert (host_platform.system(), host_platform.machine()) == (system, machine)
    assert host_platform.description() == "original"


@pytest.mark.parametrize("product, build, release", [
    (1, 19045, "10"), (1, 22000, "11"), (1, 26300, "11"),
    (2, 17763, "2019Server"), (3, 20348, "2022Server"), (3, 26100, "2025Server"),
])
def test_windows_report_keeps_the_os_build(monkeypatch, product, build, release):
    version = SimpleNamespace(major=10, minor=0, build=build, platform_version=(10, 0, 19041),
                              product_type=product, service_pack_major=0, service_pack_minor=0)
    monkeypatch.setattr(host_platform, "sys", SimpleNamespace(platform="win32",
                                                             getwindowsversion=lambda: version))
    assert host_platform.description() == f"Windows-{release}-10.0.{build}-SP0"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API")
def test_native_windows_queries_need_neither_wmi_nor_a_command(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Windows name lookup tried WMI, uname or a process")

    monkeypatch.setattr(platform, "_wmi_query", forbidden, raising=False)
    monkeypatch.setattr(platform, "uname", forbidden)
    monkeypatch.setattr(subprocess.Popen, "__init__", forbidden)
    assert host_platform.system() == "Windows"
    assert host_platform.machine()
    assert host_platform.description().startswith("Windows-")


LOOKUPS = {"system", "machine", "node", "uname", "release", "version", "platform"}


def _lookups(tree):
    aliases = {item.asname or item.name for node in ast.walk(tree) if isinstance(node, ast.Import)
               for item in node.names if item.name == "platform"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "platform":
            for item in node.names:
                if item.name in LOOKUPS or item.name == "*":
                    yield node.lineno, item.name
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in aliases and node.attr in LOOKUPS):
            yield node.lineno, node.attr


def test_only_the_host_module_and_linux_driver_hint_ask_python_for_the_platform():
    root = Path(__file__).resolve().parents[1] / "src"
    found = []
    for path in root.rglob("*.py"):
        relative = path.relative_to(root).as_posix()
        if relative == "core/host_platform.py":
            continue
        source = path.read_text(encoding="utf-8-sig")
        if "platform" in source:
            tree = ast.parse(source)
            for line, name in _lookups(tree):
                owner = next((node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                              and node.lineno <= line <= node.end_lineno), None)
                found.append((relative, owner, name))
    assert found == [("core/hostradio/wifi_inventory.py", "_usb_diagnosis", "release")]


@pytest.mark.parametrize("name", sorted(LOOKUPS))
def test_platform_check_follows_import_aliases(name):
    assert list(_lookups(ast.parse(f"import platform as p\np.{name}()"))) == [(2, name)]
    assert list(_lookups(ast.parse(f"from platform import {name} as f"))) == [(1, name)]
