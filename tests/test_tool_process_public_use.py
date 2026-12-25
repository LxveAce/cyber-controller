"""Callers use the owned runner's published surface."""

import ast
import sys
from pathlib import Path

from src.core import tool_process


def test_only_named_legacy_callers_use_private_runner_attributes():
    source = Path(__file__).resolve().parents[1] / "src"
    private = set()
    for path in source.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and node.attr.startswith("_")
                    and isinstance(node.value, ast.Name) and node.value.id == "tool_process"):
                private.add((path.relative_to(source).as_posix(), node.attr))
    assert private == {
        ("core/flash_core.py", "_how_long"),
        ("core/flash_engine.py", "_on_the_port"),
        ("core/flash_engine.py", "_write_mark"),
        ("ui/web/server_lifecycle.py", "_write_mark"),
    }


def test_public_owned_tree_exposes_side_read_lifecycle():
    tree = tool_process.OwnedTree([sys.executable, "-c", "print('ready')"], None)
    try:
        assert tree.output == tree.process.stdout.fileno()
        assert tree.process.wait(timeout=30) == 0
        assert tree.gone()
        assert tree.end()
    finally:
        tree.close()
