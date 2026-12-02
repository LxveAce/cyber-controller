"""The app's --mission entry runs the planner in dry-run mode without opening a window or touching
devices.
"""
from __future__ import annotations

import json
import logging

import pytest

from src.app import _parse_args, _run_mission_cli, main


@pytest.fixture
def _cli_logging(capsys):
    """Remove this CLI invocation's handlers before its captured streams close."""
    from src.core import diagnostics

    root = logging.getLogger()
    handlers, level, ring = tuple(root.handlers), root.level, diagnostics._RING
    try:
        yield
    finally:
        for handler in tuple(root.handlers):
            if handler not in handlers:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)
        diagnostics._RING = ring


def _write_mission(tmp_path, name="recon"):
    mission = {
        "name": name,
        "devices": ["COM3"],
        "steps": [{"device_port": "COM3", "command": "scan", "condition": "always"}],
    }
    p = tmp_path / "m.json"
    p.write_text(json.dumps(mission), encoding="utf-8")
    return str(p)


def test_argparse_exposes_mission_flag():
    assert _parse_args(["--mission", "x.json"]).mission == "x.json"
    assert _parse_args([]).mission is None


def test_run_mission_cli_dry_runs_a_valid_mission(tmp_path, capsys):
    rc = _run_mission_cli(_write_mission(tmp_path))
    out = capsys.readouterr().out
    assert rc == 0
    assert "Mission: recon" in out and "scan" in out
    assert "dry-run" in out
    assert "firmware not known" in out
    assert "--execute to send over open connections" not in out


def test_run_mission_cli_bad_path_returns_nonzero(tmp_path):
    assert _run_mission_cli(str(tmp_path / "does-not-exist.json")) == 1


def test_main_dispatches_mission_and_never_launches_a_ui(tmp_path, capsys, _cli_logging):
    rc = main(["--mission", _write_mission(tmp_path, name="chain")])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Mission: chain" in out
