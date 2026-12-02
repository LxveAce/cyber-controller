"""Unit tests for the Windows Defender helper (src/core/defender.py).

The elevated exclusion-add is interactive on Windows and is not exercised here.
"""
from __future__ import annotations

import sys

import psutil
import pytest

from src.core import defender, tool_process


def test_exclusion_command_names_the_path():
    cmd = defender.exclusion_command(r"C:\Users\x\.cyber-controller\tools")
    assert cmd.startswith("Add-MpPreference -ExclusionPath")
    assert r"C:\Users\x\.cyber-controller\tools" in cmd


def test_exclusion_command_escapes_single_quotes():
    # A path with a ' (a valid Windows username char, e.g. O'Brien) must be escaped by doubling the
    # quote — otherwise it breaks out of the single-quoted literal, and this text runs ELEVATED.
    cmd = defender.exclusion_command(r"C:\Users\O'Brien\tools")
    assert "O''Brien" in cmd                      # the ' was doubled
    assert cmd.count("'") % 2 == 0                # quotes are balanced (no early break-out)
    # no lone unescaped quote that could terminate the string then inject
    assert "O'Brien" not in cmd.replace("O''Brien", "")


def test_is_windows_is_bool():
    assert isinstance(defender.is_windows(), bool)


def test_status_queries_read_completed_probe_output(monkeypatch):
    answers = iter((tool_process.CaptureResult(0, "1\n", "", True),
                    tool_process.CaptureResult(0, "True\n", "", True)))
    monkeypatch.setattr(defender, "is_windows", lambda: True)
    monkeypatch.setattr(tool_process, "capture", lambda *_a, **_k: next(answers))

    assert defender.pua_protection_on() is True
    assert defender.realtime_on() is True


def test_status_probe_requires_a_completed_owned_tree(monkeypatch):
    calls = []

    def capture(argv, *, whole):
        calls.append((argv, whole))
        return tool_process.CaptureResult(0, "1\n", "", False)

    monkeypatch.setattr(tool_process, "capture", capture)
    assert defender._ps("status", timeout=7) == (1, "")
    assert calls == [(["powershell", "-NoProfile", "-NonInteractive", "-Command", "status"], 7)]


@pytest.mark.parametrize("code, output, expected", [
    (0, " 1\n", (0, "1")),
    (2, "error\n", (2, "error")),
    (tool_process.NOT_STARTED, "", (1, "")),
    (tool_process.TIMED_OUT, "1\n", (1, "")),
])
def test_status_probe_keeps_completed_output_only(monkeypatch, code, output, expected):
    monkeypatch.setattr(tool_process, "capture", lambda *_a, **_k:
                        tool_process.CaptureResult(code, output, "", True))
    assert defender._ps("status") == expected


def test_executable_probe_accepts_nonzero_but_not_a_cut(monkeypatch):
    answers = iter((tool_process.CaptureResult(2, "help", "", True),
                    tool_process.CaptureResult(tool_process.OUTPUT_HELD, "help", "", True),
                    tool_process.CaptureResult(0, "help", "", False)))
    calls = []

    def capture(argv, *, whole):
        calls.append((argv, whole))
        return next(answers)

    monkeypatch.setattr(tool_process, "capture", capture)
    assert defender.exe_runs("stand-in", timeout=9)
    assert not defender.exe_runs("stand-in", timeout=9)
    assert not defender.exe_runs("stand-in", timeout=9)
    assert calls == [(["stand-in", "--help"], 9)] * 3


@pytest.mark.parametrize("code,gone,expected", [
    (tool_process.NOT_STARTED, True, False),
    (tool_process.TIMED_OUT, True, None),
    (tool_process.OUTPUT_HELD, True, None),
    (0, False, None),
    (2, True, True),
])
def test_executable_probe_distinguishes_start_failure_from_incomplete_run(
        monkeypatch, code, gone, expected):
    monkeypatch.setattr(tool_process, "capture", lambda *_a, **_k:
                        tool_process.CaptureResult(code, "help", "", gone))

    assert defender.exe_runs("stand-in") is expected


def test_status_probe_ends_a_child_that_holds_its_output(monkeypatch):
    actual_capture = tool_process.capture
    child_pid = []
    child_script = "import threading; threading.Event().wait()"
    script = ("import subprocess, sys\n"
              f"child = subprocess.Popen([sys.executable, '-c', {child_script!r}], "
              "stdout=sys.stdout, stderr=sys.stderr)\n"
              "print('1', flush=True)\n"
              "print('child', child.pid, flush=True)\n")

    def capture(argv, *, whole):
        assert argv == ["powershell", "-NoProfile", "-NonInteractive", "-Command", "status"]
        assert whole == 20

        def saw_line(line, is_error):
            if not is_error and line.startswith("child "):
                child_pid.append(int(line.split()[1]))
                monkeypatch.setattr(tool_process, "LEFT_OPEN", 0)

        return actual_capture([sys.executable, "-c", script], whole=whole, on_line=saw_line)

    monkeypatch.setattr(tool_process, "capture", capture)
    assert defender._ps("status") == (1, "")
    assert child_pid
    try:
        child = psutil.Process(child_pid[0])
        child.wait(timeout=10)
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass
