"""``python -m build`` in this folder starts build.py, which is not the tool that was meant.

The Python packaging tool that builds wheels is called ``build``. Python looks in the current
folder first, so in a checkout the command starts the PyInstaller script of the same name. It
says so and builds nothing.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import build

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def no_build(monkeypatch):
    """Whatever is tried, PyInstaller is not started. Returns what was asked of it."""
    asked = []
    monkeypatch.setattr(build, "_build", lambda: asked.append("build") or 7)
    return asked


def test_started_as_a_script_it_builds_and_hands_back_the_result(no_build):
    assert build._main(None) == 7
    assert no_build == ["build"]


def test_started_as_a_module_it_builds_nothing_and_says_what_it_is(no_build, capsys):
    assert build._main(build.__spec__) == 2
    assert no_build == []
    said = capsys.readouterr()
    assert said.out == "" and said.err.strip() == build.NOT_THE_WHEEL_TOOL.strip()


def test_the_message_names_both_commands_and_the_way_to_a_wheel():
    text = build.NOT_THE_WHEEL_TOOL
    assert "python build.py [--onedir]" in text
    assert "python -m pip wheel . --no-deps --wheel-dir wheelhouse" in text
    assert "python scripts/check_wheel.py" in text and (ROOT / "scripts/check_wheel.py").is_file()
    assert "nothing was built" in text


@pytest.mark.parametrize("more", [[], ["--wheel"], ["--onedir"]], ids=["bare", "wheel", "onedir"])
def test_the_real_command_ends_at_once_with_the_message_and_makes_nothing(tmp_path, more):
    """The command as somebody types it, in a copy of the script that has nothing to build
    from: were it to go on to PyInstaller it would fail in another way, and leave a folder."""
    (tmp_path / "build.py").write_bytes((ROOT / "build.py").read_bytes())

    ran = subprocess.run([sys.executable, "-m", "build", *more], cwd=tmp_path, timeout=120,
                         capture_output=True, text=True, stdin=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    assert ran.returncode == 2, ran.stderr
    assert ran.stdout == ""
    assert ran.stderr.strip() == build.NOT_THE_WHEEL_TOOL.strip()
    made = sorted(path.name for path in tmp_path.iterdir() if path.name != "__pycache__")
    assert made == ["build.py"], "the command made a file"
    cache = tmp_path / "__pycache__"
    if cache.exists():
        assert all(path.name.startswith("build.") and path.suffix == ".pyc"
                   for path in cache.iterdir()), "the command made something in the cache"
