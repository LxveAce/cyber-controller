"""The Qt window asks before a write by the reading every gate of the workspace asks.

Reads every ``.py`` under ``src/ui/qt`` with ``ast``. A function that asks a person before a write
(it calls ``should_confirm`` or ``_confirm_offensive``) also reads the line by the board it goes
to: it calls ``device_danger``, ``command_danger`` or ``action_danger``, or reads a plan's
``worst_danger``. A call of ``safety.classify`` is kept only where ``KEPT`` names it, with why. An
entry of ``KEPT`` that names no call fails, so the list only shrinks.

What it cannot see: a call made through another name (``from src.core.safety import classify``,
an alias, ``getattr``), and whether the reading it finds is the one the question is asked with.
"""
from __future__ import annotations

import ast
from pathlib import Path

QT = Path(__file__).resolve().parent.parent / "src" / "ui" / "qt"

#: (file, function) of each call of ``safety.classify`` kept in the Qt window, and why.
KEPT = {
    ("operate_tab.py", "OperateTab._rebuild_grid"):
        "a label: a button's colour and whether it waits for the board to be armed",
    ("operate_tab.py", "OperateTab._op_ready_fn"):
        "a label: 'arm to transmit' on a command's Start",
    ("quick_actions_strip.py", "QuickActionsStrip._make_tile"):
        "a label: the text of a tile",
    ("operate_tab.py", "OperateTab._send"):
        "the arm lockout: it refuses with no yes, so it keeps the reading of the catalog entry",
}

#: Calls that ask a person before a write.
ASKS = {"should_confirm", "_confirm_offensive"}

#: Calls of the one reading of a line to a board.
ONE_READING = {"device_danger", "command_danger", "action_danger"}

#: Files that hold a gate before a write.
GATE_FILES = {"broadcast_tab.py", "device_tab.py", "macro_tab.py", "network_tab.py",
              "operate_tab.py", "targets_tab.py"}


def _functions(tree):
    """(qualified name, node) of each function of a module and each method of its classes. A
    function nested in another is read as part of it."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"{node.name}.{item.name}", item


def _called(node) -> set[str]:
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            names.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return names


def _classify_calls(node) -> int:
    return sum(1 for sub in ast.walk(node)
               if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
               and sub.func.attr == "classify" and isinstance(sub.func.value, ast.Name)
               and sub.func.value.id == "safety")


def _reads_worst_danger(node) -> bool:
    return any(isinstance(sub, ast.Attribute) and sub.attr == "worst_danger"
               for sub in ast.walk(node))


def _qt_functions():
    for path in sorted(QT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name, node in _functions(tree):
            yield path.relative_to(QT).as_posix(), name, node


def test_every_call_of_classify_is_kept_with_a_reason():
    found = {(file, name) for file, name, node in _qt_functions() if _classify_calls(node)}
    assert found - set(KEPT) == set(), "a gate reads the line without its board"
    assert set(KEPT) - found == set(), "a kept call is gone: take it off the list"


def test_every_question_before_a_write_asks_the_one_reading():
    asking = {(file, name): node for file, name, node in _qt_functions()
              if _called(node) & ASKS}
    assert {file for file, _name in asking} >= GATE_FILES
    wrong = sorted(f"{file}: {name}" for (file, name), node in asking.items()
                   if not (_called(node) & ONE_READING or _reads_worst_danger(node)))
    assert wrong == []
