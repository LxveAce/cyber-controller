"""The web smoke check must recognize a serving build and clean up even on failure. All windows
stay on the test's own desktop.
"""
from __future__ import annotations

import importlib.util
import json
import re
import secrets
import stat
import sys
import time
from pathlib import Path

import psutil
import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = [sys.executable, str(ROOT / "tests" / "smoke_fake_app.py")]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktops and mutexes")


def _load():
    spec = importlib.util.spec_from_file_location("smoke_web", ROOT / "scripts" / "smoke_web.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke_web = _load()


@pytest.fixture(autouse=True)
def a_mutex_of_its_own(monkeypatch):
    """These tests neither depend on a Cyber Controller running here nor look like one."""
    name = "cc-smoke-test-" + secrets.token_hex(6)
    monkeypatch.setattr(smoke_web, "MUTEX", name)
    return name


def run(monkeypatch, wrong="", **options):
    monkeypatch.setenv("SMOKE_FAKE", wrong)
    return smoke_web.smoke(FAKE, "2.1.0-beta.1", **options)


def logged(report, key):
    found = [re.search(rf"{key}=(\S*)", line) for line in report["log_tail"]]
    return next(match.group(1) for match in found if match)


def test_a_build_that_serves_passes_http_and_live_probes(monkeypatch):
    report = run(monkeypatch)

    assert report["ok"] is True and report["problems"] == []
    assert [(probe["path"], probe["status"]) for probe in report["probes"]] == [
        ("/reform", 200), ("/static/reform.js", 200), ("/static/reform.css", 200),
        ("/static/vendor/socket.io.min.js", 200), ("/api/version", 200),
        ("/reform without credentials", 401),
        ("Socket.IO (default)", "workspace_status"),
        ("Socket.IO (polling)", "workspace_status")]
    assert report["probes"][-1]["transport"] == "polling"
    assert "test-cookie" not in json.dumps(report)
    assert "test-csrf" not in json.dumps(report)
    assert report["probes"][4]["version"] == "2.1.0-beta.1"
    assert report["address"].startswith("http://127.0.0.1:")
    assert report["exit_code"] is not None, "the app was stopped"
    assert report["seconds_to_serve"] is not None


@pytest.mark.parametrize("reply, reason", [
    ('40{"sid":"page"}\x1e41', "dropped"),
    ('40{"sid":"page"}\x1e42["workspace_status",{"revision":3}]', "no workspace_status"),
])
def test_an_answer_before_the_request_cannot_pass_the_live_check(reply, reason):
    incoming = iter([reply, "431[]"])
    with pytest.raises(smoke_web.LiveFailure, match=reason):
        smoke_web._workspace_status(lambda packet: None, incoming.__next__, "test-csrf")


def test_a_drop_in_the_batch_with_the_reply_is_still_a_failure():
    incoming = iter(['40{"sid":"page"}', '42["workspace_status",{"revision":1}]\x1e431[]\x1e1'])
    with pytest.raises(smoke_web.LiveFailure, match="dropped"):
        smoke_web._workspace_status(lambda packet: None, incoming.__next__, "test-csrf")


def test_final_versions_enable_the_workspace_for_its_status_event(monkeypatch):
    def launch(command, env, home, **kwargs):
        assert env["CC_WORKSPACE"] == "1"
        raise OSError("stand-in")

    monkeypatch.setattr(smoke_web, "start", launch)
    report = smoke_web.smoke(FAKE, "2.1.0")
    assert "stand-in" in report["problems"][0]


@pytest.mark.parametrize("wrong, said", [
    ("version", "/api/version says '0.0.0'"),
    ("missing", "/static/reform.css answered 404"),
    ("open", "without credentials answered 200, not 401"),
    ("error", "the app's log has 1 error(s)"),
    ("traceback", "the app's log has 1 error(s)"),
    ("dies", "the app ended with exit code 3 before it served"),
    ("refused", "refused"),
    ("dropped", "dropped"),
    ("no-cookie", "cookie"),
    ("no-token", "token"),
    ("wrong-answer", "workspace_status"),
])
def test_a_build_that_is_wrong_fails_for_that_reason(monkeypatch, wrong, said):
    report = run(monkeypatch, wrong)

    assert report["ok"] is False
    assert any(said in problem for problem in report["problems"]), report["problems"]


def test_a_traceback_in_the_log_is_reported_whole_with_the_line_that_carries_it(monkeypatch):
    # A warning that carries a traceback is one entry of the log, and its first line says what
    # went wrong. The lines after it start with no date.
    report = run(monkeypatch, "traceback")

    assert report["log_errors"] == [
        "2026-11-12 12:00:00,100 WARNING stand-in something could not be loaded\n"
        "Traceback (most recent call last):\n"
        '  File "somewhere.py", line 1, in <module>\n'
        "KeyError: 'A_SETTING'"]


def test_a_build_that_never_serves_fails_when_the_wait_is_over(monkeypatch):
    report = run(monkeypatch, "silent", wait=1.0)

    assert report["ok"] is False and report["address"] is None
    assert any("did not name an address within 1 seconds" in p for p in report["problems"])
    assert report["exit_code"] is not None, "it was stopped all the same"


def test_the_command_line_writes_the_report_and_returns_the_verdict(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SMOKE_FAKE", "")
    out = tmp_path / "report.json"

    code = smoke_web.main([FAKE[0], "--app-arg", FAKE[1], "--expect-version", "2.1.0-beta.1",
                           "--out", str(out)])

    assert code == 0 and json.loads(out.read_text(encoding="utf-8"))["ok"] is True
    assert "smoke OK" in capsys.readouterr().out

    monkeypatch.setenv("SMOKE_FAKE", "version")
    assert smoke_web.main([FAKE[0], "--app-arg", FAKE[1], "--expect-version", "2.1.0-beta.1"]) == 1
    assert "SMOKE FAIL: /api/version says" in capsys.readouterr().out


def test_the_app_is_given_a_home_of_its_own_and_none_of_this_sessions_settings(monkeypatch):
    # The stand-in refuses to serve unless its home and its temp folder are the folder it was
    # started in and the only CC_ variables it sees are the two the smoke sets.
    monkeypatch.setenv("CC_GATE_CONFIG", "C:/somewhere/real/gate.json")
    monkeypatch.setenv("cc_live_port", "COM18")

    assert run(monkeypatch)["ok"] is True


def test_a_program_that_is_not_there_is_a_problem_and_not_a_crash(tmp_path):
    report = smoke_web.smoke([str(tmp_path / "absent.exe")], "2.1.0-beta.1")

    assert report["ok"] is False and len(report["problems"]) == 1
    assert report["problems"][0].startswith("the app could not be started: ")


def test_relative_executable_is_located_before_entering_the_isolated_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    executable = tmp_path / "dist" / "CyberController"
    executable.parent.mkdir()
    executable.touch()

    def launch(command, *, cwd, env, **kwargs):
        assert Path(cwd) == Path(env["HOME"]) != tmp_path
        assert Path(cwd, command[0]) == executable
        assert command[1] == "relative-argument"
        raise PermissionError("stand-in cannot run")

    monkeypatch.setattr(smoke_web, "_WindowsProcess", smoke_web._PosixProcess)
    monkeypatch.setattr(smoke_web.subprocess, "Popen", launch)
    report = smoke_web.smoke(["dist/CyberController", "relative-argument"], "1")
    assert not report["ok"] and "stand-in cannot run" in report["problems"][0]


@pytest.mark.parametrize("exists", [True, False])
def test_failed_smoke_describes_the_binary_and_dist(monkeypatch, tmp_path, capsys, exists):
    monkeypatch.chdir(tmp_path)
    executable = tmp_path / "dist" / "CyberController"
    executable.parent.mkdir()
    (executable.parent / "different-build").touch()
    if exists:
        executable.touch()

    def refuse(*args, **kwargs):
        raise OSError("launch failed")

    monkeypatch.setattr(smoke_web, "start", refuse)
    assert smoke_web.main(["dist/CyberController", "--expect-version", "1"]) == 1
    text = capsys.readouterr().out
    assert "launch failed" in text and str(executable) in text
    assert f"exists={exists}" in text
    mode = f"{stat.S_IMODE(executable.stat().st_mode):04o}" if exists else "unavailable"
    assert f"mode={mode}" in text
    assert "dist/" in text and "different-build" in text


def test_a_process_the_app_started_is_stopped_with_it(monkeypatch):
    report = run(monkeypatch, "child")
    child = int(logged(report, "pid"))

    assert report["ok"] is True
    deadline = time.monotonic() + 10
    while psutil.pid_exists(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not psutil.pid_exists(child), "a process the app started is still running"


@windows_only
def test_the_app_runs_on_a_desktop_of_its_own(monkeypatch):
    report = run(monkeypatch)

    assert logged(report, "desktop").startswith("cc-smoke-")
    assert report["screen"] == "a desktop of its own"


@windows_only
def test_the_ordinary_desktop_is_used_only_when_asked_for(monkeypatch):
    report = run(monkeypatch, visible=True)

    assert report["ok"] is True and report["screen"] == "the ordinary desktop"
    assert not logged(report, "desktop").startswith("cc-smoke-")


@windows_only
def test_a_box_waiting_for_a_click_does_not_hold_the_smoke_up(monkeypatch):
    # The stand-in opens a message box, which blocks it, and only on the smoke's own desktop.
    started = time.monotonic()
    report = run(monkeypatch, "box", wait=3.0)

    assert time.monotonic() - started < 30
    assert report["ok"] is False and report["address"] is None
    assert any("did not name an address within 3 seconds" in p for p in report["problems"])
    assert report["exit_code"] == 1, "it was still waiting for the click when it was stopped"


@windows_only
def test_nothing_is_started_while_a_cyber_controller_is_running(monkeypatch, a_mutex_of_its_own):
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    held = kernel32.CreateMutexW(None, False, a_mutex_of_its_own)
    try:
        assert smoke_web.app_is_running() is True
        report = run(monkeypatch, "dies")
    finally:
        kernel32.CloseHandle(held)

    assert report["ok"] is False and report["problems"] == [smoke_web.RUNNING]
    assert "exit_code" not in report, "the app was started"
    assert smoke_web.app_is_running() is False


def test_the_mutex_is_the_one_the_app_takes():
    app = (ROOT / "src" / "app.py").read_text(encoding="utf-8")

    assert f'CreateMutexW(None, False, "{_load().MUTEX}")' in app
