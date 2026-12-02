"""Assertion failures in gate and vault tests must never print the secrets under test."""

import ast
from pathlib import Path

import pytest

from tests.support.gate_home import GateHome, assert_vault_proof_hides


def _sensitive(expression: ast.AST) -> bool:
    for node in ast.walk(expression):
        if isinstance(node, ast.Name) and node.id in {"code", "secret"}:
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "key":
                return True
            if node.func.attr == "secret" and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "recovery_code":
                    return True
    return False


def test_gate_assertions_do_not_explain_a_secret_comparison():
    root = Path(__file__).parent
    files = [*root.glob("test_gate*.py"), *root.glob("test_vault*.py"),
             root / "test_web_gate_api.py"]
    unsafe = []
    for file in files:
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for assertion in (node for node in ast.walk(tree) if isinstance(node, ast.Assert)):
            for comparison in (node for node in ast.walk(assertion.test)
                               if isinstance(node, ast.Compare)):
                values = [comparison.left, *comparison.comparators]
                if any(isinstance(op, ast.NotIn) for op in comparison.ops):
                    if _sensitive(comparison.left):
                        unsafe.append((file.name, assertion.lineno))
                if any(isinstance(op, (ast.Eq, ast.NotEq)) for op in comparison.ops):
                    if any(isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                           and value.func.attr == "secret" for value in values):
                        unsafe.append((file.name, assertion.lineno))
    assert not unsafe, f"secret-bearing assertions remain at {unsafe}"


def test_gate_home_representation_hides_the_stand_in_path(tmp_path, monkeypatch):
    home = GateHome.make(tmp_path, monkeypatch)
    shown = repr(home)
    path_is_hidden = str(home.stick) not in shown and str(home.root) not in shown
    assert path_is_hidden, "the fixture representation contains a stand-in path"


@pytest.mark.parametrize("leak", ["code", "plain", "secret"])
def test_each_vault_proof_check_fails_without_printing_its_secret(leak):
    code = "AAAA-BBBB"
    secret = b"\xa1\xb2\xc3\xd4"
    leaked = {"code": code, "plain": code.replace("-", ""),
              "secret": secret.hex()}[leak]
    with pytest.raises(AssertionError) as caught:
        assert_vault_proof_hides(code, secret, "prefix " + leaked + " suffix")
    message = str(caught.value)
    assert "length" in message and "position 7" in message
    secrets_hidden = all(value not in message for value in
                         (code, code.replace("-", ""), secret.hex()))
    assert secrets_hidden, "a failure message showed a generated value"
