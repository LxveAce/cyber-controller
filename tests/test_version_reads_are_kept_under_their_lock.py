"""The table of version readings is read and changed only under its lock. A read for a port
that came between the check and the removal of the reading in a concurrent update used to
end that update with an error before anything was written."""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "src" / "ui" / "web" / "app.py"


def _uses_outside_the_lock() -> list[int]:
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def locked(node: ast.AST) -> bool:
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.With) and any(
                    isinstance(item.context_expr, ast.Name)
                    and item.context_expr.id == "_version_reads_lock" for item in node.items):
                return True
        return False

    return [node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Name) and node.id == "_version_reads"
            and isinstance(node.ctx, ast.Load) and not locked(node)]


def test_every_use_of_the_version_readings_is_under_their_lock():
    assert _uses_outside_the_lock() == []
