"""scripts/smoke_window.py against a stand-in that opens a real window on the smoke's own
desktop: it passes an app whose window opens and whose workspace signs in, fails each app that
falls short, for the right reason, and says so when the computer itself cannot show the window."""
from __future__ import annotations

import importlib.util
import json
import logging
import re
import secrets
import sys
from pathlib import Path

import pytest

from src import app as entry
from src.core.diagnostics import LogLineFormatter

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktops and windows")

ROOT = Path(__file__).resolve().parent.parent
FAKE = [sys.executable, str(ROOT / "tests" / "smoke_fake_window.py")]


def _load():
    spec = importlib.util.spec_from_file_location(
        "smoke_window", ROOT / "scripts" / "smoke_window.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke_window = _load()


@pytest.fixture(autouse=True)
def a_mutex_of_its_own(monkeypatch):
    name = "cc-window-test-" + secrets.token_hex(6)
    monkeypatch.setattr(smoke_window.smoke_web, "MUTEX", name)
    return name


def run(monkeypatch, wrong="", **options):
    monkeypatch.setenv("SMOKE_FAKE", wrong)
    return smoke_window.smoke(FAKE, **options)


def test_a_window_that_opens_and_signs_in_passes(monkeypatch):
    report = run(monkeypatch)

    assert report["ok"] is True and report["problems"] == [] and report["cannot_tell"] is None
    assert [window["title"] for window in report["windows"]] == ["Cyber Controller"]
    assert report["windows"][0]["size"] == [1280, 820]
    assert report["exit_code"] is not None, "the app was stopped"


def after_the_time(line: str) -> str:
    return line.partition("  ")[2]


def test_the_stand_in_writes_the_sign_in_line_as_the_app_writes_it(monkeypatch):
    app_line = LogLineFormatter(entry._LOG_FORMAT).format(logging.makeLogRecord({
        "name": "src.ui.web.app", "levelno": logging.INFO, "levelname": "INFO",
        "msg": "WebSocket client authenticated %s", "args": ("here",)}))

    report = run(monkeypatch)

    signed_in = [line for line in report["log_tail"] if smoke_window.SIGNED_IN in line]
    assert [after_the_time(line) for line in signed_in] == [after_the_time(app_line)]
    assert re.match(r"\d{4}-\d\d-\d\d ", signed_in[0]), "dated, as the app's file is"
    assert not [line for line in report["log_tail"] if "werkzeug" in line]


def test_the_chooser_passes_when_its_dialog_shows(monkeypatch):
    report = run(monkeypatch, chooser=True)

    assert report["ok"] is True and report["window"] == "chooser"
    assert [window["title"] for window in report["windows"]] == [
        "Cyber Controller — Select Interface"]


@pytest.mark.parametrize("wrong, chooser, said", [
    ("nowindow", False, "no window opened within 2 seconds"),
    ("nowindow", True, "no window opened within 2 seconds"),
    ("nosignin", False, "the window opened and the workspace in it did not sign in"),
    # Werkzeug's line for the page's script, as the app wrote it once, is no sign of a page
    # whose script ran.
    ("werkzeug", False, "the window opened and the workspace in it did not sign in"),
    ("dies", False, "the app ended with exit code 3 and no window had opened"),
    ("error", False, "the app's log has 1 error(s)"),
    # The chooser's dialog is not the window, and the window is not the chooser.
    ("othertitle", False, "no window opened within 2 seconds"),
    ("othertitle", True, "no window opened within 2 seconds"),
])
def test_an_app_that_falls_short_fails_for_that_reason(monkeypatch, wrong, chooser, said):
    report = run(monkeypatch, wrong, chooser=chooser, wait=2.0)

    assert report["ok"] is False and report["cannot_tell"] is None
    assert any(said in problem for problem in report["problems"]), report["problems"]


def test_a_computer_without_webview2_cannot_tell_and_does_not_fail_the_build(monkeypatch, capsys):
    report = run(monkeypatch, "nowebview2")

    assert report["ok"] is False and report["problems"] == []
    assert report["cannot_tell"] == "this computer has no WebView2 runtime"

    assert smoke_window.main([FAKE[0], "--app-arg", FAKE[1]]) == 2
    assert "window smoke cannot tell: this computer has no WebView2" in capsys.readouterr().out


def test_the_command_line_writes_the_report_and_returns_the_verdict(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SMOKE_FAKE", "")
    out = tmp_path / "report.json"

    assert smoke_window.main([FAKE[0], "--app-arg", FAKE[1], "--out", str(out)]) == 0
    said = capsys.readouterr().out
    assert "window  1280x820  Cyber Controller" in said
    assert "window smoke OK: the desktop window opened" in said
    assert json.loads(out.read_text(encoding="utf-8"))["ok"] is True

    monkeypatch.setenv("SMOKE_FAKE", "nowindow")
    assert smoke_window.main([FAKE[0], "--app-arg", FAKE[1], "--chooser", "--wait", "1"]) == 1
    assert "WINDOW SMOKE FAIL: no window opened within 1 seconds" in capsys.readouterr().out


def test_nothing_is_started_while_a_cyber_controller_is_running(monkeypatch, a_mutex_of_its_own):
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    held = kernel32.CreateMutexW(None, False, a_mutex_of_its_own)
    try:
        report = run(monkeypatch, "dies")
    finally:
        kernel32.CloseHandle(held)

    assert report["problems"] == [smoke_window.smoke_web.RUNNING]
    assert "exit_code" not in report, "the app was started"
