"""Limits still apply while a child holds output after its parent exits."""

import pytest

from src.core import tool_process


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        self.now += 0.2
        return self.now


class _ParentDone:
    def poll(self):
        return 0


class _Tree:
    process = _ParentDone()
    output = 0

    def __init__(self):
        self.ended = False

    def gone(self):
        return False

    def end(self):
        self.ended = True
        return True


@pytest.mark.parametrize("kind,answer", [
    ("whole", tool_process.TIMED_OUT),
    ("stop", tool_process.CANCELLED),
    ("silence", tool_process.SILENT),
])
def test_child_after_parent_is_subject_to_limits(monkeypatch, kind, answer):
    clock = _Clock()
    tree = _Tree()
    monkeypatch.setattr(tool_process.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(tool_process.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(tool_process, "stop_asked", lambda: kind == "stop")
    monkeypatch.setattr(tool_process, "_bytes_from", lambda output: None)
    cut, gone = tool_process._pass_on(tree, lambda line: None,
                                      silence=0.6 if kind == "silence" else 10,
                                      whole=0.6 if kind == "whole" else None)
    assert cut is answer and gone and tree.ended


def test_child_continuously_printing_after_parent_is_bounded(monkeypatch):
    clock = _Clock()
    tree = _Tree()
    monkeypatch.setattr(tool_process.time, "monotonic", clock.monotonic)
    chunks = iter([b"row\n"] * 20 + [b""])
    monkeypatch.setattr(tool_process, "_bytes_from", lambda output: next(chunks))
    monkeypatch.setattr(tool_process, "stop_asked", lambda: False)
    cut, gone = tool_process._pass_on(tree, lambda line: None, silence=10, whole=10)
    assert cut is tool_process.OUTPUT_HELD and gone and tree.ended
