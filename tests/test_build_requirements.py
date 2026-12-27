"""requirements-build-windows.txt: every line is one package at one version, and everything
pyproject.toml asks a Windows desktop and radio install for is pinned at a version it accepts."""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "requirements-build-windows.txt"
WINDOWS = {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt",
           "python_version": "3.12", "python_full_version": "3.12.10", "extra": ""}


def pinned() -> dict[str, str]:
    lines = [line.strip() for line in LIST.read_text(encoding="utf-8").splitlines()]
    pins: dict[str, str] = {}
    for line in (line for line in lines if line and not line.startswith("#")):
        name, equals, version = line.partition("==")
        assert equals and version and " " not in line and ";" not in line, f"not one pin: {line}"
        assert canonicalize_name(name) not in pins, f"listed twice: {name}"
        pins[canonicalize_name(name)] = version
    return pins


def asked_for() -> list[Requirement]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    stated = project["dependencies"] + extras["desktop"] + extras["radio"]
    return [found for found in map(Requirement, stated)
            if found.marker is None or found.marker.evaluate(WINDOWS)]


def test_every_line_pins_one_package_to_one_version():
    pins = pinned()

    assert len(pins) > 40
    assert "pyinstaller" in pins, "the tool that makes the build is pinned with its inputs"
    assert "websockets" in pins, "the Windows smoke check exercises the WebSocket upgrade"
    assert "cyber-controller" not in pins, "the app is built from the checkout, never installed"


@pytest.mark.parametrize("wanted", asked_for(), ids=lambda wanted: wanted.name)
def test_what_the_project_asks_for_is_pinned_at_a_version_it_accepts(wanted):
    pins = pinned()
    name = canonicalize_name(wanted.name)

    assert name in pins, (f"pyproject.toml asks for {wanted} and the build list does not pin it. "
                          "Make the list again (its first lines say how).")
    assert wanted.specifier.contains(pins[name], prereleases=True), (
        f"the build list pins {wanted.name} {pins[name]}, and pyproject.toml asks for {wanted}")


def test_the_windows_only_and_linux_only_packages_are_told_apart():
    names = {canonicalize_name(found.name) for found in asked_for()}

    assert {"pywebview", "pythonnet", "flask", "bleak", "pyusb"} <= names
    assert "pyqtwebengine" not in names and "qtpy" not in names


def test_a_windows_build_is_made_from_no_qt_package():
    # Windows draws the chooser and the unlock prompt itself (src/ui/native), and the window is
    # WebView2. A Qt package on the list would be 85 MB in the download that nothing there uses.
    assert "pyqt5" not in {canonicalize_name(found.name) for found in asked_for()}
    assert [name for name in pinned() if "qt" in name] == []


def test_off_windows_the_project_still_asks_for_qt():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    linux = {**WINDOWS, "sys_platform": "linux", "platform_system": "Linux", "os_name": "posix"}
    asked = [found for found in map(Requirement, project["dependencies"])
             if found.marker is None or found.marker.evaluate(linux)]

    assert "pyqt5" in {canonicalize_name(found.name) for found in asked}
