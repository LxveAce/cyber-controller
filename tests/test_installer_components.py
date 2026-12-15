"""Radio choices must control the files Python can actually import."""
from __future__ import annotations

import sys
import tomllib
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


def test_full_install_is_first_and_does_not_inherit_a_previous_selection():
    script = builder.SCRIPT.read_text(encoding="utf-8")
    assert "UsePreviousSetupType=no" in script
    assert script.split("[Types]")[1].strip().startswith('Name: "full"')
    assert 'Name: "custom"' in script and "Flags: iscustom" in script
    assert "tested together" in script and "offline" in script and "nothing to download" in script
    rows = script.split("[Components]")[1].split("[Tasks]")[0].strip().splitlines()
    assert all("Types: full" in row for row in rows)
    assert [row.split('"')[1] for row in rows if "fixed" in row] == ["core"]


def test_each_radio_tree_is_copied_only_by_its_component():
    script = builder.SCRIPT.read_text(encoding="utf-8")
    rows = [line for line in script.splitlines() if line.startswith("Source:")]
    core, = [row for row in rows if "Components: core" in row]
    excluded = core.split('Excludes: "')[1].split('"')[0].split(",")
    for folder, component in (("bleak", "bluetooth"), ("winrt", "bluetooth"), ("usb", "usb")):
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
