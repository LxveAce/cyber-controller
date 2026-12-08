"""Recon uses the send disposition to decide whether a board may need a stop. Missing values mean
the write outcome is unknown. Check every return, including helper results. A later spread or
unreadable key can override an earlier disposition.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.core.serial_handler import WriteDisposition

APP = Path(__file__).resolve().parents[1] / "src" / "ui" / "web" / "app.py"
FIELD = "disposition"

#: What an answer can end with under the field: one of the three values, or what is wrong.
SAYS = "one of the three values"
MISSING = "it does not carry disposition"
WRONG = "it sets disposition to something that is not one of WriteDisposition's three values"
UNSEEN = ("a ** spread or a key this test cannot read decides disposition: write disposition "
          "after it, or spread a dict built in the send")
NO_PAIR = "it returns no pair of a status and a body"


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

    def ends(self, expr: ast.expr | None, fn: ast.FunctionDef) -> set[str]:
        """Resolve the final disposition or explain why it can't be determined."""
        if isinstance(expr, ast.Dict):
            ends = {MISSING}
            for key, value in zip(expr.keys, expr.values):
                if key is None:
                    spread = self.ends(value, fn)
                    # A spread that may leave the field alone keeps what was there before it.
                    ends = (spread - {MISSING}) | (ends if MISSING in spread else set())
                elif not isinstance(key, ast.Constant):
                    ends = {UNSEEN}
                elif key.value == FIELD:
                    ends = {SAYS if _a_disposition(value) else WRONG}
            return ends
        if isinstance(expr, ast.IfExp):
            return self.ends(expr.body, fn) | self.ends(expr.orelse, fn)
        if isinstance(expr, ast.Name):
            made = [node.value for node in _own_nodes(fn)
                    if isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == expr.id]
            return set().union(*(self.ends(value, fn) for value in made)) if made else {UNSEEN}
        helper = self._local(expr) if expr is not None else None
        if helper is not None:
            returned = [node.value for node in _own_nodes(helper) if isinstance(node, ast.Return)]
            return (set().union(*(self.ends(value, helper) for value in returned))
                    if returned else {UNSEEN})
        return {UNSEEN}

    def faults(self, name: str) -> list[tuple[int, str]]:
        """Report each line whose answer lacks a valid disposition and why."""
        found = []
        for line, fn, body in self.answers(self.defs[name]):
            wrong = sorted(self.ends(body, fn) - {SAYS}) if body is not None else [NO_PAIR]
            if wrong:
                found.append((line, "; ".join(wrong)))
        return found

    def without(self, name: str) -> list[int]:
        """Lines with missing or invalid dispositions."""
        return [line for line, _words in self.faults(name)]


def _a_disposition(value: ast.expr) -> bool:
    return (isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
            and value.value.id == "WriteDisposition"
            and value.attr in WriteDisposition.__members__)


def test_every_answer_of_the_send_says_how_much_of_its_line_went():
    inventory = Inventory(APP.read_text(encoding="utf-8"))

    assert len(inventory.answers(inventory.defs["_send"])) >= 6
    assert inventory.faults("_send") == []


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

    assert Inventory(odd).faults("_send") == [(12, NO_PAIR)]


#: The last answer of the send built in other ways, and what the walk says of each: nothing, or
#: what is wrong with it.
SHAPES = {
    "the field after a spread of a body the walk cannot read": (
        '{**_unknown(), "disposition": WriteDisposition.HOST_WRITE_COMPLETE}', []),
    "a spread of a local body that says it, with more after it": ('{**sent, "note": "low"}', []),
    "a later spread of a local body that says it, after a field of no value": (
        '{"disposition": None, **sent}', []),
    "a later spread that leaves the field alone": ('{**sent, **{"note": "low"}}', []),
    "a later spread that sets the field to no value": (
        '{"disposition": WriteDisposition.HOST_WRITE_COMPLETE, **{"disposition": None}}',
        [(14, WRONG)]),
    "a later field of no value": ('{**sent, "disposition": None}', [(14, WRONG)]),
    "a later spread the walk cannot see into": ('{**sent, **_unknown()}', [(14, UNSEEN)]),
    "a later spread of a name the send never sets": ('{**sent, **extra}', [(14, UNSEEN)]),
    "a later key the walk cannot read": ('{**sent, _unknown(): "low"}', [(14, UNSEEN)]),
    "a spread of a choice of which one branch says it": (
        '{**(sent if command else {"note": "low"})}', [(14, MISSING)]),
    "a dict with no field at all": ('{"status": "sent"}', [(14, MISSING)]),
}


@pytest.mark.parametrize("name", SHAPES)
def test_what_sets_the_field_last_decides(name):
    last, faults = SHAPES[name]
    shaped = SEND.replace('return 200, sent if command else {**sent, "note": "low"}',
                          f"return 200, {last}")

    assert Inventory(shaped).faults("_send") == faults


def test_a_later_spread_of_a_helper_that_returns_nothing_is_named():
    helped = SEND.replace(
        "    def _send(port, command):\n",
        "    def _nothing(port):\n        pass\n\n    def _send(port, command):\n").replace(
        'return 200, sent if command else {**sent, "note": "low"}',
        "return 200, {**sent, **_nothing(port)}")

    assert Inventory(helped).faults("_send") == [(17, UNSEEN)]


def test_a_spread_the_walk_cannot_see_into_is_named_with_what_to_write_instead():
    unseen = SEND.replace('{**sent, "note": "low"}', "{**sent, **extra}")

    ((_line, words),) = Inventory(unseen).faults("_send")
    assert words.endswith(": write disposition after it, or spread a dict built in the send")
