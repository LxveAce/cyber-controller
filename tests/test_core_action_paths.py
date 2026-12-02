"""Core action and stop paths remain callable and covered by fake tests."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from src.core import crack_pipeline
from src.core.batch import BatchFlasher, FlashJob, FlashResult

ROOT = Path(__file__).resolve().parents[1]
KEEP = ROOT / "tests/core_action_paths.json"


def _definition(path: str, symbol: str) -> bool:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    name, dot, method = symbol.partition(".")
    for node in tree.body:
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef)) or node.name != name:
            continue
        if not dot:
            return True
        if isinstance(node, ast.ClassDef):
            return any(isinstance(child, ast.FunctionDef) and child.name == method
                       for child in node.body)
    return False


def test_dangerous_core_functions_and_their_fake_tests_are_kept():
    kept = json.loads(KEEP.read_text(encoding="utf-8"))
    assert len(kept) >= 20
    assert len({(item["file"], item["symbol"]) for item in kept}) == len(kept)
    for item in kept:
        assert item["danger"] == "DANGEROUS", item
        assert _definition(item["file"], item["symbol"]), item
        test_file, test_name = item["test"].split("::", 1)
        assert f"def {test_name}(" in (ROOT / test_file).read_text(encoding="utf-8"), item


def test_batch_cancel_keeps_the_next_job_from_starting(monkeypatch):
    started = []
    batch = BatchFlasher(lambda _: None, on_complete=lambda _: batch.cancel())

    def flash(job):
        started.append(job.profile_id)
        return FlashResult(port=job.port, profile_id=job.profile_id, success=True)

    monkeypatch.setattr(batch, "_flash_one", flash)
    jobs = [FlashJob(port="fake-one", profile_id="first"),
            FlashJob(port="fake-two", profile_id="second")]

    assert len(batch.flash_sequential(jobs)) == 1
    assert started == ["first"]


def test_aircrack_fails_before_start_when_the_tool_is_missing(monkeypatch):
    monkeypatch.setattr(crack_pipeline, "validate_capture", lambda path: path)
    monkeypatch.setattr(crack_pipeline, "validate_wordlist", lambda path: path)
    monkeypatch.setattr(crack_pipeline, "_run_tool", lambda *a, **k: pytest.fail("tool started"))

    with pytest.raises(ValueError, match="aircrack"):
        crack_pipeline.run_aircrack("fake.cap", "fake.txt", lambda _: None,
                                    tools={"aircrack-ng": crack_pipeline.ToolStatus("aircrack-ng")})
