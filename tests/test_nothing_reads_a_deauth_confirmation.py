"""Nothing outside Qt's window reads ``capture.confirmed``, so no page says "the deauth worked".

The correlator confirms a capture for a BSSID that lies inside the window of a deauth, from any
port. A board that prints the names other devices send can print such a capture line, so the
confirmation can be untrue. Only Qt's main window reads it, and Qt is not the app's interface.
These tests read ``src/`` outside ``src/ui/qt`` for a reader of the topic, so a reader added there
fails until the capture it reads is one a name could not have written.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOPIC = "capture.confirmed"
NOT_READ = ("src/ui/qt/",)

READER_ADDED = (
    "something outside src/ui/qt reads 'capture.confirmed'. A capture that a name could have "
    "written (a board that prints names from the air can print a handshake line) must first "
    "confirm nothing, and only then may a page say that a deauth worked.")


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def readers(root: Path) -> list[str]:
    """Where the source under *root* names the topic other than to publish it, or subscribes to
    every topic."""
    found = []
    for path in sorted((root / "src").rglob("*.py")):
        name = path.relative_to(root).as_posix()
        if name.startswith(NOT_READ):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstrings(tree)
        published = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                first = node.args[0] if node.args else None
                if node.func.attr == "publish" and first is not None:
                    published.add(id(first))
                if (node.func.attr == "subscribe" and isinstance(first, ast.Constant)
                        and first.value == "*"):
                    found.append(f"{name}:{node.lineno} subscribes to every topic")
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and node.value == TOPIC
                    and id(node) not in skip and id(node) not in published):
                found.append(f"{name}:{node.lineno}")
    return found


def test_no_page_and_no_core_piece_reads_a_deauth_confirmation():
    assert readers(ROOT) == [], READER_ADDED


def test_a_reader_added_to_the_web_app_is_found(tmp_path):
    web = tmp_path / "src" / "ui" / "web"
    web.mkdir(parents=True)
    (web / "app.py").write_text(
        'def wire(bus, cb):\n    bus.subscribe("capture.confirmed", cb)\n', encoding="utf-8")
    qt = tmp_path / "src" / "ui" / "qt"
    qt.mkdir(parents=True)
    (qt / "main_window.py").write_text(
        'def wire(bus, cb):\n    bus.subscribe("capture.confirmed", cb)\n', encoding="utf-8")
    (tmp_path / "src" / "core.py").write_text(
        '"""It publishes capture.confirmed."""\n'
        'def go(bus):\n    bus.publish("capture.confirmed", {})\n', encoding="utf-8")

    assert readers(tmp_path) == ["src/ui/web/app.py:2"]


def test_a_reader_that_registers_the_topic_in_a_table_or_takes_every_topic_is_found(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "table.py").write_text(
        'def wire(bus, cb):\n    for topic in ("capture.confirmed",):\n'
        '        bus.subscribe(topic, cb)\n', encoding="utf-8")
    (src / "every.py").write_text(
        'def wire(bus, cb):\n    bus.subscribe("*", cb)\n', encoding="utf-8")

    assert readers(tmp_path) == ["src/every.py:2 subscribes to every topic", "src/table.py:2"]
