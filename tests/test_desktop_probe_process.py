"""The launcher must survive a broken renderer without waiting on its event loop."""
import io
import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest
from webview_double import fake_webview

from src import app
from src.ui.web import desktop_engine as engine


@pytest.fixture
def child(monkeypatch):
    state = SimpleNamespace(now=0, code=0, data=b"qt:120", waits=[], killed=[], starts=[])

    class Output(io.BytesIO):
        def fileno(self):
            return 456

    class Process:
        pid = 123
        returncode = None

        def __init__(self, argv, **options):
            state.starts.append((argv, options))
            self.stdout = state.output = Output(state.data)
            state.now += 0.75

        def wait(self, timeout):
            state.waits.append(timeout)
            assert state.now + timeout <= 10
            if state.code is None and not state.killed:
                state.now += timeout
                raise subprocess.TimeoutExpired("check", timeout)
            self.returncode = state.code if state.code is not None else -9
            return self.returncode

    monkeypatch.setattr(engine, "_qt_types", lambda app: pytest.fail("Qt in the parent"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(engine, "monotonic", lambda: state.now)
    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(os, "killpg", lambda pid, sig: state.killed.append((pid, sig)), raising=False)
    monkeypatch.setattr(os, "set_blocking", lambda fd, value: state.__setattr__("blocking", value))
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)
    return state


@pytest.mark.parametrize("frozen", [False, True])
def test_only_a_confirmed_child_allows_the_window(child, monkeypatch, frozen):
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    assert engine.probe_qt("pyqt5").reason is None
    (argv, opts), = child.starts
    prefix = [sys.executable] if frozen else [sys.executable, "-m", "src.app"]
    assert argv == [*prefix, "--_probe-qt", "pyqt5"]
    assert opts["start_new_session"] and not opts.get("shell")
    assert opts["stdin"] == opts["stderr"] == subprocess.DEVNULL
    assert opts["stdout"] == subprocess.PIPE
    assert opts["env"]["PYINSTALLER_SUPPRESS_SPLASH_SCREEN"] == "1"
    assert opts["env"] is not os.environ
    assert child.killed == [(123, 9)] and child.output.closed and not child.blocking


@pytest.mark.parametrize("code, data", [
    (86, b"qt:120"), (-11, b""), (0, b""), (0, b"qt:87"), (0, b"qt:120\njunk"),
    (0, b"private-sentinel"), (0, b"\xff"), (0, b"qt:120" + b" " * 1000),
    (None, b"qt:120"),
])
def test_crash_silence_bad_reply_and_hang_all_decline(child, code, data):
    child.code, child.data = code, data
    result = engine.probe_qt("qtpy")
    assert result.reason and "private-sentinel" not in result.reason
    assert child.killed == [(123, 9)] and child.output.closed
    if code is None:
        assert "timed out" in result.reason and len(child.waits) == 2
        assert child.now <= 10


def test_missing_child_cannot_crash_startup(child, monkeypatch):
    def fail(*a, **kw):
        raise FileNotFoundError("private-sentinel")

    monkeypatch.setattr(subprocess, "Popen", fail)
    reason = engine.probe_qt("pyqt5").reason
    assert reason and "private-sentinel" not in reason


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_native_platforms_do_not_wait_for_qt(child, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    assert engine.probe_qt("pyqt5").reason is None
    assert not child.starts


@pytest.mark.parametrize("code", [86, None])
def test_child_failure_hands_off_once_without_a_window(child, monkeypatch, code):
    child.code = code
    view = fake_webview(renderer="qtwebengine")
    notices, launches = [], []
    monkeypatch.delenv("CC_DESKTOP_SHELL", raising=False)
    monkeypatch.setattr(app, "has_display", lambda: True)
    monkeypatch.setattr(app, "_tell_user", notices.append)
    monkeypatch.setattr(app, "_launch_web", lambda *a, **kw: launches.append(kw) or 0)
    monkeypatch.setattr(app, "_launch_desktop_qt", lambda *a, **kw: pytest.fail("second check"))
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setitem(sys.modules, "webview", view)
    assert app._launch_desktop(None, None, None, None) == 0
    assert len(child.starts) == len(notices) == len(launches) == 1
    assert child.killed and not view.windows and launches[0]["port"] == 0
    assert "Ctrl+C" in notices[0] and "browser" in notices[0]


@pytest.mark.parametrize("api, package", [("pyqt5", "PyQt5"), ("qtpy", "qtpy")])
@pytest.mark.parametrize("major", [87, 120])
def test_worker_and_launcher_agree_on_the_measured_version(monkeypatch, api, package, major):
    qt = SimpleNamespace(QtWebEngineWidgets=SimpleNamespace(QWebEnginePage=object),
                         QtWidgets=SimpleNamespace(QApplication=object))
    monkeypatch.setitem(sys.modules, package, qt)
    monkeypatch.setattr(engine, "application", lambda cls: object())
    facts = engine.EngineFacts(major, True, True, True, True)
    answer = (engine._evaluate({"ua": "Chrome/87.0"}, 88) if major == 87
              else engine.ProbeResult(facts, None))
    monkeypatch.setattr(engine, "_probe_page", lambda app: answer)
    replies = []
    monkeypatch.setattr(os, "write", lambda fd, data: replies.append((fd, data)))
    assert app.main(["--_probe-qt", api]) == 0
    (fd, data), = replies
    assert fd == 1 and engine._answer(data) == answer


@pytest.mark.parametrize("script", ["import os; os._exit(86)", "import time; time.sleep(30)"])
def test_a_real_child_can_die_or_stop_responding_without_losing_the_parent(monkeypatch, script):
    # Only the Python stand-in is started. The Windows host has no POSIX process groups.
    popen = subprocess.Popen
    processes = []

    def start(argv, **options):
        process = popen([sys.executable, "-B", "-c", script],
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
        processes.append(process)
        return process

    if os.name == "nt":
        def stop(pid, sig):
            assert pid == processes[0].pid and sig == 9
            if processes[0].poll() is None:
                processes[0].kill()

        monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
        monkeypatch.setattr(os, "killpg", stop, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)
    monkeypatch.setattr(subprocess, "Popen", start)
    before = engine.monotonic()
    result = engine.probe_qt("qtpy")
    assert engine.monotonic() - before < 10
    assert result.reason and len(processes) == 1 and processes[0].poll() is not None
    if "sleep" in script:
        assert "timed out" in result.reason
    else:
        assert processes[0].returncode == 86


def test_inner_flag_only_runs_the_private_check(monkeypatch):
    monkeypatch.setattr(engine, "run_probe", lambda api: 17 if api == "qtpy" else 1)
    monkeypatch.setattr(app, "_parse_args", lambda *a: pytest.fail("ordinary launch"))
    assert app.main(["--_probe-qt", "qtpy"]) == 17
