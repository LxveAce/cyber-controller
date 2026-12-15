"""Every answer of the app's one gated send says how much of its line went to the port.

A Recon survey reads that field alone to know whether a board may be scanning and whether a stop
is owed, and takes an answer without it as not known. So an answer added to the send without the
field would make a survey say "not known" where the send knew. This test walks the send's source
and fails on any ``return`` whose answer does not carry ``disposition`` with a value of
``WriteDisposition``, through the helpers that build its answers.
"""
from __future__ import annotations

import ast
from pathlib import Path

from src.core.serial_handler import WriteDisposition

APP = Path(__file__).resolve().parents[1] / "src" / "ui" / "web" / "app.py"
FIELD = "disposition"


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _own_nodes(fn: ast.AST):
    """Include nested function definitions but skip their bodies."""
    for node in ast.iter_child_nodes(fn):
        yield node
        if not isinstance(node, _FUNCTIONS):
            yield from _own_nodes(node)


class Inventory:
    """Functions defined directly inside create_app, keyed by name."""

    def __init__(self, source: str) -> None:
        (app,) = [node for node in ast.walk(ast.parse(source))
                  if isinstance(node, ast.FunctionDef) and node.name == "create_app"]
        self.defs: dict[str, ast.FunctionDef] = {}
        for node in _own_nodes(app):
            if isinstance(node, ast.FunctionDef):
                assert node.name not in self.defs, f"two functions named {node.name}"
                self.defs[node.name] = node

    def _local(self, expr: ast.expr) -> ast.FunctionDef | None:
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
            return self.defs.get(expr.func.id)
        return None

    def answers(self, fn: ast.FunctionDef) -> list[tuple[int, ast.FunctionDef, ast.expr | None]]:
        """Yield the location and body of each returned answer, following calls to local helpers."""
        found = []
        for node in _own_nodes(fn):
            if not isinstance(node, ast.Return):
                continue
            helper = self._local(node.value) if node.value is not None else None
            if helper is not None:
                found += self.answers(helper)
            elif isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2:
                found.append((node.lineno, fn, node.value.elts[1]))
            else:
                found.append((node.lineno, fn, None))
        return found

    def says(self, expr: ast.expr | None, fn: ast.FunctionDef) -> bool:
        """Whether the dict *expr* in *fn* carries the field with a value of WriteDisposition,
        whichever way it is built."""
        if isinstance(expr, ast.Dict):
            for key, value in zip(expr.keys, expr.values):
                if key is None and self.says(value, fn):
                    return True
                if isinstance(key, ast.Constant) and key.value == FIELD:
                    return _a_disposition(value)
            return False
        if isinstance(expr, ast.IfExp):
            return self.says(expr.body, fn) and self.says(expr.orelse, fn)
        if isinstance(expr, ast.Name):
            made = [node.value for node in _own_nodes(fn)
                    if isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == expr.id]
            return bool(made) and all(self.says(value, fn) for value in made)
        helper = self._local(expr) if expr is not None else None
        if helper is not None:
            returned = [node.value for node in _own_nodes(helper) if isinstance(node, ast.Return)]
            return bool(returned) and all(self.says(value, helper) for value in returned)
        return False

    def without(self, name: str) -> list[int]:
        """The lines of the answers of *name* that do not carry the field."""
        return [line for line, fn, body in self.answers(self.defs[name])
                if not self.says(body, fn)]


def _a_disposition(value: ast.expr) -> bool:
    return (isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
            and value.value.id == "WriteDisposition"
            and value.attr in WriteDisposition.__members__)


def test_every_answer_of_the_send_says_how_much_of_its_line_went():
    inventory = Inventory(APP.read_text(encoding="utf-8"))

    assert len(inventory.answers(inventory.defs["_send"])) >= 6
    assert inventory.without("_send") == []


SEND = '''
def create_app():
    def _gated(port):
        return 409, {"error": "at its gate"}

    def _kept_back(answer):
        status, body = answer
        return status, {**body, "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}

    def _send(port, command):
        if port:
            return _kept_back(_gated(port))
        sent = {"status": "sent", "disposition": WriteDisposition.HOST_WRITE_COMPLETE}
        return 200, sent if command else {**sent, "note": "low"}
'''


def test_a_send_whose_answers_all_say_it_passes():
    assert Inventory(SEND).without("_send") == []


def test_an_answer_added_without_the_field_is_named_by_its_line():
    added = SEND + '''        return 500, {"error": "a new failure"}
'''

    assert Inventory(added).without("_send") == [added.count("\n")]


def test_a_helper_whose_answer_does_not_say_it_is_named():
    bare = SEND.replace("return _kept_back(_gated(port))", "return _gated(port)")

    assert Inventory(bare).without("_send") == [4]


def test_a_value_that_is_not_one_of_the_three_does_not_count():
    none = SEND.replace("WriteDisposition.HOST_WRITE_COMPLETE", "None")
    word = SEND.replace("WriteDisposition.HOST_WRITE_COMPLETE", '"host_write_complete"')

    other = SEND.replace("WriteDisposition.HOST_WRITE_COMPLETE", "WriteDisposition.WHOLE")

    assert Inventory(none).without("_send") == [14]
    assert Inventory(word).without("_send") == [14]
    assert Inventory(other).without("_send") == [14]


def test_a_choice_of_two_answers_needs_the_field_in_both():
    one = SEND.replace('{**sent, "note": "low"}', '{"note": "low"}')

    assert Inventory(one).without("_send") == [14]


def test_a_return_that_is_no_pair_is_named():
    odd = SEND.replace("return _kept_back(_gated(port))", "return None")

    assert Inventory(odd).without("_send") == [12]
