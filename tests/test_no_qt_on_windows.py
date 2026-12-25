"""The Windows build ships without Qt. A fresh interpreter blocks Qt imports and uses a fake dialog
layer so no windows open.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QT = ("PyQt5", "qtpy", "PySide2", "PySide6")
#: What the Windows build runs before any window of its own, and the layer under it.
WINDOWS_PATH = ("src/ui/dialogs.py", "src/ui/native/__init__.py", "src/ui/native/win32_dialog.py",
                "src/ui/native/chooser_dialog.py", "src/ui/native/gate_dialog.py",
                "src/security/gate_prompt.py")


def _imports(path: Path) -> list[tuple[str, bool]]:
    """Every module *path* imports, and whether the import is at the top of the file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = set(map(id, tree.body))
    found = []
    for node in ast.walk(tree):
        names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                 else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        found += [(name, id(node) in top) for name in names]
    return found


@pytest.mark.parametrize("name", WINDOWS_PATH)
def test_no_module_of_the_windows_path_names_a_qt_binding(name):
    named = [module for module, _top in _imports(ROOT / name) if module.split(".")[0] in QT]

    assert named == []


def test_the_module_that_decides_imports_the_dialogs_only_inside_functions():
    reached = {module: top for module, top in _imports(ROOT / "src/ui/dialogs.py")
               if module.startswith("src.ui")}

    assert reached == {"src.ui.native.chooser_dialog": False, "src.ui.native.gate_dialog": False,
                       "src.ui.launcher": False, "src.ui.qtshell.access_gate_dialog": False}


def test_the_native_dialogs_are_asked_for_through_their_module_so_a_test_can_stand_in():
    # tests/conftest.py puts its guard on win32_dialog.run. A dialog that took the function by
    # name when it was imported would walk past the guard.
    for name in ("src/ui/native/chooser_dialog.py", "src/ui/native/gate_dialog.py"):
        source = (ROOT / name).read_text(encoding="utf-8")
        assert "win32_dialog.run(" in source, name
        assert "import run" not in source and " run," not in source, name


WITHOUT_QT = """
import importlib.abc, json, sys

class NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in ("PyQt5", "qtpy", "PySide2", "PySide6"):
            raise ImportError("this run has no Qt: " + name)

sys.meta_path.insert(0, NoQt())
import src.app, src.security.access_gate, src.security.gate_prompt, src.ui.dialogs
import src.ui.web.app, src.ui.web.desktop
told = {"imported": True}
if sys.platform == "win32":
    from src.ui import dialogs
    from src.ui.native import chooser_dialog, gate_dialog, win32_dialog

    class Pressed:
        closed = None
        def on(self, key): return key == "web"
        def close(self, pressed): self.closed = pressed

    def run(title, rows, on_press, **more):
        told.setdefault("titles", []).append(title)
        shown = Pressed()
        on_press(shown, "launch")
        return shown.closed

    win32_dialog.run = run
    told["chosen"] = dialogs.select_ui()
    gate_dialog.unlock_native = lambda: (False, None)
    told["unlock"] = list(dialogs.unlock_gui())
    gate_dialog.recovery_input_native = lambda words: "native " + words
    told["recovery"] = dialogs.recovery_input("prompt")
told["qt"] = sorted(name for name in sys.modules if name.split(".")[0] in ("PyQt5", "qtpy"))
print(json.dumps(told))
"""


def test_the_default_path_runs_with_every_qt_binding_unimportable():
    ran = subprocess.run([sys.executable, "-c", WITHOUT_QT], cwd=ROOT, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=120)

    assert ran.returncode == 0, ran.stderr[-2000:]
    told = json.loads(ran.stdout.strip().splitlines()[-1])
    assert told["imported"] is True and told["qt"] == []
    if sys.platform == "win32":
        assert told["titles"] == ["Cyber Controller — Select Interface"]
        assert told["chosen"] == "web"
        assert told["unlock"] == [False, None]
        assert told["recovery"] == "native prompt"


def test_off_windows_the_dialogs_are_still_qt_s(monkeypatch):
    import types

    from src.ui import dialogs

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "src.ui.launcher",
                        types.SimpleNamespace(select_ui=lambda: "from the Qt chooser"))
    monkeypatch.setitem(sys.modules, "src.ui.qtshell.access_gate_dialog",
                        types.SimpleNamespace(unlock_gui=lambda: (True, "from the Qt prompt"),
                                              recovery_input=lambda words: "Qt " + words))

    assert dialogs.select_ui() == "from the Qt chooser"
    assert dialogs.unlock_gui() == (True, "from the Qt prompt")
    assert dialogs.recovery_input("prompt") == "Qt prompt"
