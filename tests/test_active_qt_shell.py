"""The reachable Qt dialogs and desktop fallback keep their files and resources."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELL = {
    "src/ui/qt/__init__.py",
    "src/ui/qt/access_gate_dialog.py",
    "src/ui/qt/plain_text.py",
    "src/ui/qt/screen.py",
    "src/ui/qt/theme/__init__.py",
    "src/ui/qt/theme/colors.py",
    "src/ui/qt/widgets/__init__.py",
    "src/ui/qt/widgets/cc_icon.py",
}


def test_the_active_qt_shell_files_stay_available():
    assert all((ROOT / path).is_file() for path in SHELL)
    assert (ROOT / "src/ui/qt/theme/cyber_dark.qss").is_file()


def test_non_windows_qt_and_the_optional_desktop_shell_stay_packaged():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any("PyQt5" in item and "win32" in item
               for item in project["project"]["dependencies"])
    assert any("PyQtWebEngine" in item
               for item in project["project"]["optional-dependencies"]["qtweb"])
    build = (ROOT / "build.py").read_text(encoding="utf-8")
    assert 'theme_dir = _ROOT / "src" / "ui" / "qt" / "theme"' in build
    assert '"--hidden-import", "PyQt5.QtWebEngineWidgets"' in build
