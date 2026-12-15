"""Each choice on the components page must control the files the app can actually load."""
from __future__ import annotations

import json
import sys
import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from PyInstaller.archive.writers import CArchiveWriter, ZlibArchiveWriter

from src.core.field.files import atomic_write

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_installer as builder  # noqa: E402
import check_installer as checker  # noqa: E402


def write_tool_pack(inner, name="aircrack-ng-1.7-win", tool="aircrack-ng", version="1.7"):
    folder = inner / builder.TOOL_PACKS
    described = {"name": name, "tool": tool, "version": version, "platform": "windows"}
    atomic_write(folder / f"{name}.manifest.json", json.dumps(described).encode())
    atomic_write(folder / f"{name}.pack", b"pack")
    return folder


def test_windows_pins_include_the_radio_extra_and_windows_bindings():
    pins = {}
    for line in (ROOT / "requirements-build-windows.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, version = line.split("==")
            pins[canonicalize_name(name)] = version
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    for req in map(Requirement, project["optional-dependencies"]["radio"]):
        assert pins[canonicalize_name(req.name)] in req.specifier
    for pattern in builder.RADIO_FILES:
        if pattern.startswith("winrt/_winrt_"):
            name = pattern.split("_winrt_")[1].split(".")[0]
            assert pins[canonicalize_name("winrt-" + name)] == pins["winrt-runtime"]


def test_freezer_copies_packages_as_data_without_importing_them(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "distribution", lambda name: SimpleNamespace(
        locate_file=(tmp_path / name).joinpath))
    options = builder.radio_options()
    for package, project in (("bleak", "bleak"), ("winrt", "winrt-runtime"), ("usb", "pyusb")):
        i = options.index(package)
        assert options[i - 1:i + 3] == [
            "--exclude-module", package, "--add-data", f"{tmp_path / project / package};{package}"]


def test_a_folder_build_without_a_radio_library_says_which(monkeypatch):
    def absent(name):
        if name == "pyusb":
            raise PackageNotFoundError(name)
        return SimpleNamespace(locate_file=Path)

    monkeypatch.setattr(builder, "distribution", absent)
    with pytest.raises(RuntimeError, match="ships pyusb and it is not installed"):
        builder.radio_options()


def test_full_install_is_first_and_does_not_inherit_a_previous_selection():
    script = builder.SCRIPT.read_text(encoding="utf-8")
    assert "UsePreviousSetupType=no" in script
    assert script.split("[Types]")[1].strip().startswith('Name: "full"')
    assert 'Name: "custom"' in script and "Flags: iscustom" in script
    assert "tested together" in script and "offline" in script and "nothing to download" in script
    rows = script.split("[Components]")[1].split("[Tasks]")[0].strip().splitlines()
    assert [row.split('"')[1] for row in rows] == ["core", "bluetooth", "usb", "tools"]
    assert all("Types: full" in row for row in rows)
    assert [row.split('"')[1] for row in rows if "fixed" in row] == ["core"]


def test_each_optional_tree_is_copied_only_by_its_component():
    script = builder.SCRIPT.read_text(encoding="utf-8")
    rows = [line for line in script.splitlines() if line.startswith("Source:")]
    core, = [row for row in rows if "Components: core" in row]
    excluded = core.split('Excludes: "')[1].split('"')[0].split(",")
    for folder, component in (("bleak", "bluetooth"), ("winrt", "bluetooth"), ("usb", "usb"),
                              (builder.TOOL_PACKS.replace("/", "\\"), "tools")):
        tree = rf"\_internal\{folder}"
        assert tree in excluded
        row, = [line for line in rows if rf'{tree}\*"' in line]
        assert f'DestDir: "{{app}}{tree}"' in row
        assert f"Components: {component};" in row and "recursesubdirs" in row
    assert all("Components:" in row for row in rows)


@pytest.mark.parametrize("missing", ["bleak/__init__.py", "winrt/_winrt.*.pyd", "usb/core.py"])
def test_incomplete_radio_support_fails_compilation_and_silent_check(tmp_path, monkeypatch, missing):
    bundle = tmp_path / "dist" / "CyberController"
    for name in builder.RADIO_FILES:
        if name != missing:
            atomic_write(bundle / "_internal" / name.replace("*", "cp312-win_amd64"), b"module")
    identity = checker.installer_receipt.production_identity("1.0")
    monkeypatch.setattr(builder.subprocess, "run", lambda *a, **k: pytest.fail("compiled"))
    with pytest.raises(ValueError, match="missing separate radio files") as error:
        builder.build(Path("ISCC.exe"), identity, tmp_path / "installer" / builder.SCRIPT.name)
    assert missing in str(error.value)
    check = checker.Check(tmp_path / "setup.exe", bundle, identity, logs=tmp_path)
    assert f"silent install missing _internal/{missing}" in check._files_in_place()


@pytest.mark.parametrize("module", ["usb.core", "pyi_rth_usb", "bleak", "winrt.runtime", "usb_helpers"])
def test_embedded_radio_modules_cannot_bypass_the_choice(tmp_path, module):
    for pattern in builder.RADIO_FILES:
        atomic_write(tmp_path / "_internal" / pattern.replace("*", "cp312-win_amd64"), b"module")
    pyz = tmp_path / "PYZ.pyz"
    ZlibArchiveWriter(str(pyz), [(module, "module.py", "PYMODULE")],
                      {module: compile("pass", "module.py", "exec")})
    CArchiveWriter(str(tmp_path / checker.EXE), [(pyz.name, str(pyz), False, "z")], "python312.dll")
    if module == "usb_helpers":
        builder.check_radio_layout(tmp_path)
    else:
        with pytest.raises(ValueError, match="embedded"):
            builder.check_radio_layout(tmp_path)


def test_the_tools_part_is_named_from_the_manifests_the_folder_build_holds(tmp_path):
    inner = tmp_path / "_internal"
    write_tool_pack(inner)
    write_tool_pack(inner, "hcxtools-6.3.5-win", "hcxtools", "6.3.5")

    assert builder.tools_part(tmp_path) == "aircrack-ng 1.7, hcxtools 6.3.5"
    script = builder.SCRIPT.read_text(encoding="utf-8")
    row, = [line for line in script.splitlines() if line.startswith('Name: "tools"')]
    assert 'Description: "{#MyToolsPart}"' in row
    assert '#define MyToolsPart "Wi-Fi audit tools (" + MyToolPacks + ")"' in script
    # The script names no tool of its own: the manifest can change the tool and its version.
    assert "aircrack" not in script.lower()


def test_the_compiler_is_given_the_tools_the_folder_build_holds(tmp_path, monkeypatch):
    write_tool_pack(tmp_path / "dist" / "CyberController" / "_internal")
    monkeypatch.setattr(builder, "check_radio_layout", lambda bundle: None)
    seen = []
    monkeypatch.setattr(builder.subprocess, "run", lambda command, **kwargs: seen.extend(command))

    with pytest.raises(ValueError, match="ISCC did not produce"):
        builder.build(Path("ISCC.exe"), checker.installer_receipt.production_identity("1.0"),
                      tmp_path / "installer" / builder.SCRIPT.name)
    assert "/DMyToolPacks=aircrack-ng 1.7" in seen


@pytest.mark.parametrize("damage, missing", [
    ("no manifest", "src/config/tools/*.manifest.json"),
    ("no pack", "src/config/tools/aircrack-ng-1.7-win.pack"),
    ("empty pack", "src/config/tools/aircrack-ng-1.7-win.pack"),
    ("unreadable manifest", "src/config/tools/aircrack-ng-1.7-win.manifest.json (unreadable)"),
])
def test_incomplete_tool_packs_fail_compilation_and_silent_check(tmp_path, monkeypatch, damage,
                                                                 missing):
    bundle = tmp_path / "dist" / "CyberController"
    for name in builder.RADIO_FILES:
        atomic_write(bundle / "_internal" / name.replace("*", "cp312-win_amd64"), b"module")
    folder = write_tool_pack(bundle / "_internal")
    if damage == "no manifest":
        (folder / "aircrack-ng-1.7-win.manifest.json").unlink()
    elif damage == "no pack":
        (folder / "aircrack-ng-1.7-win.pack").unlink()
    elif damage == "empty pack":
        (folder / "aircrack-ng-1.7-win.pack").write_bytes(b"")
    else:
        (folder / "aircrack-ng-1.7-win.manifest.json").write_text("{", encoding="utf-8")
    identity = checker.installer_receipt.production_identity("1.0")
    monkeypatch.setattr(builder, "check_radio_layout", lambda bundle: None)
    monkeypatch.setattr(builder.subprocess, "run", lambda *a, **k: pytest.fail("compiled"))

    with pytest.raises(ValueError, match="missing tool pack files") as error:
        builder.build(Path("ISCC.exe"), identity, tmp_path / "installer" / builder.SCRIPT.name)
    assert missing in str(error.value)
    check = checker.Check(tmp_path / "setup.exe", bundle, identity, logs=tmp_path)
    assert f"silent install missing _internal/{missing}" in check._files_in_place()


@pytest.mark.parametrize("tool, version", [
    ('aircrack-ng"; Flags: fixed', "1.7"), ("{app}", "1.7"), ("aircrack-ng", "1.7\nName: x"),
    ("aircrack-ng", ""), ("", "1.7")])
def test_a_manifest_cannot_write_into_the_installer_script(tmp_path, tool, version):
    write_tool_pack(tmp_path / "_internal", tool=tool, version=version)

    with pytest.raises(ValueError, match="Setup cannot show"):
        builder.tools_part(tmp_path)


def test_the_app_names_each_part_left_out_as_the_components_page_does(tmp_path, monkeypatch):
    from src.core import self_update, tool_bundle
    from src.core.hostradio import ble_host
    from src.core.lora import session

    script = builder.SCRIPT.read_text(encoding="utf-8")
    rows = script.split("[Components]")[1].split("[Tasks]")[0].strip().splitlines()
    named = {row.split('"')[1]: row.split('Description: "')[1].split('"')[0] for row in rows}
    monkeypatch.setattr(self_update, "installed_kind", lambda: "onedir")
    monkeypatch.setattr(session, "find_spec", lambda name: None)
    monkeypatch.setattr(tool_bundle, "packs_dir", lambda: str(tmp_path / "absent"))
    with monkeypatch.context() as on_windows:
        on_windows.setattr(sys, "platform", "win32")
        said = {"bluetooth": ble_host._no_bleak(), "usb": session._no_usb(),
                "tools": [tool_bundle.left_out(tool) for tool in tool_bundle.SETUP_TOOLS]}

    assert named["bluetooth"].startswith("Bluetooth LE (")
    assert said["bluetooth"].endswith("Run Setup again and tick Bluetooth LE.")
    assert named["usb"].startswith("USB radio support (")
    assert said["usb"].endswith("Run Setup again and tick USB radio support.")
    assert named["tools"] == "{#MyToolsPart}" and tool_bundle.SETUP_PART == "Wi-Fi audit tools"
    assert script.count(f'#define MyToolsPart "{tool_bundle.SETUP_PART}') == 2
    assert said["tools"] and all(text.endswith(f"Run Setup again and tick {tool_bundle.SETUP_PART}.")
                                 for text in said["tools"])
