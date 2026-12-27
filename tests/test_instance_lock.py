"""Run real copies of the entry point with inert devices and an inert web launcher."""
from __future__ import annotations

import errno
import os
import subprocess
import sys
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from src import app
from src.core import kept_files

_START = """
import os
import sys
from types import SimpleNamespace

from src import app
from src.core import install
from src.security import access_gate

if sys.platform == "win32":
    import ctypes
    kernel = ctypes.windll.kernel32
    create = kernel.CreateMutexW
    kernel.CreateMutexW = lambda a, b, name: create(a, b, os.environ["TEST_MUTEX"])
    if "TEST_ACCOUNT" in os.environ:
        from src.security import win_acl
        win_acl._current_user_sid = lambda: os.environ["TEST_ACCOUNT"]

def bootstrap():
    print("bootstrap", flush=True)
    return (SimpleNamespace(shutdown=lambda: None), *([None] * 6))

def serve(*args, **kwargs):
    print("listener", flush=True)
    if "WAIT_FOR_STOP" in os.environ:
        sys.stdin.readline()
    return 0

app._bootstrap = bootstrap
app._LAUNCHERS["web"] = serve
app._launch_notice = lambda ui, message, *args: print(message)
app._setup_logging = lambda *args: None
install.reconcile = lambda: None
access_gate.enforce = lambda ui: True
access_gate.status_cli = lambda: print("status") or 0
sys.exit(app.main(sys.argv[1:]))
"""
_WEB = ["--ui", "web", "--no-browser"]


@pytest.fixture
def launch_env(data_root):
    return dict(os.environ, TEST_MUTEX="cc-test-" + uuid.uuid4().hex)


def _start(env, *args):
    return subprocess.run([sys.executable, "-c", _START, *(args or _WEB)], env=env,
                          capture_output=True, text=True, timeout=30)


