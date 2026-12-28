"""The stand-in opens a real window on an isolated desktop. A controlled clock separates slow
process startup from a timeout waiting for sign-in.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import logging
import re
import secrets
import sys
import time
from pathlib import Path

import pytest
import smoke_fake_window
from webview_double import fake_webview, run_selected

from src import app as entry
from src.core.diagnostics import LogLineFormatter
from src.ui.web import desktop

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktops and windows")

ROOT = Path(__file__).resolve().parent.parent
FAKE = [sys.executable, str(ROOT / "tests" / "smoke_fake_window.py")]
#: How long a test waits for the stand-in to do its part before it calls that a hang.
HANG = 300.0
SYNCHRONIZE, DESKTOP_READOBJECTS = 0x00100000, 0x0001
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes
    KERNEL32, USER32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    KERNEL32.OpenProcess.restype = wintypes.HANDLE
    KERNEL32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    KERNEL32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    KERNEL32.CloseHandle.argtypes = (wintypes.HANDLE,)
    USER32.OpenDesktopW.restype = wintypes.HANDLE
    USER32.OpenDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL,
                                    wintypes.DWORD)
    USER32.CloseDesktop.argtypes = (wintypes.HANDLE,)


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


class Handed:
    """Keep the clock still until the stand-in is ready or exits. Each sleep then advances it.
    For the early-exit case, release the process after the first window check and wait for
    exit on the next sleep. Keep every process for cleanup.
    """

    def __init__(self, start) -> None:
        self._start = start
        self.now = 0.0
        self.processes: list = []
        #: A handle of the test's own on each process started, kept after the check closes its
        #: own, so that the test can tell whether the process has ended.
        self.handles: list = []
        #: The desktop each start asked for. The stand-in is started on one of its own all the
        #: same, so that nothing reaches the screen.
        self.visible: list[bool] = []
        #: The app's log as it was when the check closed the app.
        self.logs: list[str] = []

    def start(self, command, env, cwd, *, visible=False):
        self.visible.append(visible)
        process = self._start(command, env, cwd)
        self.processes.append(process)
        self.handles.append(KERNEL32.OpenProcess(SYNCHRONIZE, False, process.pid))
        self.home = Path(cwd)
        log = Path(command[command.index("--log-file") + 1])
        looked, closing = process.windows, process.close

        def windows():
            seen = looked()
            if self._ready() == "ends":
                (self.home / "go").touch()
            return seen

        def close():
            closing()
            if log.is_file():
                self.logs.append(log.read_text(encoding="utf-8"))
        process.windows, process.close = windows, close
        return process

    def _ready(self) -> str:
        ready = self.home / "ready"
        return ready.read_text(encoding="utf-8") if ready.exists() else ""

    def _until(self, done, what: str) -> None:
        deadline = time.monotonic() + HANG
        while not done():
            assert time.monotonic() < deadline, f"the stand-in did not {what} in {HANG:g} s"
            self.processes[-1].wait(0.05)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        process = self.processes[-1]
        self._until(lambda: self._ready() or process.poll() is not None, "do what its case is")
        if (self.home / "go").exists():
            self._until(lambda: process.poll() is not None, "end once it was let go")
        self.now += seconds


@pytest.fixture
def handed(monkeypatch):
    hand = Handed(smoke_window.smoke_web.start)
    monkeypatch.setattr(smoke_window.smoke_web, "start", hand.start)
    monkeypatch.setattr(smoke_window, "time", hand)
    yield hand
    for process in hand.processes:
        process.close()
    for handle in hand.handles:
        KERNEL32.CloseHandle(handle)


@pytest.fixture
def run(monkeypatch, handed):
    def running(wrong="", **options):
        monkeypatch.setenv("SMOKE_FAKE", wrong)
        return smoke_window.smoke(FAKE, **options)
    return running


@pytest.mark.parametrize("requested", [(1280, 820), (1044, 788)])
def test_a_window_that_opens_and_signs_in_passes(run, monkeypatch, requested):
    monkeypatch.setenv("SMOKE_FAKE_SIZE", f"{requested[0]}x{requested[1]}")
    report = run()

    assert report["ok"] is True and report["problems"] == [] and report["cannot_tell"] is None
    assert [window["title"] for window in report["windows"]] == ["Cyber Controller"]
    width, height = report["windows"][0]["size"]
    assert 0 < width <= requested[0] and 0 < height <= requested[1]
    assert report["exit_code"] is not None, "the app was stopped"


def test_a_run_that_passes_ends_at_its_first_look_after_the_sign_in(run):
    report = run()

    assert report["ok"] is True
    assert report["seconds"] < 0.5, "it waited on past the window and the sign-in"


def test_a_matching_window_outside_the_build_job_does_not_count(handed, monkeypatch, tmp_path):
    web = smoke_window.smoke_web
    monkeypatch.setenv("SMOKE_FAKE", "")
    with_window = handed.start([*FAKE, "--no-browser", "--log-file", str(tmp_path / "log")],
                               web.own_home(str(tmp_path)), str(tmp_path))
    other = with_window._k.CreateJobObjectW(None, None)
    try:
        assert other
        handed.sleep(0.25)
        assert smoke_window._showing(with_window, True)
        with monkeypatch.context() as patch:
            patch.setattr(with_window, "_job", other)
            assert not smoke_window._showing(with_window, True)
    finally:
        with_window.stop()
        with_window._k.CloseHandle(other)


def test_a_run_whose_app_has_ended_stops_waiting_at_once(run):
    report = run("dies")

    assert report["problems"] == ["the app ended with exit code 3 and no window had opened"]
    assert report["seconds"] < 0.5, "it waited on after the app had ended"


def test_the_wait_ends_when_its_time_has_run_out(monkeypatch):
    class Clock:
        now = 0.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    class NoWindow:
        def poll(self):
            return None

        def windows(self):
            return []

        def stop(self):
            return 0

        def close(self):
            pass

    monkeypatch.setattr(smoke_window, "time", Clock())
    monkeypatch.setattr(smoke_window.smoke_web, "app_is_running", lambda: False)
    monkeypatch.setattr(smoke_window.smoke_web, "start", lambda *_a, **_k: NoWindow())
    report = smoke_window.smoke(FAKE, wait=1.0)

    assert report["problems"] == ["no window opened within 1 seconds"]
    assert report["seconds"] == 1.0

    # As the check of an installed app calls it, with no wait named.
    report = smoke_window.smoke(FAKE)

    assert report["problems"] == ["no window opened within 60 seconds"]
    assert report["seconds"] == 60.0


def test_the_window_is_started_with_the_existing_pages_whatever_the_runner_sets(monkeypatch):
    handed = []

    class Ended:
        def poll(self):
            return 0

        def windows(self):
            return []

        def stop(self):
            return 0

        def close(self):
            pass

    def start(_command, env, _cwd, *, visible=False):
        handed.append(env)
        return Ended()

    monkeypatch.setenv("CC_WORKSPACE", "1")
    monkeypatch.setattr(smoke_window.smoke_web, "app_is_running", lambda: False)
    monkeypatch.setattr(smoke_window.smoke_web, "start", start)
    smoke_window.smoke(FAKE)

    assert smoke_window.EXISTING_PAGES == {"CC_WORKSPACE": "0"}
    assert handed[0]["CC_WORKSPACE"] == "0"


@pytest.mark.alone("This check keeps a second desktop handle open through shutdown.")
@pytest.mark.parametrize("wrong", [
    "",
    "nowindow",
    "werkzeug",
    "nosignin",
    "dies",
    "error",
])
def test_the_app_and_its_desktop_are_gone_after_every_run(run, handed, wrong, monkeypatch, request):
    opened, closed = [], []

    def close_desktop(handle):
        result = USER32.CloseDesktop(handle)
        if result:
            closed.append(handle)
        return result

    def start(*args, **kwargs):
        process = handed.start(*args, **kwargs)
        opened.append(process._desktop)
        monkeypatch.setattr(process._u, "CloseDesktop", close_desktop)
        # Another reference can keep the desktop name alive after the app exits.
        observer = USER32.OpenDesktopW(process.desktop, 0, False, DESKTOP_READOBJECTS)
        assert observer
        request.addfinalizer(lambda: USER32.CloseDesktop(observer))
        return process

    monkeypatch.setattr(smoke_window.smoke_web, "start", start)
    report = run(wrong)

    assert report["exit_code"] is not None, "the check did not stop the app"
    assert KERNEL32.WaitForSingleObject(handed.handles[-1], 0) == 0, "the app is still running"
    assert handed.processes[-1].desktop.startswith("cc-smoke-")
    assert closed == opened, "the check did not release its desktop handle"


def test_a_run_reads_its_own_log_and_not_the_one_of_the_run_before(run):
    assert run()["ok"] is True

    report = run("nosignin")

    assert report["ok"] is False and report["problems"] == [WINDOW_CLOSED]


def after_the_time(line: str) -> str:
    return line.partition("  ")[2]


def test_the_stand_in_writes_its_sign_in_line_in_the_app_s_format(run, caplog):
    caplog.set_level(logging.INFO)
    smoke_fake_window.sign_in()
    app_line = LogLineFormatter(entry._LOG_FORMAT).format(caplog.records[-1])

    report = run()

    signed_in = [line for line in report["log_tail"] if smoke_window.SIGNED_IN in line]
    assert [after_the_time(line) for line in signed_in] == [after_the_time(app_line)]
    assert re.match(r"\d{4}-\d\d-\d\d ", signed_in[0]), "dated, as the app's file is"
    assert not [line for line in report["log_tail"] if "werkzeug" in line]


def test_the_chooser_passes_when_its_dialog_shows(run):
    report = run(chooser=True)

    assert report["ok"] is True and report["window"] == "chooser"
    assert [window["title"] for window in report["windows"]] == [
        "Cyber Controller — Select Interface"]


SIGNED_OUT = "the window opened and the workspace in it did not sign in"
WINDOW_CLOSED = SIGNED_OUT + " before the app ended with exit code 0"


@pytest.mark.parametrize("wrong, chooser, said", [
    ("nowindow", False, "no window opened within 60 seconds"),
    ("nowindow", True, "no window opened within 60 seconds"),
    ("nosignin", False, WINDOW_CLOSED),
    # A request for the script doesn't prove the page ran it.
    ("werkzeug", False, SIGNED_OUT + " within 60 seconds"),
    ("dies", False, "the app ended with exit code 3 and no window had opened"),
    ("error", False, "the app's log has 21 error(s)"),
    # The chooser's dialog is not the window, and the window is not the chooser.
    ("othertitle", False, "the app ended with exit code 0 and no window had opened"),
    ("othertitle", True, "the app ended with exit code 0 and no window had opened"),
    # An error box can include the app name in its title even when the workspace signs in.
    ("stranger", False, "the app ended with exit code 0 and no window had opened"),
    ("stranger", True, "the app ended with exit code 0 and no window had opened"),
])
def test_an_app_that_falls_short_fails_for_that_reason(run, wrong, chooser, said):
    report = run(wrong, chooser=chooser)

    assert report["ok"] is False and report["cannot_tell"] is None
    assert said in report["problems"], report["problems"]


def test_the_stand_in_writes_the_app_s_own_lines_for_a_computer_without_webview2(
        run, monkeypatch, caplog):
    report = run("nowebview2")

    # The app's own code for that case, run here: no server, and a pywebview on Internet
    # Explorer's engine, as pywebview picks without WebView2.
    webview = fake_webview(renderer="mshtml")
    webview.__spec__ = importlib.machinery.ModuleSpec("webview", None)
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setattr(desktop, "launch_desktop", lambda *_args, **_kwargs:
                        run_selected(webview, 50000, "a one-time token"))
    monkeypatch.setattr(entry, "_tell_user", lambda *a: None)
    monkeypatch.setenv("CC_DESKTOP_SHELL", "pywebview")
    caplog.set_level(logging.INFO)
    assert entry._launch_desktop(None, None, None, None) == 1
    file_format = LogLineFormatter(entry._LOG_FORMAT)
    app_lines = [after_the_time(file_format.format(record)) for record in caplog.records]

    assert [after_the_time(line) for line in report["log_tail"]] == app_lines
    assert smoke_window.NO_WEBVIEW2 in app_lines[1]


def test_a_computer_without_webview2_cannot_tell_and_does_not_fail_the_build(run, capsys):
    report = run("nowebview2")

    assert report["ok"] is False and report["problems"] == []
    assert report["cannot_tell"] == "this computer has no WebView2 runtime"

    assert smoke_window.main([FAKE[0], "--app-arg", FAKE[1]]) == 2
    assert "window smoke cannot tell: this computer has no WebView2" in capsys.readouterr().out


def test_only_the_app_s_line_of_a_missing_webview2_forgives_a_missing_window(run, capsys):
    report = run("webviewfails")

    assert report["ok"] is False and report["cannot_tell"] is None
    assert report["problems"][0] == "the app ended with exit code 1 and no window had opened"
    assert "The selected pywebview shell could not start" in report["log_errors"][0]
    assert "--ui web" in report["log_errors"][0]
    assert "WebView2 could not create the window" not in str(report)

    assert smoke_window.main([FAKE[0], "--app-arg", FAKE[1]]) == 1
    assert "window smoke FAILED" in capsys.readouterr().out


def test_a_window_that_opened_and_signed_in_is_never_cannot_tell(run):
    report = run("windowafterline")

    assert any(smoke_window.NO_WEBVIEW2 in line for line in report["log_tail"])
    assert report["ok"] is True and report["cannot_tell"] is None


def test_the_report_keeps_the_first_twenty_errors_and_the_last_fifteen_lines(run, handed):
    report = run("error")

    assert report["problems"] == ["the app's log has 21 error(s)"]
    assert [entry.rpartition("  ")[2] for entry in report["log_errors"]] == [
        f"a thing went wrong, {number}" for number in range(1, 21)]
    lines = handed.logs[-1].splitlines()
    assert report["log_lines"] == len(lines) > 15
    assert report["log_tail"] == lines[-15:]


def test_the_check_asks_for_the_ordinary_desktop_only_when_it_is_told_to(run, handed):
    run()
    run(visible=True)

    assert handed.visible == [False, True]


def test_the_command_line_hands_the_check_its_app_its_wait_and_its_desktop(monkeypatch):
    asked = []

    def smoke(command, **how):
        asked.append((command, how))
        return {"ok": True, "cannot_tell": None, "problems": [], "windows": [],
                "window": "desktop"}

    monkeypatch.setattr(smoke_window, "smoke", smoke)
    assert smoke_window.main(["app.exe"]) == 0
    assert smoke_window.main(["app.exe", "--app-arg", "x", "--chooser", "--wait", "5",
                              "--visible-desktop"]) == 0

    assert asked == [(["app.exe"], {"chooser": False, "wait": 60.0, "visible": False}),
                     (["app.exe", "x"], {"chooser": True, "wait": 5.0, "visible": True})]


def test_the_command_line_writes_the_report_and_returns_the_verdict(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SMOKE_FAKE", "")
    out = tmp_path / "report.json"

    assert smoke_window.main([FAKE[0], "--app-arg", FAKE[1], "--out", str(out)]) == 0
    said = capsys.readouterr().out
    window = json.loads(out.read_text(encoding="utf-8"))["windows"][0]
    assert f"window  {window['size'][0]}x{window['size'][1]}  Cyber Controller" in said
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
    monkeypatch.setenv("SMOKE_FAKE", "dies")
    try:
        report = smoke_window.smoke(FAKE)
    finally:
        kernel32.CloseHandle(held)

    assert report["problems"] == [smoke_window.smoke_web.RUNNING]
    assert "exit_code" not in report, "the app was started"
