"""The reachable Qt dialogs and desktop fallback keep their files and resources."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL = {
    "src/ui/qtshell/__init__.py",
    "src/ui/qtshell/access_gate_dialog.py",
    "src/ui/qtshell/plain_text.py",
    "src/ui/qtshell/screen.py",
    "src/ui/qtshell/theme/__init__.py",
    "src/ui/qtshell/theme/colors.py",
    "src/ui/qtshell/cc_icon.py",
}


def test_the_active_qt_shell_files_stay_available():
    assert all((ROOT / path).is_file() for path in SHELL)
    assert (ROOT / "src/ui/qtshell/theme/cyber_dark.qss").is_file()


@pytest.mark.parametrize("extra", [None, "web", "desktop", "qtweb", "full"])
def test_flask_stays_on_the_supported_major_version(extra):
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirements = project["optional-dependencies"][extra] if extra else project["dependencies"]
    assert "flask>=3.0,<4" in requirements
    assert "flask-socketio>=5.3" in requirements


def test_non_windows_qt_and_the_optional_desktop_shell_stay_packaged():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any("PyQt5" in item and "win32" in item
               for item in project["project"]["dependencies"])
    assert any("PyQtWebEngine" in item
               for item in project["project"]["optional-dependencies"]["qtweb"])
    assert "ui/qtshell/theme/*.qss" in project["tool"]["setuptools"]["package-data"]["src"]
    build = (ROOT / "build.py").read_text(encoding="utf-8")
    assert 'theme_dir = _ROOT / "src" / "ui" / "qtshell" / "theme"' in build
    assert "{sep}src/ui/qtshell/theme" in build
    assert '"--hidden-import", "PyQt5.QtWebEngineWidgets"' in build