@contextmanager
def _running(env):
    with subprocess.Popen([sys.executable, "-c", _START, *_WEB],
                          env=dict(env, WAIT_FOR_STOP="1"), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        try:
            assert proc.stdout.readline().strip() == "bootstrap"
            assert proc.stdout.readline().strip() == "listener"
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def test_duplicate_stops_before_bootstrap_and_kill_releases_the_lock(launch_env):
    with _running(launch_env):
        second = _start(launch_env)
        assert second.returncode == 1, second
        assert second.stdout.splitlines() == ["Cyber Controller is already running."]
        assert "Cyber Controller is already running; this launch is exiting." in second.stderr
    fresh = _start(launch_env)
    assert fresh.returncode == 0, fresh
    assert fresh.stdout.splitlines() == ["bootstrap", "listener"]


def test_private_qt_probe_runs_beside_the_owner_without_taking_a_lock(launch_env):
    probe = """
import sys
from types import SimpleNamespace
from src import app
from src.ui.web import desktop_engine

def unexpected_lock():
    raise AssertionError("the renderer worker tried to take the app lock")

app._acquire_instance_lock = unexpected_lock
package = "PyQt5" if sys.argv[-1] == "pyqt5" else "qtpy"
sys.modules[package] = SimpleNamespace(
    QtWebEngineWidgets=SimpleNamespace(QWebEnginePage=object),
    QtWidgets=SimpleNamespace(QApplication=object))
desktop_engine.application = lambda cls: object()
facts = desktop_engine.EngineFacts(120, True, True, True, True)
desktop_engine._probe_page = lambda application: desktop_engine.ProbeResult(facts, None)
sys.exit(app.main())
"""
    with _running(launch_env) as owner:
        for binding in ("pyqt5", "qtpy"):
            result = subprocess.run(
                [sys.executable, "-c", probe, "--_probe-qt", binding], env=launch_env,
                capture_output=True, text=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            assert result.returncode == 0 and result.stdout == "qt:120"
            assert owner.poll() is None
        duplicate = _start(launch_env)
        assert duplicate.returncode == 1
        assert duplicate.stdout.splitlines() == ["Cyber Controller is already running."]


def test_two_data_folders_run_independently(launch_env, tmp_path):
    with _running(launch_env) as proc:
        other = _start(dict(launch_env, CC_DATA_DIR=str(tmp_path / "other")))
        assert other.returncode == 0, (other.stdout, other.stderr)
        assert other.stdout.splitlines() == ["bootstrap", "listener"]
        proc.communicate(input="stop\n", timeout=10)
        assert proc.returncode == 0
    assert _start(launch_env).returncode == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows account identity")
def test_another_account_does_not_block_startup(launch_env):
    with _running(launch_env):
        other = _start(dict(launch_env, TEST_ACCOUNT="S-1-5-21-100-200-300-400"))
        assert other.returncode == 0, (other.stdout, other.stderr)
        assert "listener" in other.stdout


def test_one_shots_keep_their_exit_codes(launch_env):
    with _running(launch_env):
        for flag, code in [("--gate-status", 0), ("--list-os", 0), ("--help", 0), ("--version", 2)]:
            result = _start(launch_env, flag)
            assert result.returncode == code, result.stderr
            assert "already running" not in result.stderr
            assert "bootstrap" not in result.stdout
            if flag == "--version":
                assert "unrecognized arguments: --version" in result.stderr
            else:
                assert result.stdout.strip()


@pytest.fixture
def posix(monkeypatch, data_root):
    data_root.mkdir()
    monkeypatch.setattr(sys, "platform", "linux")
    system = SimpleNamespace(**vars(os))
    system.name = "posix"
    system.geteuid = lambda: 501
    system.fstat = lambda fd: SimpleNamespace(st_uid=501, st_mode=0o100600)
    monkeypatch.setattr(app, "os", system)
    monkeypatch.setattr(kept_files, "os", system)
    locks = SimpleNamespace(LOCK_EX=2, LOCK_NB=4)
    monkeypatch.setitem(sys.modules, "fcntl", locks)
    return system, locks


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_a_held_lock_refuses_the_second_start(monkeypatch, platform, posix):
    _, locks = posix
    monkeypatch.setattr(sys, "platform", platform)
    seen = []

    def busy(fd, flags):
        assert flags == locks.LOCK_EX | locks.LOCK_NB
        seen.append(fd)
        raise BlockingIOError(errno.EAGAIN, "busy")

    locks.flock = busy
    assert app._acquire_instance_lock() is False
    with pytest.raises(OSError):
        os.fstat(seen[0])


def test_the_lock_lasts_until_exit_but_a_fork_does_not_keep_it(posix, monkeypatch, data_root):
    system, locks = posix
    exits, children, held = [], [], []
    monkeypatch.setattr(app, "atexit", SimpleNamespace(register=exits.append))
    system.register_at_fork = lambda after_in_child: children.append(after_in_child)
    locks.flock = lambda fd, flags: held.append(fd)

    assert app._acquire_instance_lock()
    fd, = held
    lock, = data_root.iterdir()
    assert os.path.samestat(os.fstat(fd), lock.stat())
    assert not os.get_inheritable(fd)
    children[0]()
    with pytest.raises(OSError):
        os.fstat(fd)
    exits[0]()
    assert lock.exists()


@pytest.mark.parametrize("failure", ["read-only", "unsupported", "foreign"])
def test_only_contention_can_stop_a_launch(posix, caplog, failure):
    system, locks = posix

    def read_only(*args):
        raise OSError(errno.EROFS, "read only")

    def unsupported(fd, flags):
        raise OSError(errno.ENOLCK, "no locks")

    locks.flock = unsupported
    if failure == "read-only":
        system.open = read_only
    elif failure == "foreign":
        system.fstat = lambda fd: SimpleNamespace(st_uid=502, st_mode=0o100600)
        locks.flock = lambda *args: pytest.fail("asked for another user's lock")

    assert app._acquire_instance_lock() is True
    assert len(caplog.messages) == 1
    assert "lock" in caplog.messages[0]
